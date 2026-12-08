"""Read-only Agent Mail MCP client for streamable HTTP (JSON or SSE)."""
import json
import os
from pathlib import Path
import re
import time
import unicodedata
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


class MailError(Exception):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def bearer_token():
    token = os.getenv('HTTP_BEARER_TOKEN', '').strip()
    path = os.getenv('AGENT_MAIL_TOKEN_FILE')
    if token or not path:
        return token
    for line in Path(path).read_text(encoding='utf-8-sig').splitlines():
        name, sep, value = line.strip().removeprefix('export ').partition('=')
        if sep and name.strip() == 'HTTP_BEARER_TOKEN':
            value = value.strip()
            if len(value) >= 2 and value[0] in ('"', "'") and value[-1] == value[0]:
                value = value[1:-1]
            if value:
                return value
    raise MailError('AGENT_MAIL_TOKEN_FILE has no HTTP_BEARER_TOKEN assignment')


def check_url(url, schemes):
    parts = urlsplit(url)
    if (parts.scheme not in schemes or not parts.hostname or parts.username is not None
            or parts.password is not None or parts.query or parts.fragment):
        raise ValueError('Use an endpoint URL with a host and without credentials, query or fragment.')
    return url


def one_line(value, limit):
    # Remove terminal escape sequences before flattening controls and bidi formatting.
    value = re.sub(r'\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-?]*[ -/]*[@-~]', '', str(value))
    value = ''.join(' ' if unicodedata.category(c).startswith('C') else c for c in value)
    value = ' '.join(value.split())
    return value if len(value) <= limit else value[:limit - 1] + '…'


def summary(body, subject):
    line = next((line.strip() for line in (body or '').splitlines() if line.strip()), '')
    # Also recognize the Japanese header and fullwidth colon used in older mail.
    explicit = re.match(r'^(?:Summary|\u6982\u8981)\s*[:\uff1a]\s*(.+)$', line, re.IGNORECASE)
    return one_line(explicit.group(1) if explicit else subject or '(no subject)', 160)


def sse_reply(stream, request_id):
    data = []
    deadline = time.monotonic() + 10
    for raw in stream:
        if time.monotonic() >= deadline:
            raise TimeoutError('MCP event stream response timed out')
        line = raw.decode('utf-8').rstrip('\r\n')
        if line.startswith('data:'):
            data.append(line[5:].removeprefix(' '))
        elif not line and data:
            item = json.loads('\n'.join(data))
            if item.get('id') == request_id:
                return item
            data.clear()
    if data:
        item = json.loads('\n'.join(data))
        if item.get('id') == request_id:
            return item
    raise MailError('MCP event stream ended before the response')


class Mailbox:
    def __init__(self, url, project, agent):
        self.url = check_url(url, {'http', 'https'})
        self.project = project
        self.agent = agent
        self.session = None
        self.version = None
        self.sequence = 0
        self.token = ''
        self.http = build_opener(ProxyHandler({}), NoRedirect())

    def rpc(self, method, params=None, notification=False):
        headers = {'Content-Type': 'application/json', 'Accept': 'application/json, text/event-stream'}
        if self.token:
            headers['Authorization'] = 'Bearer ' + self.token
        if self.session:
            headers['Mcp-Session-Id'] = self.session
        if self.version:
            headers['MCP-Protocol-Version'] = self.version
        self.sequence += 1
        payload = {'jsonrpc': '2.0', 'method': method}
        if params is not None:
            payload['params'] = params
        if not notification:
            payload['id'] = self.sequence
        req = Request(self.url, data=json.dumps(payload).encode(), headers=headers)
        try:
            with self.http.open(req, timeout=10) as response:
                if method == 'initialize':
                    self.session = response.headers.get('Mcp-Session-Id')
                if notification:
                    return None
                if response.headers.get_content_type() == 'text/event-stream':
                    reply = sse_reply(response, self.sequence)
                else:
                    reply = json.load(response)
        except HTTPError as exc:
            raise MailError(f'MCP HTTP {exc.code} ({method})') from exc
        if reply.get('id') != self.sequence or 'result' not in reply:
            raise MailError(f"MCP {method}: {one_line(reply.get('error', 'invalid response'), 180)}")
        return reply['result']

    def connect(self):
        self.session = self.version = None
        self.token = bearer_token()
        if self.token and not re.fullmatch(r'[!-~]+', self.token):
            raise MailError('HTTP_BEARER_TOKEN contains whitespace or non-ASCII characters')
        info = self.rpc('initialize', {'protocolVersion': '2025-03-26', 'capabilities': {},
                                      'clientInfo': {'name': 'agent-mail-notifier', 'version': '0.1.0'}})
        self.version = info['protocolVersion']
        self.rpc('notifications/initialized', notification=True)

    def tool(self, name, **arguments):
        if self.version is None:
            self.connect()
        result = self.rpc('tools/call', {'name': name, 'arguments': {
            'project_key': self.project, 'agent_name': self.agent, **arguments}})
        content = next((c['text'] for c in result.get('content', []) if c['type'] == 'text'), '')
        if result.get('isError'):
            raise MailError(f'{name}: {one_line(content, 240)}')
        return json.loads(content) if content else result['structuredContent']

    def events(self, cursor=None):
        position = {'position_now': True} if cursor is None else {'after': cursor, 'limit': 100}
        return self.tool('fetch_inbox_events', **position)

    def unread(self, ids):
        # A full, truncated page cannot prove that a missing id has been read.
        limit = min(1000, max(32, len(ids) + 1))
        while True:
            rows = self.tool('fetch_inbox', unread_only=True, mark_read=False,
                             include_bodies=False, limit=limit)
            if not isinstance(rows, list):
                raise MailError('Invalid fetch_inbox response')
            found = {row['id']: row for row in rows if row['id'] in ids and row.get('read_ts') is None}
            if len(rows) < limit or len(found) == len(ids):
                return found, ids - found.keys()
            if limit == 1000:
                return found, set()
            limit = 1000

    def preview(self, row):
        uri = f"resource://message/{int(row['id'])}?" + urlencode({'project': self.project})
        result = self.rpc('resources/read', {'uri': uri})
        message = json.loads(result['contents'][0]['text'])
        return summary(message.get('body_md'), row['subject'])
