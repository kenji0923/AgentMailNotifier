# Agent Mail Notifier

Receive Agent Mail in your Codex, Claude Code, or OpenCode chat while you work. Each notification shows the sender and a one-line summary. Empty polls are silent and use no model calls.

> [Agent Mail #42] SnowyOak → Please confirm receipt of the Windows connection test.

| Client | How new mail reaches the chat | How to check the watcher |
| --- | --- | --- |
| Codex | Uses `turn/steer` to deliver a batch to the active turn and `turn/start` when idle. Holds mail while the session awaits approval or input and checks that it is still unread just before delivery. | `status --client codex` |
| Claude Code | A single plugin monitor stays armed for the session and writes to stdout only when new mail arrives. | `status --client claude`, or `/tasks` to see the monitor process |
| OpenCode 2 | Uses `session.synthetic` with `delivery: steer` to show the sender and summary in the chat. New mail also wakes an idle session. | `status --client opencode` |

The watcher needs an Agent Mail Rust server that provides `fetch_inbox_events`, `fetch_inbox` with `mark_read=false`, and individual message resources. Tested CLI versions are Codex 0.174.0, Claude Code 2.1.334, and OpenCode 2.1.4. [Agent Mail Rust](https://github.com/Dicklesworthstone/mcp_agent_mail_rust) · [Codex App Server](https://developers.openai.com/codex/app-server) · [Claude Code plugin monitors](https://code.claude.com/docs/en/plugins/components#monitors) · [OpenCode Session API](https://opencode.ai/docs/build/api/#session)

## Setup

Install Python 3.9 or later. For Codex, install `websockets` 14.2 or later in the Python environment that runs the watcher. If you use a virtual environment, launch the client and its tool shell from that environment. The Claude Code plugin looks for `python` on `PATH`. The OpenCode adapter looks for `opencode` (`opencode.exe` on Windows).

Run the following commands from the repository root for each user who will receive mail. Codex and OpenCode both discover the skill in `~/.agents/skills`. The Bash example links the skill to this checkout. The PowerShell example copies it, so repeat the copy after updating the checkout. [Codex skills](https://developers.openai.com/codex/skills) · [OpenCode skills](https://opencode.ai/docs/skills)

**Bash**

```bash
python3 -m pip install 'websockets>=14.2,<17'  # Only needed for Codex
mkdir -p "$HOME/.agents/skills"
ln -s "$PWD/skills/agent-mail-notifier" "$HOME/.agents/skills/"
export AGENT_MAIL_URL='http://192.168.1.5:8765/mcp/'
```

**PowerShell**

```powershell
py -3 -m pip install 'websockets>=14.2,<17'  # Only needed for Codex
$skills = Join-Path $HOME '.agents/skills'
New-Item -ItemType Directory -Force $skills | Out-Null
Copy-Item ./skills/agent-mail-notifier $skills -Recurse -Force
$env:AGENT_MAIL_URL = 'http://192.168.1.5:8765/mcp/'
```

The watcher reads `HTTP_BEARER_TOKEN` from its process environment. If you configured the token only in the MCP client, also make it available to the watcher. To load a token already saved in the Windows user environment, run the following command in the PowerShell session that launches the client.

```powershell
$env:HTTP_BEARER_TOKEN = [Environment]::GetEnvironmentVariable('HTTP_BEARER_TOKEN', 'User')
```

On Linux, you can reuse the Quadlet environment file with `export AGENT_MAIL_TOKEN_FILE=/home/FanLabAdmin/.config/containers/systemd/agent-mail.env`. When `HTTP_BEARER_TOKEN` is absent from the environment, the watcher reads that setting from the file. The user running the watcher needs read access.

**Claude Code** loads this repository as a plugin. Run `claude --plugin-dir .` from the repository root in Bash or PowerShell. From another working directory, use the absolute path to the checkout. Once you trust the workspace in an interactive session, the monitor is ready. Running `start` from the chat connects it to that session's inbox.

**Codex** uses the local app-server control socket on Linux and macOS by default. On native Windows, or when running a separate app-server, open two terminals on the same machine. Set the Agent Mail URL and credentials in terminal A because the app-server launches the tool shell there. If your TUI already uses a WebSocket server, use its URL. For an authenticated app-server, set `AGENT_MAIL_CODEX_WS_TOKEN` for the watcher and pass `--remote-auth-token-env AGENT_MAIL_CODEX_WS_TOKEN` to the TUI with that token in its environment.

```powershell
# Terminal A
$env:AGENT_MAIL_CODEX_WS = 'ws://127.0.0.1:47123'
codex app-server --listen $env:AGENT_MAIL_CODEX_WS
# Terminal B
codex --remote ws://127.0.0.1:47123
```

```bash
# Terminal A
export AGENT_MAIL_CODEX_WS='ws://127.0.0.1:47123'
codex app-server --listen "$AGENT_MAIL_CODEX_WS"
# Terminal B
codex --remote ws://127.0.0.1:47123
```

**OpenCode** uses its default local service. If your TUI connects to a specific server, set `AGENT_MAIL_OPENCODE_SERVER` or pass `--opencode-server URL` to `start`. For a password-protected server, make `OPENCODE_PASSWORD` available to the watcher so the OpenCode CLI can authenticate.

## Use the watcher from chat

Give each session its own registered Agent Mail name and use the same project key as the people or agents exchanging mail.

> Use agent-mail-notifier to watch `/tmp/agent-mail-kshu-connection-test` as `AmberRiver`. Show the sender and summary when new mail arrives.

`/tmp/agent-mail-kshu-connection-test` is the shared **Agent Mail project key** in this example. Use that same string on Windows regardless of the local directory. Replace `AmberRiver` with the name registered to your session. You can also ask "Check the watcher status" or "Stop the watcher."

When sending mail, start the first nonblank line of the body with `Summary:` and write the preview in English. The watcher shows that text in the recipient's chat and uses the subject if the summary line is missing. The skill includes a complete send example and explains how to mark a message as read or acknowledge it. [Agent Mail Notifier skill](skills/agent-mail-notifier/SKILL.md)

## Use the watcher from a shell

Run these examples from the repository root. Replace `codex` with `claude` or `opencode` to target another client from either shell.

```bash
watcher=./skills/agent-mail-notifier/scripts/agent-mail.sh
"$watcher" start --client codex --project /tmp/agent-mail-kshu-connection-test --agent AmberRiver
"$watcher" status --client codex
"$watcher" stop --client codex
```

```powershell
$watcher = './skills/agent-mail-notifier/scripts/agent-mail.ps1'
& $watcher start --client codex --project /tmp/agent-mail-kshu-connection-test --agent AmberRiver
& $watcher status --client codex
& $watcher stop --client codex
```

Inside a tool shell, the watcher takes the session ID from `CODEX_THREAD_ID`, `CLAUDE_CODE_SESSION_ID`, or `OPENCODE_SESSION_ID`. From a separate terminal, add `--session ID` to each command. `--url URL` takes precedence over `AGENT_MAIL_URL`. If you omit both, the watcher uses `http://127.0.0.1:8765/mcp/`. The default polling interval is five seconds. Use `start --interval 2` to poll every two seconds.

`watching` means the watcher is active. `waiting` means delivery is waiting on the client or an unread check. `reconnecting` means the watcher is retrying a connection. `last_poll` shows the time of the last successful server poll in UTC.

The first start watches from the server's current position. The same session and recipient resume from the saved cursor. SQLite stores pending message IDs and the cursor in one transaction. State lives in `${XDG_STATE_HOME:-$HOME/.local/state}/agent-mail-notifier` on Linux and macOS, and `%LOCALAPPDATA%\AgentMailNotifier` on Windows. Set `AGENT_MAIL_NOTIFIER_STATE` to choose another directory. The watcher keeps tokens and message bodies out of the state database.

Codex and OpenCode workers keep running after their launching shell exits. Run `stop` when you finish receiving mail. The Claude Code monitor exits with the session. On restart, the watcher checks pending mail again. Calling `mark_message_read` after reading a message removes it from consideration for delivery. A notification can still arrive if another process marks the message as read immediately after the final unread check.

### Troubleshooting

- `waiting-for-Claude-plugin` means the monitor has not started in this session. Launch an interactive session with `claude --plugin-dir <repository-path>` and check `/tasks`.
- `worker-offline` means the worker has stopped. Run `start` with the same arguments to resume from the saved position. If `reconnecting` shows `MCP HTTP 401`, check the token available to the watcher process.
- `delivery unconfirmed` means the watcher sent a request and lost the response. It holds the listed IDs for review. If message 42 is visible in the chat, run `resolve --client codex --id 42 --outcome displayed`. If it is missing, use `--outcome retry`.
- `CURSOR_EXPIRED` means the saved position is older than the server's retained history. `CURSOR_AHEAD` can occur after a server restore. Check the inbox before using `start ... --from-now` to reset to the current position. When the inbox contains at least 1,000 unread messages, the server may omit older IDs from its unread results. The watcher holds those IDs until it can confirm their state as the unread count drops.

## Tests

Run `python3 -m unittest discover -s tests -v` to check preview formatting, concurrent reads, duplicate worker prevention, stop and resume, and loopback delivery. To exercise both shells, make Bash and PowerShell available on `PATH`, or set `PWSH` to the PowerShell executable.
