---
description: 作業フォルダやセッションを同期から外す (共有先からも消す)。引数なしで一覧
argument-hint: "[project [パス|キー] | session [セッションID]]"
allowed-tools: Bash(bash:*)
disable-model-invocation: true
---
!`bash "${CLAUDE_PLUGIN_ROOT}/scripts/run.sh" exclude $ARGUMENTS 2>&1 || true`

結果をユーザーの言語で伝える。
- `project` だけなら今の作業フォルダ、`session` だけなら今の作業フォルダで最後に更新したセッション (つまりこのセッション) が対象。セッション ID は先頭の数文字でもよい (`/session-share:list` で確認できる)。
- 除外は共有先に保存され、全デバイスに効く。除外したものは共有先から削除されるが、各デバイスの手元のセッションやメモリは消えない。
- 戻すときは `/session-share:include project` / `/session-share:include session <ID>`。戻したものは次の push で送られる。
