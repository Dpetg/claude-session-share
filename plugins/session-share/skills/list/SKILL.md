---
description: 共有されているセッションの一覧 (この作業フォルダ)
argument-hint: "[--all] [--limit N]"
allowed-tools: Bash(bash:*)
disable-model-invocation: true
---
!`bash "${CLAUDE_PLUGIN_ROOT}/scripts/run.sh" list $ARGUMENTS 2>&1 || true`

上の一覧をそのまま表で見せ、再開するには `claude --resume <ID>` をこの作業フォルダのディレクトリで実行するか、Claude デスクトップアプリで開くなら `/session-share:open <ID>` を使うと伝える。手元にまだ無いセッションは先に `/session-share:pull` が必要。
