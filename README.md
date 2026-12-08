# Agent Mail Notifier

作業中の Codex、Claude Code、OpenCode に、Agent Mail の送信者と一行の概要を届けます。たとえば `[Agent Mail #42] SnowyOak → 接続試験が完了しました。ログを確認してください。` と表示します。新着がない間はチャットもモデルも呼び出しません。

| クライアント | 新着の届け方 | 監視の確認 |
| --- | --- | --- |
| Codex | 作業中は `turn/steer` で実行中のターンにまとめて渡し、アイドル時は `turn/start`。承認・入力待ちは保留し、配信直前に既読を再確認 | `status --client codex` |
| Claude Code | プラグインの常駐モニターが新着のときだけ標準出力に書き込む。セッションを通して動き、定期再アームの投稿は発生しない | `status --client claude`。モニタープロセスは `/tasks` にも表示 |
| OpenCode 2 | `session.synthetic` でチャットに送信者・概要を表示。`delivery: steer` を使い、待機中のセッションも起こす | `status --client opencode` |

動作対象は Agent Mail Rust の `fetch_inbox_events`、`fetch_inbox(mark_read=false)` とメッセージリソースを提供するサーバー。開発時に確認した CLI は Codex 0.174.0、Claude Code 2.1.334、OpenCode 2.1.4 です。[Agent Mail Rust](https://github.com/Dicklesworthstone/mcp_agent_mail_rust) · [Codex App Server](https://developers.openai.com/codex/app-server) · [Claude Code のプラグインモニター](https://code.claude.com/docs/en/plugins/components#monitors) · [OpenCode の Session API](https://opencode.ai/docs/build/api/#session)

## 初回の準備

Python 3.9 以降が必要です。Codex で使う Python には `websockets` 14.2 以降も必要です。仮想環境を使う場合は、クライアントとそのツールシェルを同じ環境から起動してください。Claude Code のプラグインは `python`、OpenCode は `opencode`（Windows は `opencode.exe`）を `PATH` から起動します。

リポジトリのルートで次を実行すると、Codex と OpenCode の両方がユーザースキルを見つけられます。Bash はリンクを作成し、PowerShell の例はディレクトリをコピーします。コピーした場合は更新時にもコピーしてください。別の受信ユーザーにはそのユーザーで実行します。[Codex スキル](https://developers.openai.com/codex/skills) · [OpenCode スキル](https://opencode.ai/docs/skills)

**Bash**

```bash
python3 -m pip install 'websockets>=14.2,<17'  # Codex 用。導入済みなら不要
mkdir -p "$HOME/.agents/skills"
ln -s "$PWD/skills/agent-mail-notifier" "$HOME/.agents/skills/"
export AGENT_MAIL_URL='http://192.168.1.5:8765/mcp/'
```

**PowerShell**

```powershell
py -3 -m pip install 'websockets>=14.2,<17'  # Codex 用
$skills = Join-Path $HOME '.agents/skills'
New-Item -ItemType Directory -Force $skills | Out-Null
Copy-Item ./skills/agent-mail-notifier $skills -Recurse -Force
$env:AGENT_MAIL_URL = 'http://192.168.1.5:8765/mcp/'
```

どちらも `HTTP_BEARER_TOKEN` は設定済みのプロセス環境から読みます。MCP のクライアント設定にだけ登録した値は、別プロセスの監視スクリプトには引き継がれません。Windows のユーザー環境に登録済みなら、起動元で `$env:HTTP_BEARER_TOKEN = [Environment]::GetEnvironmentVariable('HTTP_BEARER_TOKEN', 'User')` とすると、そのシェルから起動するアプリに渡せます。

Linux で既存の Quadlet 用ファイルを使う場合は、起動元で `export AGENT_MAIL_TOKEN_FILE=/home/FanLabAdmin/.config/containers/systemd/agent-mail.env` と指定できます。実行ユーザーにそのファイルの読み取り権限があれば、監視プロセスは `HTTP_BEARER_TOKEN` が環境にないときだけ、ファイル内の同名の値を読みます。

**Claude Code** はリポジトリをプラグインとして読み込みます。Bash、PowerShell ともに、リポジトリのルートで `claude --plugin-dir .` を実行します。他の作業ディレクトリからは `.` をこのリポジトリの絶対パスに置き換えてください。通常の対話モードでワークスペースを信頼するとモニターが待機し、チャットから `start` を実行するとそのセッションの受信箱に接続します。

**Codex** は既定で Linux/macOS のローカル app-server 制御ソケットを使います。Windows ネイティブ、または独立した app-server を使う場合は、同じマシンの端末を二つ使います。ツールシェルは端末 A の app-server が起動するので、Agent Mail の URL と認証情報も端末 A に設定してください。既に接続済みの WebSocket サーバーがあればその URL を使えます。認証付きの app-server は `AGENT_MAIL_CODEX_WS_TOKEN` にその認証トークンを渡し、TUI にも `--remote-auth-token-env AGENT_MAIL_CODEX_WS_TOKEN` を指定します。

```powershell
# 端末 A
$env:AGENT_MAIL_CODEX_WS = 'ws://127.0.0.1:47123'
codex app-server --listen $env:AGENT_MAIL_CODEX_WS
# 端末 B
codex --remote ws://127.0.0.1:47123
```

```bash
# 端末 A
export AGENT_MAIL_CODEX_WS='ws://127.0.0.1:47123'
codex app-server --listen "$AGENT_MAIL_CODEX_WS"
# 端末 B
codex --remote ws://127.0.0.1:47123
```

**OpenCode** は標準のローカルサービスを使います。特定のサーバーに接続した TUI では、その URL を `AGENT_MAIL_OPENCODE_SERVER` または `start --opencode-server URL` で合わせます。パスワード付きサーバーには、OpenCode CLI が読む `OPENCODE_PASSWORD` も監視プロセスに引き継ぎます。

## チャットから使う

準備後、対象クライアントのチャットで次のように依頼できます。受信名はセッションごとに一つ、プロジェクトキーは通信する相手と同じ値を使います。

> agent-mail-notifier を使って、`/tmp/agent-mail-kshu-connection-test` の `AmberRiver` として監視を開始して。新着は送信者と概要を表示して。

`/tmp/agent-mail-kshu-connection-test` はこの例で全員が共有する **Agent Mail 上のプロジェクトキー**です。Windows に同名のディレクトリを作る必要はありません。`AmberRiver` は例の受信名です。別のセッションではそのセッションに登録した名前を指定します。「待受状態を確認して」「待受を停止して」でも操作できます。送信側の例と既読・受領確認の手順は [スキル](skills/agent-mail-notifier/SKILL.md) にあります。

## シェルから操作する

リポジトリのルートでの例です。`codex` を `claude` または `opencode` に替えると、どちらのシェルからも同じ操作を実行できます。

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

ツールシェル内では `CODEX_THREAD_ID`、`CLAUDE_CODE_SESSION_ID`、`OPENCODE_SESSION_ID` から対象を決めます。別端末で実行するときは各コマンドに `--session ID` を追加します。`--url URL` は `AGENT_MAIL_URL` より優先します。両方省略したときの接続先は `http://127.0.0.1:8765/mcp/` です。標準の監視間隔は5秒で、`start --interval 2` のように変更できます。`watching` は監視中、`waiting` はクライアントや未読照会待ち、`reconnecting` は通信の再試行中です。`last_poll` はサーバーへの最終成功時刻（UTC）です。

初回開始はサーバーの現在位置から、同じセッション・受信名の再開は保存済みカーソルから読みます。イベントと処理位置を同じ SQLite トランザクションに保存します。状態の保存先は Linux/macOS が `${XDG_STATE_HOME:-$HOME/.local/state}/agent-mail-notifier`、Windows が `%LOCALAPPDATA%\AgentMailNotifier` です。`AGENT_MAIL_NOTIFIER_STATE` でも指定できます。トークンと本文は保存しません。

Codex と OpenCode のワーカーは端末から独立して動くため、受信を終えるときは `stop` を実行してください。Claude のモニターはセッション終了に伴って終了します。停止中の未配信分は次の開始時に再確認します。セッションが本文を読んだときに `mark_message_read` を実行すると、その ID は未送信の通知から外れます。サーバー照会の直後に別のプロセスが同じメールを読む場合には、通知と既読がほぼ同時になることがあります。

### 途中で止まったとき

- `waiting-for-Claude-plugin` はそのセッションに常駐モニターがいない状態です。`claude --plugin-dir <リポジトリ>` で開始した対話セッションで `/tasks` を確認します。
- `worker-offline` はワーカーが停止した状態です。同じ引数で `start` すると保存位置から再開します。`reconnecting` の `MCP HTTP 401` は、そのプロセスが使うトークンを確認してください。
- 配信要求を出した後、応答を受け取る前に通信やプロセスが切れると、`status` に `delivery unconfirmed` と ID が出ます。この場合の自動再送は保留します。チャットに表示済みなら `resolve --client codex --id 42 --outcome displayed`、届いていなければ `--outcome retry` を実行します。
- サーバーが保持期間切れの `CURSOR_EXPIRED` や復元後の `CURSOR_AHEAD` を返した場合は、Agent Mail の受信箱を確認してから明示的に `start ... --from-now` で現在位置に合わせます。未読が1000件以上あると古い ID の既読判定は保留になります。該当する受信箱を読んで件数が減ると処理を続けます。

## テスト

`python3 -m unittest discover -s tests -v` で、送信者・概要の整形、既読の競合、二重起動、停止・再開、ループバックでの配信を検証できます。両方のシェルをテストするには Bash と PowerShell を PATH に置くか、PowerShell の実行パスを `PWSH` に指定します。
