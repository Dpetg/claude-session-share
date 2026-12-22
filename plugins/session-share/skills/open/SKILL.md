---
description: 取り込んだセッションを Claude デスクトップアプリで開いて再開する
argument-hint: "[セッションID]"
allowed-tools: Bash(bash:*)
disable-model-invocation: true
---
!`bash "${CLAUDE_PLUGIN_ROOT}/scripts/run.sh" open $ARGUMENTS 2>&1 || true`

上の結果をユーザーの言語で短く伝える。
- 開けた場合は、デスクトップアプリに切り替えると、そのセッションが続きから開いていて、左の一覧にも残ると伝える。
- セッション ID は先頭の数文字でもよい (`/session-share:list` で確認できる)。省略すると、この作業フォルダで最後に更新したセッションを開く。
- 開けなかった場合は、表示された理由と、手で実行するコマンド、またはデスクトップアプリの入力欄で `/resume` と打って一覧から選ぶ方法を伝える。
- まだ取り込んでいないセッションは、先に `/session-share:pull` か設定画面の「取り込み」で取り込む必要がある。
