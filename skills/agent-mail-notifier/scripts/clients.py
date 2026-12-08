"""Deliver a batch to the selected local client session."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

from mail_api import check_url, one_line


class Rejected(Exception):
    """The client explicitly rejected this request before applying it."""


def format_notice(rows):
    return '\n'.join(f"[Agent Mail #{row['id']}] {one_line(row['from'], 64)} → {row['summary']}" for row in rows)


class Codex:
    def __init__(self, session, endpoint):
        self.session = session
        self.endpoint = endpoint
        self.socket = None
        self.sequence = 0

    def close(self):
        if self.socket:
            socket, self.socket = self.socket, None
            socket.close()

    def request(self, method, params):
        self.sequence += 1
        self.socket.send(json.dumps({'id': self.sequence, 'method': method, 'params': params}))
        deadline = time.monotonic() + 10
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError('Codex response timed out')
            reply = json.loads(self.socket.recv(timeout=remaining))
            if reply.get('id') != self.sequence or 'method' in reply:
                continue
            if 'error' in reply:
                raise Rejected('Codex ' + method + ': ' + one_line(reply['error'].get('message'), 180))
            return reply['result']

    def connect(self):
        if self.socket:
            return
        try:
            from websockets.sync.client import connect
        except ImportError as exc:
            raise RuntimeError('Codex needs Python websockets >=14.2 (see README.md)') from exc
        options = dict(open_timeout=6, close_timeout=1, max_size=16 * 1024 * 1024)
        if self.endpoint:
            url = check_url(self.endpoint, {'ws', 'wss'})
            token = os.getenv('AGENT_MAIL_CODEX_WS_TOKEN')
            headers = {'Authorization': 'Bearer ' + token} if token else None
            self.socket = connect(url, additional_headers=headers, **options)
        else:
            if os.name == 'nt':
                raise ValueError('Set AGENT_MAIL_CODEX_WS to the ws:// address used by codex --remote')
            from websockets.sync.client import unix_connect
            home_dir = Path(os.getenv('CODEX_HOME') or Path.home() / '.codex')
            self.socket = unix_connect(str(home_dir / 'app-server-control/app-server-control.sock'), **options)
        self.request('initialize', {'clientInfo': {'name': 'agent_mail_notifier', 'version': '0.1.0'},
                                    'capabilities': {'experimentalApi': True}})
        self.socket.send(json.dumps({'method': 'initialized'}))

    def target(self):
        self.connect()
        status = self.request('thread/read', {'threadId': self.session})['thread']['status']
        kind = status['type']
        if kind == 'idle':
            return ('turn/start', {}), ''
        if kind != 'active' or status.get('activeFlags'):
            return None, f"Codex {kind} {' '.join(status.get('activeFlags', []))}".strip()
        turns = self.request('thread/turns/list', {'threadId': self.session, 'limit': 1,
                                                   'sortDirection': 'desc', 'itemsView': 'notLoaded'})['data']
        if turns and turns[0]['status'] == 'inProgress':
            return ('turn/steer', {'expectedTurnId': turns[0]['id']}), ''
        return None, 'Codex turn changing'

    def deliver(self, target, text, batch_id):
        method, extra = target
        self.request(method, {'threadId': self.session, 'input': [{'type': 'text', 'text': text,
                                                                    'text_elements': []}],
                              'clientUserMessageId': batch_id, **extra})


class Claude:
    def close(self):
        pass

    def target(self):
        return True, ''

    def deliver(self, target, text, batch_id):
        # Claude splits monitor stdout on newlines. One write is one short batch.
        sys.stdout.buffer.write((text.replace('\n', '  ／  ') + '\n').encode('utf-8'))
        sys.stdout.buffer.flush()


class OpenCode:
    def __init__(self, session, endpoint):
        self.session = session
        self.endpoint = endpoint
        self.executable = shutil.which('opencode.exe' if os.name == 'nt' else 'opencode')
        if os.name == 'nt' and not self.executable:
            shim = shutil.which('opencode.cmd')
            if shim:
                # Invoke npm's native binary directly. A .cmd shim would reparse mail as shell text.
                prefix = Path(shim).parent
                for modules in (prefix / 'node_modules', prefix.parent):
                    binary = modules / 'opencode-ai/bin/opencode.exe'
                    if binary.is_file():
                        self.executable = str(binary)
                        break

    def close(self):
        pass

    def run(self, operation, data=None):
        if not self.executable:
            raise RuntimeError('The native opencode executable is missing from PATH')
        args = [self.executable, 'api', operation, '--param', 'sessionID=' + self.session]
        if self.endpoint:
            args.extend(['--server', self.endpoint])
        if data is not None:
            args.extend(['--data', json.dumps(data, ensure_ascii=True)])
        run = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, timeout=18)
        if run.returncode:
            # The CLI may lose an HTTP response after sending. The stable synthetic id
            # makes retrying exactly the same payload safe on this client.
            diagnostic = one_line(run.stderr.decode('utf-8', 'replace'), 180)
            raise RuntimeError(f'OpenCode {operation} exited {run.returncode}: {diagnostic}')
        return json.loads(run.stdout)

    def target(self):
        result = self.run('session.get')
        session = result.get('data', result)
        if session.get('id') != self.session:
            raise RuntimeError('OpenCode did not confirm the requested session ID')
        return True, ''

    def deliver(self, target, text, batch_id):
        message_id = 'msg_' + batch_id.replace('-', '')
        result = self.run('session.synthetic', {'id': message_id, 'text': text,
                                                'description': text.replace('\n', '  ／  '),
                                                'delivery': 'steer', 'resume': True})
        item = result.get('data', result)
        if item.get('id') != message_id:
            raise RuntimeError('OpenCode did not confirm the synthetic message ID')


def make_client(name, session, endpoint):
    if name == 'claude':
        return Claude()
    if name == 'codex':
        return Codex(session, endpoint)
    return OpenCode(session, endpoint)
