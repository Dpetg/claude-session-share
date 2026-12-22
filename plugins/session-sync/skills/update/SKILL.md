---
description: session-sync プラグインの新しい版を確かめて更新する
argument-hint: "[--check]"
allowed-tools: Bash(bash:*)
disable-model-invocation: true
---
!`bash "${CLAUDE_PLUGIN_ROOT}/scripts/run.sh" update $ARGUMENTS 2>&1 || true`

上の結果をユーザーの言語で短く伝える。
- 更新した場合は、`/reload-plugins` と打つと (デスクトップアプリの入力欄でも) 開き直さずに新しい版が使われ、反映されないときはアプリを開き直すと伝える。共有の設定やセッションはそのままである。
- `--check` のときは確かめるだけで、更新はしない。
- 失敗した場合は、表示された理由と、ターミナル (Windows は PowerShell) で実行する 2 行のコマンドを伝える。`claude` コマンドが無い場合は https://code.claude.com/docs/en/setup から入れられると伝える。
- 設定画面 (`/session-sync-settings`) のいちばん上でも、新しい版のお知らせと「更新する」ボタンが使える。
- 結果に「旧名の session-share」が残っていると出た場合 (自動同期が二重に動く)、`bash "${CLAUDE_PLUGIN_ROOT}/scripts/run.sh" migrate` を実行して外し、`/reload-plugins` を案内する。共有の設定・鍵・セッションはそのまま使われる。
