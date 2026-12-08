import io
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

SCRIPTS = Path(__file__).resolve().parents[1] / 'skills/agent-mail-notifier/scripts'
sys.path.insert(0, str(SCRIPTS))
from clients import Codex, OpenCode, Rejected, format_notice
from mail_api import Mailbox, MailError, bearer_token, sse_reply, summary
from notifier import Store, cycle, report


class Inbox:
    def __init__(self):
        self.events_by_cursor = []
        self.rows = {}

    def add(self, id, cursor, subject='Test subject'):
        self.events_by_cursor.append({'message_id': id, 'cursor': cursor})
        self.rows[id] = {'id': id, 'from': 'SnowyOak', 'subject': subject}

    def events(self, cursor):
        events = [e for e in self.events_by_cursor if e['cursor'] > cursor]
        return {'events': events, 'next_cursor': events[-1]['cursor'] if events else cursor, 'has_more': False}

    def unread(self, ids):
        found = {i: self.rows[i] for i in ids if i in self.rows}
        return found, ids - found.keys()

    def preview(self, row):
        return row['subject']


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        env = patch.dict(os.environ, {'AGENT_MAIL_NOTIFIER_STATE': temp.name})
        env.start()
        self.addCleanup(env.stop)
        self.store = Store('codex', 'one-thread')
        self.addCleanup(self.store.db.close)
        self.config = dict(url='http://localhost/mcp/', project='/project', agent='AmberRiver', client='codex', session='one-thread')
        for k, v in [('config', self.config), ('enabled', True), ('cursor', 10)]:
            self.store.put(k, v)
        self.mail = Inbox()
        self.client = Mock()
        self.client.target.return_value = (True, '')

    def cycle(self):
        return cycle(self.store, self.mail, self.client, self.config)

    def test_busy_then_read_and_batch_new_mail_without_replay(self):
        self.mail.add(900, 12)
        self.client.target.return_value = (None, 'waitingOnApproval')
        self.assertEqual(self.cycle()[1], 'waiting')
        self.assertEqual(self.store.get('cursor'), 12)
        self.client.deliver.assert_not_called()
        del self.mail.rows[900]
        self.mail.add(15, 13, 'Build passed')
        self.mail.add(16, 18, 'Ready for review')
        self.client.target.return_value = (True, '')
        self.cycle()
        self.cycle()
        self.client.deliver.assert_called_once()
        self.assertEqual(self.client.deliver.call_args.args[1],
                         '[Agent Mail #15] SnowyOak → Build passed\n[Agent Mail #16] SnowyOak → Ready for review')
        self.assertEqual(self.store.ids('pending'), [])

    def test_read_during_preview(self):
        self.mail.add(7, 12)
        def read(row):
            del self.mail.rows[row['id']]
            return 'summary'
        self.mail.preview = read
        self.cycle()
        self.client.deliver.assert_not_called()
        self.assertEqual(self.store.ids('pending'), [])

    def test_unconfirmed_send_survives_restart_without_duplicate(self):
        self.mail.add(3, 15)
        self.client.deliver.side_effect = TimeoutError('ambiguous')
        with self.assertRaises(TimeoutError):
            self.cycle()
        reopened = Store('codex', 'one-thread')
        self.addCleanup(reopened.db.close)
        cycle(reopened, self.mail, self.client, self.config)
        self.client.deliver.assert_called_once()
        self.assertEqual(reopened.ids('uncertain'), [3])
        self.assertIn('delivery unconfirmed: 3', report(reopened, 'codex', 'one-thread')[1])

    def test_rejected_turn_rechecks_unread_before_retry(self):
        self.mail.add(3, 21)
        self.client.deliver.side_effect = Rejected('turn changed')
        with self.assertRaises(Rejected):
            self.cycle()
        self.assertEqual(self.store.ids('pending'), [3])
        del self.mail.rows[3]
        self.cycle()
        self.client.deliver.assert_called_once()

    def test_cursor_rollback_and_single_worker(self):
        self.mail.events = lambda _: {'events': [{'cursor': 20}], 'next_cursor': 20, 'has_more': False}
        with self.assertRaises(KeyError):
            self.cycle()
        self.assertEqual(self.store.get('cursor'), 10)
        with self.store.worker_lock() as first, self.store.worker_lock() as second:
            self.assertTrue(first)
            self.assertFalse(second)


class ProtocolTests(unittest.TestCase):
    def test_token_file_is_parsed_as_data_and_env_has_priority(self):
        with TemporaryDirectory() as tmp:
            file = Path(tmp) / 'agent-mail.env'
            file.write_text('UNRELATED=x\nexport HTTP_BEARER_TOKEN="fixture-token"\n')
            with patch.dict(os.environ, {'AGENT_MAIL_TOKEN_FILE': str(file), 'HTTP_BEARER_TOKEN': ''}):
                self.assertEqual(bearer_token(), 'fixture-token')
                with patch.dict(os.environ, {'HTTP_BEARER_TOKEN': 'process-token'}):
                    self.assertEqual(bearer_token(), 'process-token')
                file.write_text('UNRELATED=fixture-token\n')
                with self.assertRaises(MailError):
                    bearer_token()

    def test_summary_replies_controls_and_sse(self):
        self.assertEqual(summary('\n Summary: Build passed\nDetails', 'Re: Original subject'), 'Build passed')
        self.assertEqual(summary('ordinary body', '\x1b[31mBuild\x1b[0m\nreport'), 'Build report')
        self.assertEqual(summary('ordinary body', ''), '(no subject)')
        self.assertEqual(len(summary('Summary: ' + 'x' * 200, '')), 160)
        stream = io.BytesIO(b': heartbeat\n\ndata: {"method":"ping"}\n\nevent: message\ndata: {"id":2,\ndata: "result":{}}\n\n')
        self.assertEqual(sse_reply(stream, 2), {'id': 2, 'result': {}})
        self.assertNotIn('\n', format_notice([{'id': 3, 'from': 'x\ny', 'summary': 'preview'}]))

    def test_summary_from_an_older_message(self):
        legacy_header = '\u6982\u8981\uff1a'
        self.assertEqual(summary(f'{legacy_header} Build passed', 'Re: Original subject'), 'Build passed')

    def test_truncated_unread_page_retains_unknown_ids(self):
        mail = Mailbox('http://localhost/mcp/', 'p', 'a')
        mail.tool = Mock(side_effect=lambda name, **a: [{'id': i} for i in range(1, a['limit']+1)])
        found, removed = mail.unread({999, 1200})
        self.assertEqual(set(found), {999})
        self.assertEqual(removed, set())
        self.assertTrue(all(c.kwargs['mark_read'] is False for c in mail.tool.call_args_list))

    def test_codex_active_idle_and_approval(self):
        client = Codex('my-thread', '')
        client.connect = Mock()
        client.request = Mock(side_effect=[{'thread': {'status': {'type': 'active', 'activeFlags': []}}},
                                           {'data': [{'id': 'turn1', 'status': 'inProgress'}]}, {'turnId': 'turn1'}])
        target, _ = client.target()
        client.deliver(target, 'mail', 'stable')
        method, args = client.request.call_args.args
        self.assertEqual((method, args['expectedTurnId'], args['threadId']), ('turn/steer', 'turn1', 'my-thread'))
        client.request = Mock(side_effect=[{'thread': {'status': {'type': 'idle'}}}, {},
                                           {'thread': {'status': {'type': 'active', 'activeFlags': ['waitingOnUserInput']}}}])
        target, _ = client.target()
        client.deliver(target, 'mail', 'stable')
        self.assertEqual(client.request.call_args.args[0], 'turn/start')
        self.assertIsNone(client.target()[0])

    def test_opencode_uses_synthetic_message_id_and_visible_preview(self):
        client = OpenCode('ses_example', '')
        client.run = Mock(side_effect=[{'data': {'id': 'ses_example'}}, {'data': {'id': 'msg_key'}}])
        target, _ = client.target()
        first = '[Agent Mail #7] SnowyOak → Build passed'
        second = '[Agent Mail #8] AmberRiver → Ready for review'
        client.deliver(target, first + '\n' + second, 'key')
        operation, body = client.run.call_args.args
        self.assertEqual(operation, 'session.synthetic')
        self.assertEqual(body, dict(id='msg_key', text=first + '\n' + second,
                                    description=first + '  /  ' + second, delivery='steer', resume=True))


if __name__ == '__main__':
    unittest.main()
