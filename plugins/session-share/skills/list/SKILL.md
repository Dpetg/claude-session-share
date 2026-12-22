---
description: 共有されているセッションの一覧 (このセクション)
argument-hint: "[--all] [--limit N]"
allowed-tools: Bash(bash:*)
disable-model-invocation: true
---
!`bash "${CLAUDE_PLUGIN_ROOT}/scripts/run.sh" list $ARGUMENTS 2>&1 || true`

上の一覧をそのまま表で見せ、再開するには `claude --resume <ID>` をこのセクションのディレクトリで実行すると伝える。手元にまだ無いセッションは先に `/session-share:pull` が必要。
