---
description: exclude で同期から外したプロジェクトや会話を、同期に戻す
argument-hint: "project [パス|キー] | session <会話ID>"
allowed-tools: Bash(bash:*)
disable-model-invocation: true
---
!`bash "${CLAUDE_PLUGIN_ROOT}/scripts/run.sh" include $ARGUMENTS 2>&1 || true`

結果をユーザーの言語で伝える。戻したものは次の `/session-share:push` (自動同期なら次の終了時) で共有先に送られる。
