---
description: 他のデバイスのセッション履歴と設定を取り込む (作業の始めに)
argument-hint: "[--all] [--no-settings]"
allowed-tools: Bash(bash:*)
disable-model-invocation: true
---
## 実行結果

!`bash "${CLAUDE_PLUGIN_ROOT}/scripts/run.sh" pull $ARGUMENTS 2>&1 || true`

上の結果をユーザーの言語で短く伝える。
- 取り込んだセッションは、ターミナルでは `claude --resume` (または `/resume`) から、Claude デスクトップアプリでは `/session-share:open <ID>` か設定画面の「取り込み」の「デスクトップアプリで開く」から続けられると伝える。一覧は `/session-share:list`。
- ファイル確認で差がある場合は、どのファイルが違うかと、git の pull/commit が済んでいるかの確認を促す。
- 「競合」で別 ID として取り込んだセッションがあれば、その ID を伝える。
- 設定を反映した場合は、新しい設定は次に起動したセッションから効くと伝える。
