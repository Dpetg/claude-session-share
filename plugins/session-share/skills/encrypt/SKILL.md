---
description: 共有先 (GitHub のリポジトリやクラウドドライブ) に置くデータの暗号化を確認・オン・オフし、鍵をほかのデバイスに渡す
argument-hint: "[status|on|off|key|import|install] [--squash]"
allowed-tools: Bash(bash:*)
disable-model-invocation: true
---
!`bash "${CLAUDE_PLUGIN_ROOT}/scripts/run.sh" encrypt $ARGUMENTS 2>&1 || true`

上の結果をユーザーの言語で短く伝える。
- 暗号化すると、共有先には暗号文 (AES-256-GCM) だけを置く。鍵は各デバイスの `~/.ccshare/encryption-key.txt` にだけ置き、共有先には置かない。**鍵をなくすと共有先のデータはだれにも読めなくなる**ので、パスワード管理アプリなどに控えるよう必ず添える。
- 鍵の文字列 (`ccsk1-` で始まる) をこのチャットに表示させたり、貼ってもらったりしない。会話の履歴に残るため。鍵の表示と取り込みは、設定画面 (`/session-share-settings`) の「暗号化」タブか、ユーザー自身のターミナルでの `encrypt key` / `encrypt import` を案内する。
- `on` の後: ほかのデバイスはプラグインを v0.17.0 以降に更新し、鍵を取り込むまで同期できない (古い版は共有先に書き込めないようにしてある) と伝える。git の共有先なら、過去の履歴に暗号化する前の平文が残っていることと、`/session-share:encrypt on --squash` で履歴を作り直せることを伝える。
- `--squash` は git の履歴を作り直して強制 push する、元に戻せない操作。ユーザーがこのコマンドを `--squash` 付きで実行したときだけ行われる。こちらから勧めるときは、元に戻せないことを伝えて確認を取ってから案内する。
- ライブラリ (cryptography) が無いと出た場合は `/session-share:encrypt install` で入れられる (pip で `~/.ccshare/pylib` に入れる)。
- 暗号化しないもの: 暗号化していることと鍵の指紋、ファイルの数とおおよその大きさ、更新日時、git のコミットの作者。
