# session-share — Claude Code のセッションをデバイス・OS をまたいで続ける

[English](README.md) | 日本語

Windows / macOS / Linux、デュアルブートや複数の PC の間で、Claude Code の**セッション履歴と設定**を共有し、別のデバイスで `claude --resume` して続きから作業できるようにする Claude Code プラグインです。

## できること

- `/session-share:push` / `/session-share:pull` でセッションと設定を送受信
- 作業フォルダの場所が OS ごとに違っても再開できる (セッションの中のパスを自動で置き換え)
- 同じセッションを2台で進めてしまっても、どちらも消さずに別のセッションとして残す
- 作業フォルダのファイルが他のデバイスと一致しているかを確認 (`.env` や `node_modules/` などの環境固有ファイルと改行コードの差は無視)
- `/session-share:auto on` で、起動時に pull・終了時に push を自動化
- Claude Code が作業フォルダごとに書き溜める自動メモリ (`~/.claude/projects/<作業フォルダ>/memory/`) も共有
- 送る前に API キー・トークン・秘密鍵を検出し、`[REDACTED:種類]` に置き換える (手元は書き換えない)
- `/session-share:encrypt on` で、共有先に置くデータを暗号化できる (鍵は各デバイスにだけ置く。[共有先を暗号化する](#共有先を暗号化する))
- `/session-share:prune` で共有先から古いセッションを外し、git の履歴を作り直して容量を減らせる
- `/session-share:exclude` で作業フォルダ単位・セッション単位で同期から外せる。`/session-share-settings` の設定画面で、一覧からチェックを付け外しして切り替えられる
- プランモードのプランもセッションと一緒に共有。編集前のスナップショット (file-history) と MCP サーバの設定 (秘密の値は除く) も選んで共有できる
- 新しい版が出たら設定画面と入力欄の上の帯で知らせ、設定画面の「更新する」ボタンで更新できる ([プラグインを更新する](#プラグインを更新する))

作業フォルダのファイル自体は Git で共有する前提です。このプラグインが共有するのは Claude Code 側のデータだけです。

## 必要なもの

- Claude Code
- Python 3.8 以上 (標準ライブラリのみ使用。Windows は `py` でも可)
- git と、共有先にする **private** の git リポジトリ (GitHub、GitLab、自分でホストしている git サーバなど)。または OneDrive / Dropbox / Google Drive などの同期フォルダ
- Windows では Git for Windows (Git Bash)
- 共有先を暗号化する場合だけ: Python の cryptography ライブラリ (`/session-share:encrypt install` で入れられます)

## インストール

```
/plugin marketplace add Dpetg/claude-session-share
/plugin install session-share@claude-session-share
```

## 使い方

1. 各デバイスでプラグインを入れ、共有したい作業フォルダのディレクトリで `/session-share:setup` を実行する。
   - [GitHub CLI (gh)](https://cli.github.com/) にログイン済みなら、private リポジトリ `<you>/claude-sessions` を作り (2台目以降は既存のものを使い)、1台目なら送信、2台目以降なら取り込み、自動同期 (起動時 pull・終了時 push) のオンまでをまとめて行います。
   - クラウドドライブを使う場合は `/session-share:setup onedrive` (`dropbox` / `gdrive` / `icloud` / `box` も可)。そのデバイスの同期フォルダを探して、中の `claude-sessions` フォルダを共有先にします。見つからないときは `/session-share:setup "D:\OneDrive\claude-sessions"` のようにパスを直接渡します。
   - gh を使わずに git を使う場合は、空の **private** リポジトリの URL を渡します: `/session-share:setup https://github.com/<you>/claude-sessions`
2. ほかの作業フォルダは、そのディレクトリで一度 `/session-share:push` すれば、以後は自動で同期されます。
3. 取り込んだセッションは `claude --resume` (または `/resume`) から開く。Claude デスクトップアプリで続けるときは、設定画面の「取り込み」タブでセッションの横の「デスクトップアプリで開く」を押すか、`/session-share:open <ID>` を実行する ([デスクトップアプリで再開する](#デスクトップアプリで再開する))。

| コマンド | 内容 |
|---|---|
| `/session-share:setup [onedrive\|dropbox\|gdrive\|icloud\|box\|URL\|owner/repo\|フォルダ]` | 初期設定 (省略時は gh で private リポジトリを用意) |
| `/session-share:pull` | 他のデバイスのセッションと設定を取り込む |
| `/session-share:push` | このデバイスのセッションと設定を送る |
| `/session-share:list` | 共有されているセッションの一覧 |
| `/session-share:open [ID]` | 取り込んだセッションを Claude デスクトップアプリで開く (省略時はこの作業フォルダで最後に更新したセッション) |
| `/session-share:verify` | ファイルが最後に push したデバイスと一致しているか |
| `/session-share:items [add\|remove] <名前>` | 共有する設定項目の追加・削除 (例: `add rules`, `add mcp`, `add file-history`) |
| `/session-share:exclude [project\|session] [対象]` | 作業フォルダ・セッションを同期から外す (引数なしで一覧) |
| `/session-share:include project\|session [対象]` | 除外を取り消す |
| `/session-share-settings` | 設定画面を開く (共有する項目・作業フォルダ・セッションを一覧でオン・オフして保存) |
| `/session-share:choose [items\|projects\|sessions]` | 共有する項目・作業フォルダ・セッションを選択肢から選んで切り替える |
| `/session-share:auto [on\|off]` | 起動時 pull / 終了時 push の自動化 (デバイスごと) |
| `/session-share:secrets [mask\|warn\|block]` | セッションに含まれる秘密情報の扱い |
| `/session-share:slim [hooks\|images] [on\|off]` | 共有先のコピーからフックの出力・画像を削る |
| `/session-share:prune [--older-than 日数] [--squash]` | 共有先から古いセッションを外す / 履歴を作り直す |
| `/session-share:status` | 状態の確認 |
| `/session-share:update [--check]` | プラグインの新しい版を確かめて更新する (`--check` は確かめるだけ) |

### デスクトップアプリで再開する

取り込んだセッションは、Claude デスクトップアプリの Code タブでも続けられます。次のどれかで開きます。

- 設定画面 (`/session-share-settings`) の「取り込み」タブか「共有する作業フォルダ・セッション」タブで、このデバイスにあるセッションの横の「デスクトップアプリで開く」を押す。
- `/session-share:open <ID>` を実行する (ID は `/session-share:list` で確認、先頭の数文字でも可)。ターミナルの Claude Code からでも、デスクトップアプリからでも使えます。
- デスクトップアプリの入力欄で `/resume` と打ち、一覧から選ぶ (アプリの機能)。

前の 2 つは、Claude Code の公式のコマンド `claude --desktop --resume <ID>` をそのセッションの作業フォルダで実行します。開いたセッションはアプリの左の一覧に加わり、続きから再開できます。session-share はアプリのファイルを書き換えません。使うには、`claude` コマンド (Claude Code v2.1.285 以上) が入っていて、Claude のサブスクリプション (Pro / Max など) でサインインしている必要があります。ほかのターミナルやバックグラウンドで動いているセッションは開けません。うまく開けないときは、表示されるコマンドをターミナルで実行すると理由がわかります。

### プラグインを更新する

新しい版が出ると、入力欄の上の帯に「新しい版 vX.Y.Z があります」と出ます。帯のボタンで設定画面を開き、いちばん上の「更新する」を押すと更新し、続けて「今すぐ反映する」を押すと、開き直さずに新しい版に切り替わります (入力欄で `/reload-plugins` と打つのと同じで、デスクトップアプリでも使えます)。反映されないときはアプリを開き直してください。共有の設定やセッションはそのままです。

- 新しい版があるかは、Claude Code を開いたときと設定画面を開いたときに確かめます (12 時間に 1 回まで。「新しい版を確かめる」で今すぐ確かめ直せます)。読むのはマーケットプレイスの `plugin.json` だけです。オフラインで確かめられなくても、ほかの機能はそのまま使えます。
- 更新するのは、ボタンを押したとき (または `/session-share:update` を実行したとき) だけです。中では Claude Code の公式のコマンド `claude plugin marketplace update claude-session-share` と `claude plugin update session-share@claude-session-share` を実行します。
- `claude` コマンドは PATH から探し、無ければ今動いている Claude Code (デスクトップアプリに入っているものを含む) を使います。どちらも見つからないときは、設定画面に手で更新する手順を出します。ターミナル (Windows は PowerShell) で上の 2 行を実行し、`/reload-plugins` と打つか、アプリを開き直してください。`claude` コマンドは [Claude Code のセットアップ](https://code.claude.com/docs/en/setup) から入れられます。

## クラウドドライブを使う

OneDrive、Dropbox、Google ドライブ、iCloud Drive、Box の同期フォルダを共有先にできます。git や GitHub のアカウントは要りません。

- `/session-share:setup onedrive` のように種類を指定すると、そのデバイスの同期フォルダ (Windows の `%OneDrive%`、macOS の `~/Library/CloudStorage/...`、Google ドライブ パソコン版の `G:\マイドライブ` など) を探します。見つかったものは `drives` で確認できます。
- 書き込みは一時ファイル経由で行い、中身が変わらないファイルは書き直さないので、同期の途中のファイルを拾ったり、無駄なアップロードが起きたりしにくくしています。最後の行が欠けている (同期の途中の) セッションは、次の pull まで取り込みを待ちます。
- 2 台で同じセッションを同時に送って、クラウドドライブが競合コピー (`<ID> (1).jsonl`、`<ID>-DESKTOP-XXX.jsonl` など) を作った場合は、git の競合と同じく別のセッションとして取り込みます。
- git と違って履歴は残りません。共有先を GitHub から移すときは、`/session-share:setup onedrive` を実行すれば今の内容がそのまま移ります。

## 自分の git サーバを使う

`git` が接続できるリモートなら何でも使えます (Gitea、GitLab、SSH で入れるサーバ上の bare リポジトリ、NAS など)。

```
# サーバ側 (SSH で入れるサーバの場合)
git init --bare /srv/git/claude-sessions.git

# 各デバイスの Claude Code で
/session-share:setup me@myserver:/srv/git/claude-sessions.git
/session-share:setup ssh://git@git.example.com:2222/me/claude-sessions.git
/session-share:setup https://git.example.com/me/claude-sessions.git
```

- 初期設定の最初に接続を確かめ、失敗したら理由と確認点を表示して止まります。
- 専用の SSH 鍵や、自己署名証明書の HTTPS サーバ用の CA 証明書を使う場合は、スクリプトの `init` に `--ssh-key <秘密鍵>` / `--ca-cert <CA 証明書>` を付けます。設定はそのデバイスにだけ保存されます (`/session-share:setup` でその旨を伝えれば付けて実行します)。
- 別のサーバへ引っ越すときは、新しい URL でもう一度 setup します。新しいリポジトリが空なら全体をコピーし、他のデバイスも同じコマンドで切り替えて続きから使えます。
- 作業フォルダは git の `origin` URL で対応付けます。SSH と HTTPS の違いやポート番号は無視するので、`git@host:me/app.git` と `https://host/me/app` は同じ作業フォルダとして扱います。

## 共有されるもの・されないもの

| 共有する | 共有しない |
|---|---|
| セッション履歴 (`~/.claude/projects/` のうち、リンクした作業フォルダのもの) | 認証情報 (`.credentials.json`) |
| 作業フォルダごとの自動メモリ (`~/.claude/projects/<作業フォルダ>/memory/`) | |
| `settings.json`, `CLAUDE.md`, `keybindings.json` | `~/.claude.json` のアカウント情報など (MCP サーバ以外) |
| `agents/`, `commands/`, `skills/`, `output-styles/`, `hooks/` | `settings.local.json` |
| `rules/` など (`items add` で追加したもの) | シェルのスナップショットや一時ファイル |
| プランモードのプラン (`~/.claude/plans/`。共有しているセッションのものだけ) | `exclude` で除外した作業フォルダ・セッション |
| 編集前のスナップショット (`~/.claude/file-history/`。`items add file-history` で有効) | 秘密情報を含むスナップショット |
| MCP サーバの設定 (`~/.claude.json`。`items add mcp` で有効、秘密の値は除く) | MCP の環境変数・ヘッダの値 |

OS ごとに変えたい設定 (statusLine のコマンドなど) は、共有先リポジトリの `config/settings.windows.json` / `settings.mac.json` / `settings.linux.json` に書くと、その OS でだけ上書きされます。

## 同期から外す

- `/session-share:exclude project` で今の作業フォルダを、`/session-share:exclude session` で今のセッション (この作業フォルダで最後に更新したセッション) を同期から外します。別のセッションは `/session-share:exclude session <ID>` (ID は `/session-share:list` で確認、先頭の数文字でも可)。
- 除外は共有先に保存され、全デバイスに効きます。除外したものは共有先から削除しますが、各デバイスの手元のセッションやメモリはそのまま残ります。
- `/session-share:exclude` だけで一覧、`/session-share:include project` / `/session-share:include session <ID>` で同期に戻します。
- `/session-share-settings` を実行すると、Claude Code の中に設定画面が開きます (デスクトップアプリの Code タブ・ターミナル・VS Code)。「共有する項目」「共有する作業フォルダ・セッション」「取り込み」のタブで、それぞれをクリック (ターミナルでは Ctrl+X → Tab で画面に移り、Tab と Enter) してチェックを付け外しし、「保存」でまとめて反映します。作業フォルダは Claude Code で開いたフォルダ (Claude Code のプロジェクト) のことで、行の ▸ で開くと、その中のセッションが題名・最終更新・場所 (このデバイス / 共有先) と一緒に並びます。作業フォルダとセッションのどちらにもチェックを付けられ、開いた作業フォルダのセッションは題名で絞り込めます。
  - 「共有する作業フォルダ・セッション」タブ (2) には、このデバイスで Claude Code を使った作業フォルダが、まだ共有していないものも「共有していません」として並びます。選ぶまでは共有しません。作業フォルダにチェックを付けるとすべてのセッションを、セッションに個別にチェックを付けるとそのセッションだけを共有します (作業フォルダは `[-]`「選んだセッションだけ共有」になり、その後の新しいセッションはチェックを付けるまで共有しません)。新しく選んだものは「保存」を押した時にこのデバイスから送ります。作業フォルダの自動メモリとファイルの一覧は、選んだセッションと一緒に共有します。
  - 「共有する作業フォルダ・セッション」タブの「まとめ方」で「セクションごと」を選ぶと、Claude デスクトップアプリの左の一覧のセクションごとにセッションが並びます。セクションにチェックを付けると、その中のセッションをすべて共有します。セクションの中身はアプリで変えてください (session-share はアプリのファイルを読むだけで書き換えません)。アプリが公開していない保存のしかたを読んでいるので、アプリの更新で読めなくなった場合は「作業フォルダごと」で選んでください。
  - 「取り込み」タブ (3) にも、共有先にある作業フォルダが同じ折り畳み表示で並びます。開くと、各デバイスでの場所とセッションが出ます。共有したデバイスでデスクトップアプリのセクションに入っていたセッションには、そのセクションの名前も出ます (push のたびに、デバイスごとに共有先の `projects/<キー>/sections/<デバイス>.json` に書きます)。このデバイスに取り込むセッションを選べます。取り込み済みのセッションは pull のたびに更新し、まだ取り込んでいないセッションはチェックを付けたもの (または作業フォルダにチェックを付けて「新しいセッションもすべて取り込む」にしたとき) だけを取り込みます。このデバイスにまだ無い作業フォルダは、取り込み先のフォルダを決めて取り込みます。ほかのデバイスと同じ名前のフォルダでなくても構いません。候補は、共有したデバイスと同じ「ホームからの位置」で、無ければ作ります (作業フォルダのファイル自体は git で取ってきてください)。v0.10.0 より前にリンクした作業フォルダや、フォルダを開いて自動でリンクした作業フォルダは、これまでどおりすべてのセッションを取り込みます。
  - 保存している間は、進行中のインジケーターを出します。
  - コマンドを打たなくても開けます。入力欄の上の帯に、今のセッションを共有しているか (`● このセッションは共有済み` 共有先にある / `● このセッションは共有予定` 次の push で送る / `○ このセッションは共有なし`) と「共有の設定を開く」ボタンを出します (ターミナルでは Ctrl+X → Tab のあと Enter)。デスクトップアプリでは、セッションの上で右クリックして「session-share の設定を開く」を選んでも開けます。帯は `[-]` で畳めます。デスクトップアプリの左側のセッション一覧には印を付けられません (mods が描けるのは Claude Code の画面の中だけで、左側の一覧はアプリ自体が描いているため)。この画面は Claude Code の mods の仕組みで動くので、Claude Code 2.1.287 以上 (デスクトップアプリは Code タブの `/status` で 2.1.286 以上) が必要です。
- `/session-share:choose` を実行すると、Claude Code の中に選択肢が出ます。「共有する項目」「作業フォルダ」「セッション」を選び、続けて「mcp を共有する」「同期しない: <セッションの題名>」のような操作を複数選ぶと、まとめて反映します。セッションは新しい順に題名・最終更新・場所 (このデバイス / 共有先) 付きで並び、見つからなければ題名の一部を入力して探せます。コマンドやセッション ID を覚える必要はありません。

## プラン・スナップショット・MCP 設定

- **プラン** (既定オン): プランモードで作ったプラン (`~/.claude/plans/<名前>.md`、設定 `plansDirectory` があればそこ) を、それを使ったセッションと一緒に送ります。除外したセッションのプランは送りません。
- **スナップショット** (`/session-share:items add file-history`): Claude が編集する前のファイルの控え (`~/.claude/file-history/<セッションID>/`) も送り、別のデバイスで再開したセッションでもチェックポイント (`/rewind`) でファイルを戻せるようにします。秘密情報を含むスナップショットは、伏せ字にすると戻したときにファイルが壊れるので送りません。
- **MCP サーバ** (`/session-share:items add mcp`): `~/.claude.json` にある全作業フォルダ共通 (user スコープ) と、作業フォルダごと (local スコープ) の MCP サーバを共有します。チームで使う `.mcp.json` (project スコープ) はリポジトリで共有されるので対象外です。
  - `env` と `headers` の値、名前が秘密らしい項目 (token, secret, password, api_key など) は `[REDACTED:名前]` にして送ります。`${API_KEY}` のような環境変数の参照はそのまま送ります。
  - 取り込むとき、伏せた値は手元の同じサーバの値を使います。手元に無ければそのサーバは追加せず、どの値が要るかを表示します。`claude mcp add` で値を入れて追加すれば、以後はそのまま同期されます。各デバイスで環境変数に入れて `${VAR}` で参照するのがおすすめです。
  - サーバごとに同期します。片方で削除したサーバはもう片方からも消え、両方で変えたサーバは手元を残します。`~/.claude.json` を書き換える前に `~/.ccshare/backup-claude-json/` に控えを取ります。反映は Claude Code の次回起動からです。

## 秘密情報

送る前に、セッション・メモリ・`settings.json` から API キー (Anthropic、OpenAI、Google、AWS、Stripe)、GitHub / GitLab / Slack のトークン、JWT、秘密鍵、`password=` のような代入を検出します。

- `mask` (既定): 共有先に送る版だけ `[REDACTED:種類]` に置き換えます。手元のファイルは書き換えず、`settings.json` の伏せ字が本物の値を持つデバイスの設定を上書きすることもありません。
- `warn`: そのまま送り、見つかったものを報告します。
- `block`: 秘密情報を含むセッションは送りません。

設定は共有先に保存され、全デバイスに効きます。パターンによる検出なので、すべてを見つけられるわけではありません。

> **注意**: セッション履歴にはコードや秘密情報が含まれることがあります。共有先は必ず private にしてください。

## 共有先を暗号化する

`/session-share:encrypt on` (または設定画面の「暗号化」タブ) で、共有先 (GitHub のリポジトリやクラウドドライブ) に置くデータを暗号化できます。共有先には暗号文だけが置かれ、リポジトリやドライブを見られても中身は読めません。

- **暗号**: AES-256-GCM。Python の [cryptography](https://cryptography.io/) ライブラリを使います (暗号の処理は自作していません)。無ければ `/session-share:encrypt install` か設定画面のボタンで、pip で `~/.ccshare/pylib` に入れます (Windows の `py -3`、macOS、Linux 共通。システムの Python には手を付けません)。中身は圧縮してから暗号化します。
- **鍵**: 32 バイトの乱数で、`ccsk1-` で始まる文字列として各デバイスの `~/.ccshare/encryption-key.txt` にだけ保存します (macOS / Linux では本人だけが読める権限)。**共有先には置きません。** 共有先には鍵の指紋 (鍵から作った 16 文字。鍵は割り出せません) だけを置き、違う鍵を入れたデバイスに気付けるようにしています。
- **鍵をなくすと、共有先のデータはだれにも (あなたにも) 読めなくなります。** 鍵を表示して、パスワード管理アプリなどに控えてください。各デバイスの手元のセッションは残るので、新しい鍵で暗号化し直せば共有は続けられます。

| 暗号化するもの | 暗号化しないもの |
|---|---|
| セッションの本文と題名、サブエージェントの記録 | 暗号化していること、鍵の指紋、履歴の世代 (`ccshare.json`) |
| 作業フォルダのキー (リポジトリの URL)、各デバイスでのパス、デバイス名、セクション名 | ファイルの数とおおよその大きさ |
| メモリ、プラン、スナップショット、MCP の設定 | 更新した日時 (git のコミット日時、ドライブの更新日時) |
| 共有する設定 (`config/`)、共有の設定 (除外・選択・秘密情報の扱い) | git のコミットの作者 (各デバイスの git の設定。コミットの文面はデバイス名を含まない `ccshare: sync` にします) |
| ファイルの名前と構成 (共有先では `encrypted/ab/<HMAC>.bin` という名前になる) | |

**2台目以降のデバイス**: プラグインを v0.17.0 以降に更新し、暗号化をオンにしたデバイスで鍵を表示 (設定画面の「暗号化」→「鍵を表示」) して、もう一方のデバイスの設定画面の「暗号化」に入れます。ターミナルなら、ご自身で `encrypt key` を実行して表示し、相手のデバイスで `encrypt import` を実行して貼り付けます (入力は表示されません)。鍵の文字列は Claude とのチャットやメールに貼らないでください (会話の履歴に残ります)。鍵の文字列はセッションに含まれていても秘密情報として伏せ字にします。

**履歴に残る平文**: 暗号化する前に送ったデータは、git の過去の履歴にそのまま残ります。`/session-share:encrypt on --squash` (設定画面の「暗号化する前の履歴を消す」) で、履歴を今の暗号文だけの 1 コミットに作り直して強制 push します。**元に戻せない操作**で、ほかのデバイスは次の同期で自動的に合わせます。GitHub などでは参照されなくなったコミットがしばらくサーバに残ることがあるので、完全に消すにはリポジトリを作り直してください。クラウドドライブでは、ドライブのごみ箱や版の履歴に暗号化前のファイルが残ることがあります。

**混在しても壊れないように**:
- 暗号化した共有先には、`config` と `projects` という名前のただのファイルを置きます。v0.16.0 以前の session-share は、そこにフォルダを作れずに止まるので、平文を書き込むことはありません (エラーになります。そのデバイスのプラグインを更新してください)。
- 暗号化を使わない場合は、これまでと何も変わりません。
- 鍵のないデバイスは、共有先から取り込むことも送ることもせず、鍵を取り込むよう案内します。
- 暗号文は git では混ぜられないので、2台が同時に送ってぶつかったときは、ccshare が復号して混ぜます。混ぜられないときは相手の版を共有先に残し、手元の版は次の pull で別のセッション (メモリなどは `.from-other-device.`) として取り込むので、どちらも消えません。クラウドドライブの競合コピーも同じく別のセッションとして取り込みます。同期の途中で欠けた暗号文は、次の同期まで待ちます。
- `/session-share:encrypt off` で平文に戻せます (ほかのデバイスも次の同期から平文で送ります)。

**容量**: 暗号文は git の差分圧縮が効かないので、暗号化している間は大きなセッションを 4MB ごとに分けて置き、変わった部分だけを送り直します。それでも push のたびに変わった部分がそのまま履歴に増えるので、ときどき `/session-share:prune --squash` で履歴をまとめてください。

## 共有先の容量を抑える

push のたびに、変わったセッションの最新版がコミットされるので、共有先は少しずつ大きくなります。

- 共有先に送るコピーでは、フックが標準出力に返した内容を 500 文字に切り詰めます (`/session-share:slim hooks off` で無効)。ツールの入力をそのまま返すフックがあると、これだけでセッションの半分近くを占めることがあります。手元のセッションは書き換えません。
- `/session-share:slim images on` で、セッションに貼った画像も「画像を省略」に置き換えて送ります。再開したセッションでは Claude がその画像を見られなくなります。
- `/session-share:prune --older-than 90` で、90 日以上触っていないセッションを共有先から外します。各デバイスの手元には残り、そのセッションを続けると再び共有されます。
- 40MB を超えるセッションは、共有先では行単位で `<ID>.jsonl.001`, `.002` ... に分けて置きます (GitHub は 100MB を超えるファイルを受け付けないため)。取り込むときは 1 つのセッションに戻します。
- `/session-share:prune --squash` で、共有先の git の履歴を1つのコミットにまとめて容量を減らします (強制 push)。他のデバイスは次の同期で自動的に合わせます。ブランチ保護で強制 push が禁止されていると失敗します。
- 使用量は `/session-share:status` で確認できます。

## 仕組み

Claude Code はセッションを `~/.claude/projects/<作業ディレクトリのパスを変換した名前>/<セッションID>.jsonl` に保存し、`--resume` は今のディレクトリに対応するフォルダからセッションを探します。そのため、パスの違う別のデバイスに単純にコピーしてもセッションは見つかりません。

session-share は、送るときにセッションの中の絶対パス (作業フォルダのルートとホーム) を `{{CCSHARE_PROJECT}}` / `{{CCSHARE_HOME}}` に置き換え、受け取るときにそのデバイスのパスに戻して正しいフォルダに置きます。作業フォルダはデバイス間で git の `origin` URL によって対応付けます (リモートが無い場合は `link --key` で名前を付ける)。

同期の状態はセッションごとに「最後に同期した版」のハッシュで管理します。片方だけが進んでいれば上書きし、両方で進んでいれば相手側の版を別 ID のセッションとして取り込みます。

## テスト

```
python3 tests/test_paths.py   # Windows / macOS / Linux のパス変換
bash tests/e2e.sh             # 2台のデバイスを模した push / pull / 競合 / 自動同期
bash tests/self_hosted.sh     # 自己署名証明書の HTTPS git サーバと、共有先の引っ越し
bash tests/features.sh        # 秘密情報の伏せ字、メモリの共有、prune と squash
bash tests/folder.sh          # クラウドドライブ (同期フォルダ) の共有・競合コピー・引っ越し
bash tests/setup.sh           # 引数なしの setup (gh でリポジトリを用意)
bash tests/large.sh           # 大きなセッションの分割と、push を拒否されたときの立ち直り
bash tests/linked.sh          # 同期の除外、プラン・スナップショット・MCP 設定の共有
bash tests/choose.sh          # 設定画面と選択式の切り替えが使う一覧 (choices) と反映 (apply)
bash tests/update.sh          # プラグインの新しい版の確認と更新 (claude plugin update)
bash tests/encrypt.sh          # 共有先の暗号化・鍵の受け渡し・同時の更新・古い版との混在 (要 pip install cryptography)
(cd plugins/session-share && claude plugin test)   # 設定画面 (mods) の操作と保存
```

## ライセンス

MIT
