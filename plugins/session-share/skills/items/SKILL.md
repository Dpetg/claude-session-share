---
description: 共有する設定項目の確認・追加・削除 (例: rules、MCP 設定、file-history、plans)
argument-hint: "[add|remove] [名前]"
allowed-tools: Bash(bash:*)
disable-model-invocation: true
---
!`bash "${CLAUDE_PLUGIN_ROOT}/scripts/run.sh" items $ARGUMENTS 2>&1 || true`

結果をユーザーの言語で伝える。追加・削除は共有先に保存され、全デバイスに効く。追加した項目を実際に送るには `/session-share:push` を実行する。
特別な項目:
- `plans` (既定オン): プランモードで作ったプラン。セッションと一緒に送るので、除外したセッションのプランは送らない。
- `file-history` (既定オフ): 編集前のスナップショット。別のデバイスでもチェックポイントを戻せる。秘密情報を含むスナップショットは送らない。
- `mcp` (既定オフ): `~/.claude.json` の MCP サーバ (user スコープと、作業フォルダごとの local スコープ)。環境変数・ヘッダの値と、名前が秘密らしい項目は送らない。秘密の値が手元に無いサーバは追加せず、どの値が要るかを知らせる。反映は Claude Code の次回起動から。
`remove` すると共有先からも消える (各デバイスの手元は消えない)。
