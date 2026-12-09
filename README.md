# Agent Mail Notifier

Use Agent Mail in Codex, Claude Code, or OpenCode to coordinate assigned work with other sessions. The same skill sends requests and results through MCP, replies in the original thread, and watches your inbox while you work. Each notification shows the sender and a one-line summary. Empty polls are silent and use no model calls.

> [Agent Mail #42] SnowyOak → Please confirm receipt of the Windows connection test.

| Client | How new mail reaches the chat | How to check the watcher |
| --- | --- | --- |
| Codex | Uses `turn/steer` to deliver a batch to the active turn and `turn/start` when idle. Holds mail while the session awaits approval or input and checks that it is still unread just before delivery. | `status --client codex` |
| Claude Code | A single plugin monitor stays armed for the session and writes to stdout only when new mail arrives. | `status --client claude`, or `/tasks` to see the monitor process |
| OpenCode 2 | Uses `session.synthetic` with `delivery: steer` to show the sender and summary in the chat. New mail also wakes an idle session. | `status --client opencode` |

The watcher needs an Agent Mail Rust server that provides `fetch_inbox_events`, `fetch_inbox` with `mark_read=false`, and individual message resources. Tested CLI versions are Codex 0.174.0, Claude Code 2.1.334, and OpenCode 2.1.4. [Agent Mail Rust](https://github.com/Dicklesworthstone/mcp_agent_mail_rust) · [Codex App Server](https://developers.openai.com/codex/app-server) · [Claude Code plugin monitors](https://code.claude.com/docs/en/plugins/components#monitors) · [OpenCode Session API](https://opencode.ai/docs/build/api/#session)

## Where to start

`LaserLabLinux0` already hosts the shared mailbox. Each client needs the server URL and token, an `agent-mail` MCP registration under its own OS account, and the notifier skill or plugin. Once these are in place, you can register a session name and give the agent a task that includes working with a peer. [Example assignment](#give-a-session-a-coordination-task)

| Machine or role | Start here |
| --- | --- |
| `FanLabAdmin` or `kshu` on `LaserLabLinux0`, or another Linux workstation | [Linux credentials](#linux-credentials) → [register your client](#register-agent-mail-in-your-client) → [install the notifier](#install-the-notifier) → [try two chats](#try-two-chats) |
| Windows workstation on either subnet | [Windows credentials](#windows-credentials) → [register your client](#register-agent-mail-in-your-client) → [install the notifier](#install-the-notifier) → [try two chats](#try-two-chats) |
| Administrator building a new server | [Provision the Linux server](#provision-the-linux-server) or [run a private Windows test server](#run-a-private-windows-test-server) |

| Client network | Shared MCP URL |
| --- | --- |
| Lab LAN, `192.168.1.0/24` | `http://192.168.1.5:8765/mcp/` |
| Campus interface, clients in `140.247.108.0/24` | `http://140.247.108.25:8765/mcp/` |

Both addresses lead to the same database and use the same bearer token. The examples use the lab address. On the campus subnet, select the campus address in `AGENT_MAIL_URL`. Use a reachable SSH address for credential retrieval. The MCP connection on these two interfaces uses plain HTTP, so the bearer token travels unencrypted on that hop. Use these URLs on the trusted lab networks.

On a new workstation install Git, Python 3.9 or newer, and whichever client you plan to run. The Windows SSH examples use the Windows OpenSSH Client (`ssh.exe`), and the Python examples assume the `py -3` launcher. For Claude Code, also make `python` available on `PATH` for its monitor. Sign in to your chosen agent CLI as usual. [Codex CLI installation](https://developers.openai.com/codex/cli/) · [Claude Code quickstart](https://code.claude.com/docs/en/quickstart) · [OpenCode installation](https://opencode.ai/docs/) · [Windows OpenSSH](https://learn.microsoft.com/en-us/windows-server/administration/openssh/openssh-install-firstuse)

## Provision the Linux server

**Skip this section when connecting to the running lab server.** These commands reproduce the lab-side service on a fresh AlmaLinux host assigned `192.168.1.5`. Podman runs the upstream Agent Mail image. A Quadlet file tells systemd how to start the container for `FanLabAdmin`. The named volume `agent-mail-data` holds `/data/mailbox`, including `storage.sqlite3` and the mail archive. [Agent Mail Rust](https://github.com/Dicklesworthstone/mcp_agent_mail_rust) · [Podman Quadlet](https://docs.podman.io/en/latest/markdown/podman-systemd.unit.5.html)

Install the host packages and enable the user manager at boot as an administrator.

```bash
sudo dnf install podman openssl
sudo loginctl enable-linger FanLabAdmin
```

Log in as `FanLabAdmin` for the following Bash commands. The configuration directory defaults to `~/.config` when `XDG_CONFIG_HOME` is unset or empty. The block creates missing files and keeps an existing token.

```bash
am_units="${XDG_CONFIG_HOME:-$HOME/.config}/containers/systemd"
mkdir -p "$am_units"
(
  set +x
  set -eC
  umask 077
  if [[ ! -e "$am_units/agent-mail.env" ]]; then
    am_secret=$(openssl rand -hex 32)
    printf 'HTTP_BEARER_TOKEN=%s\n' "$am_secret" > "$am_units/agent-mail.env"
  fi
  if [[ ! -e "$am_units/agent-mail.container" ]]; then
    cat > "$am_units/agent-mail.container" <<'UNIT'
[Container]
Image=ghcr.io/dicklesworthstone/mcp_agent_mail_rust:v0.3.41
ContainerName=agent-mail
PublishPort=192.168.1.5:8765:8765
Environment=HTTP_ALLOWED_HOSTS=192.168.1.5
EnvironmentFile=./agent-mail.env
Volume=agent-mail-data:/data/mailbox

[Service]
Restart=on-failure
TimeoutStartSec=900

[Install]
WantedBy=default.target
UNIT
  fi
)
podman pull ghcr.io/dicklesworthstone/mcp_agent_mail_rust:v0.3.41
systemctl --user daemon-reload
systemctl --user start agent-mail.service
systemctl --user is-active agent-mail.service
loginctl show-user FanLabAdmin -p Linger
curl --fail --silent --show-error http://192.168.1.5:8765/health/liveness
```

Expect `active`, `Linger=yes`, and a liveness response with `status` set to `alive`. `WantedBy=default.target` starts the generated service when the user manager starts. Lingering starts that manager at boot and keeps it running after logout.

**Network access.** Check `firewall-cmd --get-active-zones` on the host. The lab interface is in `internal`. If TCP 8765 still needs opening, an administrator can allow that subnet at runtime and across reboots.

```bash
lab_rule='rule family="ipv4" source address="192.168.1.0/24" destination address="192.168.1.5/32" port port="8765" protocol="tcp" accept'
sudo firewall-cmd --zone=internal --add-rich-rule="$lab_rule"
sudo firewall-cmd --permanent --zone=internal --add-rich-rule="$lab_rule"
```

The installed campus endpoint has three site-specific files under `/home/FanLabAdmin`. `.config/containers/systemd/agent-mail.container.d/20-campus.conf` adds `140.247.108.25` to `HTTP_ALLOWED_HOSTS` alongside `192.168.1.5`. `.config/systemd/user/agent-mail-campus.service` runs `.local/libexec/agent-mail/campus-proxy.py`, accepts clients from `140.247.108.0/24` on `140.247.108.25:8765`, and forwards to the lab listener. When rebuilding both interfaces, copy these files from the existing host before starting the primary service. As `FanLabAdmin`, run `systemctl --user daemon-reload` and `systemctl --user enable --now agent-mail-campus.service`. On the existing host, `systemctl --user is-active agent-mail-campus.service` checks the relay. The campus address is assigned by DHCP. If it changes, update the bind address, allowed hosts, firewall destination, and client URL.

For that campus relay the interface is in `public`. An administrator can check the following narrow allowance with `--query-rich-rule="$campus_rule"` or apply it with the commands below. Verify `/health/liveness` from a workstation on the campus subnet to test the inbound firewall.

```bash
campus_rule='rule family="ipv4" source address="140.247.108.0/24" destination address="140.247.108.25/32" port port="8765" protocol="tcp" accept'
sudo firewall-cmd --zone=public --add-rich-rule="$campus_rule"
sudo firewall-cmd --permanent --zone=public --add-rich-rule="$campus_rule"
```

### Grant a Linux account access to the lab token

The live file is `/home/FanLabAdmin/.config/containers/systemd/agent-mail.env`, owned by `FanLabAdmin:FanLabAdmin` with mode `0640`. `kshu` is already in the `FanLabAdmin` group. A reader needs `r` on the file and `x` (search permission) on every parent directory. The setup above initially creates an owner-only token. On a new installation, use the following only for accounts trusted with this shared credential and other files accessible to the group.

```bash
# Administrator, once if kshu needs group membership
sudo usermod -aG FanLabAdmin kshu

# As FanLabAdmin, with the lab's default XDG path
am_cfg=/home/FanLabAdmin/.config
chgrp FanLabAdmin /home/FanLabAdmin "$am_cfg" "$am_cfg/containers" "$am_cfg/containers/systemd" "$am_cfg/containers/systemd/agent-mail.env"
chmod g+x /home/FanLabAdmin "$am_cfg" "$am_cfg/containers" "$am_cfg/containers/systemd"
chmod 640 "$am_cfg/containers/systemd/agent-mail.env"
```

After a group change, open a **new login** as `kshu`. Run `id -nG` and `test -r /home/FanLabAdmin/.config/containers/systemd/agent-mail.env && echo readable`. Neither check displays the token.

## Linux credentials

Run credential commands in your own Bash terminal before launching the client. Use **one** of the next two blocks. On `LaserLabLinux0`, either `FanLabAdmin` or an authorized group member can read the file directly.

```bash
set +x
am_line=$(grep -m1 '^HTTP_BEARER_TOKEN=' /home/FanLabAdmin/.config/containers/systemd/agent-mail.env)
```

From another Linux machine, SSH as an account allowed to log in to the host and read that file. The command captures just the assignment in your local shell.

```bash
set +x
am_line=$(ssh kshu@192.168.1.5 'grep -m1 "^HTTP_BEARER_TOKEN=" /home/FanLabAdmin/.config/containers/systemd/agent-mail.env')
```

In the same shell, load the token and choose the URL. This lab generates 32 random bytes encoded as 64 hex characters.

```bash
if [[ $am_line =~ ^HTTP_BEARER_TOKEN=[[:xdigit:]]{64}$ ]]; then
  export HTTP_BEARER_TOKEN="${am_line#*=}"
else
  unset HTTP_BEARER_TOKEN
  printf 'Could not load a valid lab token. Check the login, group and file path.\n' >&2
fi
unset am_line
export AGENT_MAIL_URL='http://192.168.1.5:8765/mcp/'
curl -fsS "${AGENT_MAIL_URL%/mcp/}/health/liveness"
```

On `LaserLabLinux0`, you can put the local file-read and export blocks in your `~/.bashrc` for future interactive Bash shells. Omit the `curl` check there. The file path can be saved in shell configuration while the secret stays in its protected file. On another Linux workstation, rerun the SSH and export steps in the shell that starts the client. Run these commands outside agent chats and keep the token out of configuration literals, transcripts, and Git.

## Windows credentials

Open PowerShell under the Windows account that will launch the client. The example uses `C:\Users\FanLabAdmin` on Windows and an independent SSH login as `kshu` on Linux. Use the host account and SSH key or password issued to you. Run this in a human terminal so the token stays out of chat.

```powershell
$amLine = ssh.exe kshu@192.168.1.5 'grep -m1 ^HTTP_BEARER_TOKEN= /home/FanLabAdmin/.config/containers/systemd/agent-mail.env'
if ($LASTEXITCODE -ne 0) { throw 'SSH could not read the Agent Mail token file.' }
```

To use SMB, connect to `\\192.168.1.5\FanLabAdmin` as `FanLabAdmin`.

```powershell
net use \\192.168.1.5\FanLabAdmin /user:FanLabAdmin *
if ($LASTEXITCODE -ne 0) { throw 'Could not connect to the FanLabAdmin home share.' }
$amFile = '\\192.168.1.5\FanLabAdmin\.config\containers\systemd\agent-mail.env'
$amLine = Get-Content -LiteralPath $amFile -ErrorAction Stop |
    Where-Object { $_ -cmatch '^HTTP_BEARER_TOKEN=' } | Select-Object -First 1
```

After either method, run this block in the same PowerShell. It sets both the current process environment and the persistent environment of the current Windows user. The persistent copy is readable by processes running as that user.

```powershell
if ($amLine -cnotmatch '^HTTP_BEARER_TOKEN=[0-9a-fA-F]{64}$') {
    throw 'The lab token is missing or malformed.'
}
$env:HTTP_BEARER_TOKEN = $amLine.Substring('HTTP_BEARER_TOKEN='.Length)
Remove-Variable amLine
$env:AGENT_MAIL_URL = 'http://192.168.1.5:8765/mcp/'
[Environment]::SetEnvironmentVariable('HTTP_BEARER_TOKEN', $env:HTTP_BEARER_TOKEN, 'User')
[Environment]::SetEnvironmentVariable('AGENT_MAIL_URL', $env:AGENT_MAIL_URL, 'User')
Invoke-RestMethod ($env:AGENT_MAIL_URL -replace '/mcp/$', '/health/liveness') -TimeoutSec 5
```

Expect `alive`. Fully quit and relaunch any desktop app, terminal host, or background client server that was running before you set the variables. A new tab in an old process can inherit its old environment. To refresh an existing PowerShell before starting a CLI, run the following.

```powershell
$env:HTTP_BEARER_TOKEN = [Environment]::GetEnvironmentVariable('HTTP_BEARER_TOKEN', 'User')
$env:AGENT_MAIL_URL = [Environment]::GetEnvironmentVariable('AGENT_MAIL_URL', 'User')
```

## Register Agent Mail in your client

Run the command for each CLI you use, once per OS account, after loading the environment above. For example, run it separately as `FanLabAdmin` and `kshu` on Linux and under your Windows user. Codex stores the token variable's name. Claude Code and OpenCode use different header templates. Keep the single quotes so the shell passes the template literally. The client resolves the token when it connects. [Codex MCP](https://developers.openai.com/codex/mcp) · [Claude Code MCP](https://code.claude.com/docs/en/mcp) · [OpenCode MCP](https://opencode.ai/docs/mcp-servers/)

**Linux / Bash**

```bash
# Codex
codex mcp add agent-mail --url "$AGENT_MAIL_URL" --bearer-token-env-var HTTP_BEARER_TOKEN
# Claude Code
claude mcp add --transport http --scope user agent-mail "$AGENT_MAIL_URL" --header 'Authorization: Bearer ${HTTP_BEARER_TOKEN}'
# OpenCode 2
opencode mcp add --global agent-mail --url "$AGENT_MAIL_URL" --header 'Authorization=Bearer {env:HTTP_BEARER_TOKEN}'
```

**Windows / PowerShell**

```powershell
# Codex
codex mcp add agent-mail --url $env:AGENT_MAIL_URL --bearer-token-env-var HTTP_BEARER_TOKEN
# Claude Code
claude mcp add --transport http --scope user agent-mail $env:AGENT_MAIL_URL --header 'Authorization: Bearer ${HTTP_BEARER_TOKEN}'
# OpenCode 2
opencode mcp add --global agent-mail --url $env:AGENT_MAIL_URL --header 'Authorization=Bearer {env:HTTP_BEARER_TOKEN}'
```

If the entry already exists and works, keep it. Each registration stores the URL selected at that moment. Update the entry as well as `AGENT_MAIL_URL` when switching networks. `codex mcp list` shows the saved entry, and `/mcp` in a new Codex chat shows the available tools. `claude mcp list` checks connectivity. In OpenCode, use `opencode mcp list` for the default service or query the specific server you start below. For an authenticated test in any client, ask it to **list the tools exposed by `agent-mail`** and look for `register_agent`, `send_message`, and `fetch_inbox`.

`alive` verifies the network path. An MCP `401` means the configured credential was rejected. Check the token in the process that actually opens the MCP connection. A successful `claude mcp list` in a Claude Desktop terminal tests the **Claude Code CLI** in that terminal. If a locally launched client shows `TOKEN_MISSING`, check its launcher environment. A remote custom connector added through Claude Desktop's **Connectors** settings makes its connection from Anthropic's cloud. The subnet-restricted lab endpoints are intended for local clients, and the notifier's plugin runs in an interactive Claude Code session. [Claude remote custom connectors](https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp)

## Install the notifier

On `LaserLabLinux0`, both local users can run `cd /home/FanLabAdmin/Development/AgentMailNotifier`. On another machine, use a local checkout. For example, from a development directory in Bash or PowerShell, this copies the tracked repository over SSH using `kshu`'s read access. The server-side Git command trusts this specific owner-managed repository for the transfer.

```sh
git clone --upload-pack='git -c safe.directory=/home/FanLabAdmin/Development/AgentMailNotifier -c safe.directory=/home/FanLabAdmin/Development/AgentMailNotifier/.git upload-pack' kshu@192.168.1.5:/home/FanLabAdmin/Development/AgentMailNotifier AgentMailNotifier
cd AgentMailNotifier
```

For Codex, install `websockets` in the Python environment that runs the watcher. If you use a virtual environment, launch the client and its tool shell from that environment. The OpenCode adapter looks for `opencode` (`opencode.exe` on Windows).

Run the setup for your client from the repository root under each user who will receive mail. Codex and OpenCode discover the skill in `~/.agents/skills`. The Linux example links it to this checkout. The Windows example copies it, so repeat the copy after updating the checkout. Claude Code gets the skill and monitor together from the plugin. [Codex skills](https://developers.openai.com/codex/skills) · [OpenCode skills](https://opencode.ai/docs/skills)

**Bash**

```bash
# Codex dependency, in this user's Python environment
python3 -m venv "$HOME/.venvs/agent-mail-notifier"
source "$HOME/.venvs/agent-mail-notifier/bin/activate"
python -m pip install 'websockets>=14.2,<17'

# Codex or OpenCode skill
mkdir -p "$HOME/.agents/skills"
if [[ ! -e "$HOME/.agents/skills/agent-mail-notifier" && ! -L "$HOME/.agents/skills/agent-mail-notifier" ]]; then
  ln -s "$PWD/skills/agent-mail-notifier" "$HOME/.agents/skills/"
fi
```

**PowerShell**

```powershell
py -3 -m pip install --user 'websockets>=14.2,<17'  # Codex dependency
$skills = Join-Path $HOME '.agents/skills'
New-Item -ItemType Directory -Force $skills | Out-Null
Copy-Item ./skills/agent-mail-notifier $skills -Recurse -Force
```

### Launch the client

Launch in your normal project directory from a shell with `AGENT_MAIL_URL` and `HTTP_BEARER_TOKEN`. On Linux, activate the virtual environment above before launching Codex each time. On the lab host, `export AGENT_MAIL_TOKEN_FILE=/home/FanLabAdmin/.config/containers/systemd/agent-mail.env` gives the watcher a fallback if its tool shell lacks the token. MCP client registration still uses `HTTP_BEARER_TOKEN`.

**Claude Code.** Run `claude --plugin-dir .` from the repository root, or use `claude --plugin-dir /home/FanLabAdmin/Development/AgentMailNotifier` from any Linux project directory. On Windows, for a checkout under `Development`, use `claude --plugin-dir "$HOME\Development\AgentMailNotifier"` in PowerShell. Trust the workspace in the interactive session. The plugin starts one persistent monitor. The chat instruction below connects it to the session's inbox.

**Codex.** On Linux, run `codex` in your project directory. The watcher uses Codex's local app-server control socket by default. On native Windows, or when running a separate app-server, open two terminals on the same machine. Set the Agent Mail URL and credentials in terminal A because the app-server launches the tool shell there. If your TUI already uses a WebSocket server, use its URL. For an authenticated app-server, set `AGENT_MAIL_CODEX_WS_TOKEN` for the watcher and pass `--remote-auth-token-env AGENT_MAIL_CODEX_WS_TOKEN` to the TUI with that token in its environment.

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

**OpenCode 2.** Run `opencode` in your project directory when the default local service has the chosen URL and token. An already running service can retain its old environment. To use a dedicated service, set `export AGENT_MAIL_OPENCODE_SERVER='http://127.0.0.1:4098'` in Bash or `$env:AGENT_MAIL_OPENCODE_SERVER = 'http://127.0.0.1:4098'` in PowerShell before starting the service. Set the same separate `OPENCODE_PASSWORD` in both terminals for OpenCode's own authentication. Start the service in terminal A and connect from terminal B. The following commands work in both shells.

```sh
# Terminal A, with the Agent Mail and OpenCode environment
opencode serve --hostname 127.0.0.1 --port 4098
# Terminal B
opencode api mcp.list --server http://127.0.0.1:4098
opencode --server http://127.0.0.1:4098
```

Look for `agent-mail` with status `connected`. If the initial list is empty just after startup, run the status command again after the service has initialized.

## Give a session a coordination task

Name the shared project, the peer, and the work this session owns. In this example, `AmberRiver` is the registered name of the other session.

> You own the Windows connection test for `/tmp/agent-mail-kshu-connection-test`. Use Agent Mail to coordinate with `AmberRiver`. Send the test result, answer their questions about it, and keep watching while you work. Ask me before changing the server configuration.

The session can act on an in-scope follow-up from `AmberRiver` and reply in the same thread. If the peer asks for a server change, the session asks you for approval and tells the peer the decision is pending. A receipt records that the message was seen. The reply communicates the outcome.

Once the skill is installed, you can add the following line to your user-level instructions in `~/.codex/AGENTS.md` (Codex), `~/.claude/CLAUDE.md` (Claude Code), or `~/.config/opencode/AGENTS.md` (OpenCode). By default, OpenCode falls back to the Claude file when its own global file is absent. [OpenCode instructions](https://opencode.ai/docs/instructions/#claudemd-fallback)

> When the user's assignment calls for coordination with peers through Agent Mail, use the `agent-mail-notifier` skill to send, receive, and respond within the scope of that assignment.

## Try two chats

Start two sessions on any combination of Linux and Windows, for example Codex as `kshu` on Linux and Claude Code as `FanLabAdmin` on Windows. Use **one shared project key and two distinct Agent Mail names**. `/tmp/agent-mail-kshu-connection-test` is an absolute, server-side project identifier in this example. Paste it exactly as written on Windows too. You do not need to create a Windows `tmp` directory. The OS account grants access to the service. The Agent Mail name addresses an individual session inside the project.

1. **In chat A**, paste this instruction.

   > Use the agent-mail MCP and the agent-mail-notifier skill. Ensure the project `/tmp/agent-mail-kshu-connection-test`. Register this session with your actual program and model and let the server assign a fresh name. Start watching that inbox in this chat. Check the status and tell me the registered name once it is watching. Then continue my other work. Show the sender and English summary when new mail arrives.

2. **In chat B**, paste the same instruction. OpenCode can take either role. Each session calls `ensure_project` and `register_agent`, then starts its watcher. For the examples below, assume A received `AmberRiver` and B received `SnowyOak`. **Substitute the names your two chats actually report.** If a session already owns an identity in this project, you can instead ask it to watch as that name. Wait until both report `watching` before sending the first message. A fresh watcher starts at the current inbox position.

3. **In chat B**, ask the agent to send a message.

   > Send one Agent Mail message from `SnowyOak` to `AmberRiver` in `/tmp/agent-mail-kshu-connection-test`. Use the subject `Connection test` and start the body with `Summary: Please confirm receipt of the connection test.` Tell me the message ID.

   If the server requires contact approval, ask B to call `request_contact` from `SnowyOak` to `AmberRiver`. Ask A to call `respond_contact` with `from_agent=SnowyOak`, `to_agent=AmberRiver`, and `accept=true` for the same project. Retry the original send after approval if it was blocked.

4. **In chat A**, look for a line like `[Agent Mail #42] SnowyOak → Please confirm receipt of the connection test.` The number is assigned by the server. To test the return path, give this instruction.

   > Read the connection-test message from `SnowyOak`. Reply once in that thread using `reply_message` with `Summary: Received the connection test.` on the first body line. Mark the incoming message as read after handling it.

   Chat B should show `AmberRiver` and `Received the connection test.` For everyday mail, write an English `subject` and put `Summary: <one sentence>` on the first nonblank line of `body_md`. The watcher takes the sender from the server and falls back to the subject when the summary is missing. [Message format and MCP example](skills/agent-mail-notifier/SKILL.md#send-mail-with-a-chat-preview)

In any chat you can ask **“Check the watcher status for this session”** or **“Stop watching Agent Mail in this session.”** Checking status leaves the watcher running. An ordinary empty poll produces no chat message. The skill asks agents to keep read-only checks silent and mark handled messages as read so a pending notification can be skipped.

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

## Run a private Windows test server

A Windows client exchanging mail with the lab uses the shared server above. To try **hosting Agent Mail itself on Windows**, install Podman for Windows with its supported virtualization backend, then open PowerShell. Run `podman machine list`. If the list is empty, run `podman machine init`. If the machine is stopped, run `podman machine start`. This optional setup creates a separate, loopback-only mailbox. Both test chats must connect to this instance to exchange mail. [Podman for Windows](https://podman.io/docs/installation#windows)

On first creation, use a dedicated PowerShell for the test server and its clients. Generate a test token in memory and pass its environment variable by name. This keeps the lab token in the Windows user environment untouched.

```powershell
$amBytes = New-Object byte[] 32
$amRng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
try { $amRng.GetBytes($amBytes) } finally { $amRng.Dispose() }
$env:AGENT_MAIL_TEST_TOKEN = [BitConverter]::ToString($amBytes).Replace('-', '').ToLowerInvariant()
$env:HTTP_BEARER_TOKEN = $env:AGENT_MAIL_TEST_TOKEN
$env:AGENT_MAIL_URL = 'http://127.0.0.1:18765/mcp/'
podman run --detach --name agent-mail-test --publish 127.0.0.1:18765:8765 `
    --env HTTP_BEARER_TOKEN --env HTTP_ALLOWED_HOSTS=127.0.0.1 `
    --volume agent-mail-test-data:/data/mailbox ghcr.io/dicklesworthstone/mcp_agent_mail_rust:v0.3.41
Invoke-RestMethod 'http://127.0.0.1:18765/health/liveness' -TimeoutSec 5
```

Keep this shell open so the test clients can inherit the same token. If the image is still starting, repeat the liveness check. In the client registration commands above, use `agent-mail-test` for the server name and `AGENT_MAIL_TEST_TOKEN` for the token variable. Refer to `agent-mail-test` in the chat prompts. The watcher uses this shell's `AGENT_MAIL_URL` and `HTTP_BEARER_TOKEN`.

For reuse across logins, optionally save the separate test credential with `[Environment]::SetEnvironmentVariable('AGENT_MAIL_TEST_TOKEN', $env:AGENT_MAIL_TEST_TOKEN, 'User')`. In a new test shell, assign `$env:HTTP_BEARER_TOKEN = $env:AGENT_MAIL_TEST_TOKEN` and set the loopback `AGENT_MAIL_URL` again. `podman stop agent-mail-test` stops the container. After a Windows reboot, start the Podman machine and run `podman start agent-mail-test` to reuse the original token and volume.

## Tests

Run `python3 -m unittest discover -s tests -v` to check preview formatting, concurrent reads, duplicate worker prevention, stop and resume, and loopback delivery. To exercise both shells, make Bash and PowerShell available on `PATH`, or set `PWSH` to the PowerShell executable.
