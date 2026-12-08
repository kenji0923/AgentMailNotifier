"""Loopback tests at the shell / MCP / client protocol boundaries."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / 'skills/agent-mail-notifier/scripts'
PROJECT = '/test/shared project'


def wait_for(test, timeout=9):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if test():
            return
        time.sleep(0.05)
    raise AssertionError('Timed out waiting for ' + repr(test))


class MailServer(ThreadingHTTPServer):
    def __init__(self):
        super().__init__(('127.0.0.1', 0), MailHandler)
        self.events = []
        self.rows = {}
        self.after = []
        self.url = 'http://127.0.0.1:%d/mcp/' % self.server_port

    def add(self, id, subject, body):
        self.rows[id] = dict(id=id, subject=subject, body_md=body, **{'from': 'SnowyOak'})
        self.events.append({'cursor': len(self.events) + 1, 'message_id': id})


class MailHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        if self.headers.get('Authorization') != 'Bearer test-only':
            self.send_error(401)
            return
        req = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        server = self.server
        method = req['method']
        if method == 'initialize':
            data = {'protocolVersion': '2025-03-26', 'capabilities': {}}
        elif self.headers.get('Mcp-Session-Id') != 'test-session':
            self.send_error(404)
            return
        elif method == 'notifications/initialized':
            self.send_response(202)
            self.end_headers()
            return
        elif method == 'tools/call':
            params = req['params']
            args = params['arguments']
            assert (args['agent_name'], args['project_key']) == ('AmberRiver', PROJECT)
            if params['name'] == 'fetch_inbox_events':
                tail = len(server.events)
                after = args.get('after', tail)
                value = dict(events=server.events[after:tail], next_cursor=tail, has_more=False)
                if 'after' in args:
                    server.after.append(after)
            elif params['name'] == 'fetch_inbox':
                assert args['mark_read'] is False and args['unread_only'] is True
                value = [{k:v for k,v in row.items() if k != 'body_md'} for row in server.rows.copy().values()]
            else:
                raise AssertionError(params['name'])
            data = {'content': [{'type': 'text', 'text': json.dumps(value)}]}
        else:
            assert method == 'resources/read'
            uri = req['params']['uri']
            assert uri.endswith('?project=%2Ftest%2Fshared+project')
            id = int(uri.split('?')[0].split('/')[-1])
            data = {'contents': [{'uri': uri, 'text': json.dumps(server.rows[id])}]}
        self.send_response(200)
        self.send_header('Mcp-Session-Id', 'test-session')
        self.send_header('Content-Type', 'text/event-stream')
        self.end_headers()
        reply = {'jsonrpc': '2.0', 'id': req['id'], 'result': data}
        self.wfile.write(b': ping\n\nevent: message\ndata: ' + json.dumps(reply).encode() + b'\n\n')


class WireTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.env = dict(os.environ, AGENT_MAIL_NOTIFIER_STATE=self.temp.name, HTTP_BEARER_TOKEN='test-only',
                        XDG_CACHE_HOME=self.temp.name + '/cache', XDG_CONFIG_HOME=self.temp.name + '/config',
                        XDG_DATA_HOME=self.temp.name + '/data', POWERSHELL_TELEMETRY_OPTOUT='1')
        self.server = MailServer()
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.server.add(100, 'old mail', 'before the watcher')

    def run_cli(self, shell, client, verb, *args):
        if shell == 'bash':
            command = ['bash', str(SCRIPTS / 'agent-mail.sh')]
        else:
            command = [shell, '-NoProfile', '-File', str(SCRIPTS / 'agent-mail.ps1')]
        result = subprocess.run(command + [verb, '--client', client, '--session', 'test-session', *args],
                                env=self.env, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
        return result.stdout.decode('utf-8')

    def test_codex_websocket_bash(self):
        self.check_codex('bash')

    def test_codex_websocket_powershell(self):
        self.check_codex(self.powershell())

    def powershell(self):
        shell = os.getenv('PWSH') or shutil.which('pwsh') or shutil.which('powershell')
        if not shell:
            self.skipTest('set PWSH to a PowerShell executable')
        return shell

    def check_codex(self, shell):
        try:
            from websockets.sync.server import serve
        except ImportError:
            self.skipTest('websockets required for the Codex adapter')
        target = {'type': 'active', 'activeFlags': ['waitingOnApproval']}
        calls = queue.Queue()
        def rpc(ws):
            for raw in ws:
                req = json.loads(raw)
                method = req['method']
                if method == 'initialized':
                    continue
                if method == 'initialize':
                    result = {'userAgent': 'test'}
                elif method == 'thread/read':
                    result = {'thread': {'status': target}}
                elif method == 'thread/turns/list':
                    result = {'data': [{'id': 'current', 'status': 'inProgress'}]}
                else:
                    calls.put(req)
                    result = {'turnId': 'current'}
                ws.send(json.dumps({'id': req['id'], 'result': result}))
        host = serve(rpc, '127.0.0.1', 0)
        threading.Thread(target=host.serve_forever, daemon=True).start()
        self.addCleanup(host.shutdown)
        url = 'ws://127.0.0.1:%d' % host.socket.getsockname()[1]
        def cli(verb, *extra):
            return self.run_cli(shell, 'codex', verb, *extra)
        args = ['--project', PROJECT, '--agent', 'AmberRiver', '--url', self.server.url,
                '--codex-ws', url, '--interval', '1']
        self.assertIn('waiting', cli('start', *args))
        self.addCleanup(cli, 'stop')
        self.server.add(240, 'stale', 'already read')
        self.server.add(311, 'Re: previous subject', 'Summary: Work is in progress\nprivate details')
        wait_for(lambda: 3 in self.server.after)
        del self.server.rows[240]
        target['activeFlags'] = []
        req = calls.get(timeout=8)
        self.assertEqual(req['method'], 'turn/steer')
        self.assertEqual(req['params']['expectedTurnId'], 'current')
        self.assertEqual(req['params']['input'][0]['text'], '[Agent Mail #311] SnowyOak → Work is in progress')
        self.assertIn('stopped', cli('stop'))
        self.server.add(412, 'idle notice', 'body without summary')
        target['type'] = 'idle'
        self.assertIn('watching', cli('start', *args))
        req = calls.get(timeout=8)
        self.assertEqual(req['method'], 'turn/start')
        self.assertEqual(req['params']['input'][0]['text'], '[Agent Mail #412] SnowyOak → idle notice')
        self.assertIn('pending=0', cli('status'))
        self.assertTrue(calls.empty())

    def test_claude_monitor_powershell(self):
        self.check_claude(self.powershell())

    def test_claude_monitor_bash(self):
        self.check_claude('bash')

    def check_claude(self, shell):
        proc = subprocess.Popen([sys.executable, str(SCRIPTS / 'notifier.py'), 'monitor', '--client', 'claude',
                                 '--session', 'test-session'], env=self.env, stdout=subprocess.PIPE)
        def cleanup():
            proc.terminate()
            proc.wait(timeout=5)
            proc.stdout.close()
        self.addCleanup(cleanup)
        lines = queue.Queue()
        def read_lines():
            for line in proc.stdout:
                lines.put(line.decode().strip())
        threading.Thread(target=read_lines, daemon=True).start()
        def cli(verb, *extra):
            return self.run_cli(shell, 'claude', verb, *extra)
        self.assertIn('watching', cli('start', '--project', PROJECT, '--agent', 'AmberRiver', '--url', self.server.url, '--interval', '1'))
        for i in (408, 409):
            self.server.add(i, 'old subject', 'Summary: Sensor stable at 20 °C\nprivate details')
        self.assertEqual(lines.get(timeout=8), '[Agent Mail #408] SnowyOak → Sensor stable at 20 °C'
                                              '  /  [Agent Mail #409] SnowyOak → Sensor stable at 20 °C')
        wait_for(lambda: self.server.after.count(3) >= 2)
        self.assertTrue(lines.empty(), 'empty polls must not print anything')
        self.assertIn('stopped', cli('stop'))
        self.server.add(410, 'stopped', 'body')
        self.assertIsNone(proc.poll(), 'the plugin remains on standby until the session ends')
        self.assertIn('stopped', cli('status'))
        self.assertTrue(lines.empty())


if __name__ == '__main__':
    unittest.main()
