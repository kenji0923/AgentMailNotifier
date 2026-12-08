#!/usr/bin/env python3
"""Control the Agent Mail watcher paired with one interactive client session."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
import uuid

from clients import Rejected, format_notice, make_client
from mail_api import Mailbox, check_url, one_line

SESSION_ENV = {'codex': 'CODEX_THREAD_ID', 'claude': 'CLAUDE_CODE_SESSION_ID', 'opencode': 'OPENCODE_SESSION_ID'}
BATCH = 8


def state_root():
    custom = os.getenv('AGENT_MAIL_NOTIFIER_STATE')
    if custom:
        return Path(custom).expanduser().resolve()
    if os.name == 'nt':
        return Path(os.getenv('LOCALAPPDATA') or Path.home() / 'AppData/Local') / 'AgentMailNotifier'
    return Path(os.getenv('XDG_STATE_HOME') or Path.home() / '.local/state') / 'agent-mail-notifier'


class Store:
    def __init__(self, client, session):
        key = hashlib.sha256(session.encode()).hexdigest()[:32]
        self.folder = state_root() / (client + '-' + key)
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.folder / 'state.sqlite3', timeout=10, isolation_level=None)
        self.db.execute('CREATE TABLE IF NOT EXISTS settings (name TEXT PRIMARY KEY, value TEXT NOT NULL)')
        self.db.execute("CREATE TABLE IF NOT EXISTS mail (id INTEGER PRIMARY KEY, cursor INTEGER NOT NULL, "
                        "phase TEXT NOT NULL DEFAULT 'pending')")

    @contextmanager
    def transaction(self):
        self.db.execute('BEGIN IMMEDIATE')
        try:
            yield
        except BaseException:
            self.db.rollback()
            raise
        else:
            self.db.commit()

    def get(self, name, default=None):
        row = self.db.execute('SELECT value FROM settings WHERE name=?', (name,)).fetchone()
        return json.loads(row[0]) if row else default

    def put(self, name, value):
        self.db.execute('INSERT OR REPLACE INTO settings VALUES (?, ?)', (name, json.dumps(value)))

    def ids(self, phase):
        return [r[0] for r in self.db.execute('SELECT id FROM mail WHERE phase=? ORDER BY cursor', (phase,))]

    def remove(self, ids):
        self.db.executemany('DELETE FROM mail WHERE id=?', ((i,) for i in ids))

    def phase(self, ids, phase):
        self.db.executemany('UPDATE mail SET phase=? WHERE id=?', ((phase, i) for i in ids))

    @contextmanager
    def worker_lock(self, wait=0):
        with open(self.folder / 'worker.lock', 'a+b') as file:
            if os.name == 'nt':
                import msvcrt
                if file.tell() == 0:
                    file.write(b'0')
                    file.flush()
                file.seek(0)
                def acquire():
                    msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                def acquire():
                    fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            deadline = time.monotonic() + wait
            while True:
                try:
                    acquire()
                    break
                except (PermissionError, BlockingIOError):
                    if time.monotonic() >= deadline:
                        yield False
                        return
                    time.sleep(0.05)
            # Closing the file releases the OS lock even on an unclean exit.
            yield True

    def worker_running(self):
        with self.worker_lock() as available:
            return not available

    def health(self, mode, detail=''):
        with self.transaction():
            self.put('health', mode)
            self.put('detail', detail)
            self.put('heartbeat', time.time())


def error_text(exc):
    msg = str(exc)
    for name in ('HTTP_BEARER_TOKEN', 'AGENT_MAIL_CODEX_WS_TOKEN', 'OPENCODE_PASSWORD'):
        secret = os.getenv(name)
        if secret:
            msg = msg.replace(secret, '[redacted]')
    return one_line(msg or type(exc).__name__, 320)


def ingest(store, mail, config):
    cursor = store.get('cursor')
    page = mail.events(cursor)
    next_cursor = page['next_cursor']
    events = page['events']
    positions = [event['cursor'] for event in events]
    if (not isinstance(next_cursor, int) or next_cursor < cursor or positions != sorted(set(positions))
            or (positions and (positions[0] <= cursor or positions[-1] > next_cursor))
            or (page['has_more'] and next_cursor == cursor)):
        raise ValueError('Invalid Agent Mail delivery cursor')
    with store.transaction():
        if store.get('config') != config or not store.get('enabled'):
            return False
        store.db.executemany('INSERT OR IGNORE INTO mail(id, cursor) VALUES (?, ?)',
                             ((e['message_id'], e['cursor']) for e in events))
        store.put('cursor', next_cursor)
        store.put('last_poll', time.time())
    return page['has_more']


def cycle(store, mail, client, config, check_client=False):
    more = ingest(store, mail, config)
    pending = store.ids('pending')
    if not pending and not check_client:
        return more, 'watching', ''
    target, detail = client.target()
    if target is None:
        return more, 'waiting', detail
    if not pending:
        return more, 'watching', ''
    found, read = mail.unread(set(pending))
    with store.transaction():
        if store.get('config') != config or not store.get('enabled'):
            return False, 'stopping', ''
        store.remove(read)
    batch = [i for i in pending if i in found][:BATCH]
    if not batch:
        if len(read) < len(pending):
            return more, 'waiting', 'Older mail is outside the 1000-unread lookup window'
        return more, 'watching', ''
    previews = {i: mail.preview(found[i]) for i in batch}
    if config['client'] == 'codex':
        # An idle thread may have started work, or the active turn may have changed.
        target, detail = client.target()
        if target is None:
            return more, 'waiting', detail
    # A model can read its own mail while we resolve previews or look up the active turn.
    current, read = mail.unread(set(batch))
    ids = [i for i in batch if i in current]
    with store.transaction():
        if store.get('config') != config or not store.get('enabled'):
            return False, 'stopping', ''
        store.remove(read)
        store.phase(ids, 'sending')
    if ids:
        notice = format_notice([dict(current[i], summary=previews[i]) for i in ids])
        key = [config[k] for k in ('url', 'project', 'agent', 'client', 'session')] + ids
        batch_id = str(uuid.uuid5(uuid.NAMESPACE_URL, json.dumps(key)))
        try:
            client.deliver(target, notice, batch_id)
        except Rejected:
            with store.transaction():
                store.phase(ids, 'pending')
            raise
        except Exception:
            with store.transaction():
                store.phase(ids, 'uncertain')
            raise
        with store.transaction():
            store.remove(ids)
    return more, 'watching', ''


def worker(store, plugin):
    with store.worker_lock(wait=1.5) as acquired:
        if not acquired:
            return 0
        store.db.execute("UPDATE mail SET phase='uncertain' WHERE phase='sending'")
        config = client = mail = None
        failures = 0
        next_check = 0
        try:
            while True:
                fresh = store.get('config')
                if not fresh or not store.get('enabled'):
                    if not plugin:
                        return 0
                    if client:
                        client.close()
                    config = client = mail = None
                    time.sleep(0.4)
                    continue
                changed = fresh != config
                if changed:
                    if client:
                        client.close()
                    config = fresh
                    client = make_client(config['client'], config['session'], config['endpoint'])
                    mail = Mailbox(config['url'], config['project'], config['agent'])
                    failures = 0
                try:
                    check = changed or failures > 0 or time.monotonic() >= next_check
                    more, mode, detail = cycle(store, mail, client, config, check)
                    store.health(mode, detail)
                    if check or mode == 'waiting':
                        next_check = 0 if mode == 'waiting' else time.monotonic() + 30
                    failures = 0
                    delay = 0.1 if more else config['interval']
                except Exception as exc:
                    store.health('reconnecting', error_text(exc))
                    mail.version = None
                    failures += 1
                    delay = min(60, config['interval'] * 2 ** min(failures - 1, 5))
                finally:
                    client.close()
                end = time.monotonic() + delay
                while time.monotonic() < end and store.get('enabled') and store.get('config') == config:
                    time.sleep(min(0.4, max(0, end - time.monotonic())))
        finally:
            if client:
                client.close()


def report(store, client, session):
    config = store.get('config', {})
    alive = store.worker_running()
    enabled = store.get('enabled', False)
    mode = store.get('health', 'starting')
    now = time.time()
    if not enabled:
        settling = alive and (client != 'claude' or store.ids('sending'))
        mode = 'stopping' if settling else 'stopped'
    elif not alive:
        mode = 'waiting-for-Claude-plugin' if client == 'claude' else 'worker-offline'
    elif now - store.get('heartbeat', 0) > max(90, 3 * config.get('interval', 5)):
        mode = 'stale'
    uncertain = store.ids('uncertain')
    if not alive:
        uncertain += store.ids('sending')
    poll = store.get('last_poll')
    last = datetime.fromtimestamp(poll, timezone.utc).isoformat(timespec='seconds') if poll else '-'
    text = f"{client} {session} | {mode} | {config.get('agent', '-')} @ {config.get('project', '-')}"
    text += f" | pending={len(store.ids('pending'))} | last_poll={last}"
    if uncertain:
        text += ' | delivery unconfirmed: ' + ','.join(map(str, uncertain))
    if mode in ('waiting', 'reconnecting'):
        text += ' | ' + store.get('detail', '')
    return mode, text


def start(store, args, client, session):
    url = check_url(args.url, {'http', 'https'})
    endpoint = {'codex': args.codex_ws, 'opencode': args.opencode_server}.get(client) or ''
    if endpoint:
        check_url(endpoint, {'ws', 'wss'} if client == 'codex' else {'http', 'https'})
    config = dict(client=client, session=session, url=url, project=args.project, agent=args.agent,
                  interval=args.interval, endpoint=endpoint)
    with store.transaction():
        old = store.get('config', {})
        rebound = any(old.get(k) != config[k] for k in ('url', 'project', 'agent'))
        if rebound and old and (store.get('enabled') or store.db.execute('SELECT 1 FROM mail LIMIT 1').fetchone()):
            raise ValueError('This session has another mailbox. Stop it and resolve pending delivery before switching.')
        config['generation'] = (str(uuid.uuid4()) if rebound or args.from_now
                                else old.get('generation'))
        if rebound or args.from_now:
            tail = Mailbox(url, args.project, args.agent).events()['next_cursor']
            if not isinstance(tail, int) or tail < 0:
                raise ValueError('Invalid Agent Mail tail cursor')
            store.put('cursor', tail)
            store.put('last_poll', time.time())
        if old != config or not store.get('enabled'):
            store.put('health', 'starting')
            store.put('detail', '')
            store.put('heartbeat', time.time())
        store.put('config', config)
        store.put('enabled', True)
    if client != 'claude' and (not store.worker_running() or store.get('health') == 'starting'):
        store.health('starting')
        command = [sys.executable, str(Path(__file__).resolve()), 'worker', '--client', client, '--session', session]
        if os.name == 'nt':
            options = {'creationflags': subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
        else:
            options = {'start_new_session': True}
        subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, **options)
    deadline = time.monotonic() + 5
    while True:
        mode, line = report(store, client, session)
        if mode not in ('worker-offline', 'waiting-for-Claude-plugin', 'starting') or time.monotonic() >= deadline:
            print(line)
            return 0 if mode in ('watching', 'waiting') else 1
        time.sleep(0.15)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    for name in ('start', 'status', 'stop', 'resolve', 'monitor', 'worker'):
        cmd = commands.add_parser(name)
        cmd.add_argument('--client', choices=SESSION_ENV, required=True)
        cmd.add_argument('--session', help='Defaults to the current client session in its tool shell')
        if name == 'start':
            cmd.add_argument('--url', default=os.getenv('AGENT_MAIL_URL') or 'http://127.0.0.1:8765/mcp/')
            cmd.add_argument('--project', required=True)
            cmd.add_argument('--agent', required=True)
            cmd.add_argument('--interval', type=int, choices=range(1, 301), metavar='SECONDS', default=5)
            cmd.add_argument('--codex-ws', default=os.getenv('AGENT_MAIL_CODEX_WS'))
            cmd.add_argument('--opencode-server', default=os.getenv('AGENT_MAIL_OPENCODE_SERVER'))
            cmd.add_argument('--from-now', action='store_true', help='Explicitly reset an expired cursor to the current tail')
        if name == 'resolve':
            cmd.add_argument('--id', type=int, required=True, nargs='+')
            cmd.add_argument('--outcome', choices=('displayed', 'retry'), required=True)
    args = parser.parse_args(argv)
    client = args.client
    session = args.session or os.getenv(SESSION_ENV[client])
    if not session:
        parser.error(f'Pass --session ID or run in a shell with {SESSION_ENV[client]}')
    if os.name != 'nt':
        os.umask(0o077)
    store = Store(client, session)
    try:
        if args.command == 'start':
            return start(store, args, client, session)
        if args.command in ('worker', 'monitor'):
            if (client == 'claude') != (args.command == 'monitor'):
                parser.error('Claude uses the plugin monitor. Codex and OpenCode use the detached worker.')
            return worker(store, client == 'claude')
        if args.command == 'stop':
            store.put('enabled', False)
            if client != 'claude':
                # A subsequent start can now inherit fresh environment values.
                with store.worker_lock(wait=12) as settled:
                    if not settled:
                        print(report(store, client, session)[1])
                        return 1
        if args.command == 'resolve':
            with store.transaction():
                if not set(args.id) <= set(store.ids('uncertain')):
                    raise ValueError('Resolve only unconfirmed IDs shown by status after starting the watcher.')
                if args.outcome == 'displayed':
                    store.remove(args.id)
                else:
                    store.phase(args.id, 'pending')
        print(report(store, client, session)[1])
        return 0
    finally:
        store.db.close()


if __name__ == '__main__':
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception as exc:
        print(error_text(exc), file=sys.stderr)
        sys.exit(1)
