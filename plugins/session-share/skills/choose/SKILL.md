---
description: 共有する項目・プロジェクト・会話を、選択肢から選んで切り替える (コマンドや ID を覚えなくてよい)
argument-hint: "[items|projects|sessions]"
allowed-tools: Bash(bash:*), AskUserQuestion
disable-model-invocation: true
---
今の共有の状態 (JSON):

!`bash "${CLAUDE_PLUGIN_ROOT}/scripts/run.sh" choices 2>&1 || true`

上が JSON でなくエラーなら、その内容をユーザーの言語で伝えて終える (未設定なら `/session-share:setup` を案内する)。

AskUserQuestion ツールで選んでもらい、最後に 1 回だけまとめて反映する。会話はユーザーの言語で行う。選択肢は「選ぶとその操作をする」形にする (今の状態を書き換える操作だけを並べ、今と同じ状態にする選択肢は出さない)。1 回の AskUserQuestion には質問を 4 つまで、1 つの質問には選択肢を 4 つまで入れられる。

1. 何を切り替えるか: 引数 `$ARGUMENTS` が items / projects / sessions ならそれ。空なら AskUserQuestion (単一選択) で「共有する項目」「プロジェクト」「会話」から選んでもらう。
2. **共有する項目** (`items`): 複数選択の質問にする。各項目を、今オンなら「<名前> を共有しない」、オフなら「<名前> を共有する」というラベルにし、説明に `desc` と今の状態を書く。4 つを超えたら質問を分ける。`always_shared` は常に共有されるので選択肢にしない (聞かれたら説明する)。
3. **プロジェクト** (`projects`): 複数選択の質問にする。`excluded` が false なら「<キーの最後の部分> を同期しない」、true なら「… を同期に戻す」。説明にキー全体、このデバイスの場所 (`root`。null ならこのデバイスではリンクしていない)、共有先の会話の件数と容量を書く。4 件ずつ質問を分け、最大 16 件。それより多ければ、このデバイスでリンクしているものを優先し、残りは「その他」に名前を入力してもらう。
4. **会話** (`sessions`): まずプロジェクトを単一選択で選んでもらう (このデバイスでリンクしているものを先に。`excluded` が true のプロジェクトは、会話も同期しないので外す)。次に `bash "${CLAUDE_PLUGIN_ROOT}/scripts/run.sh" choices --project "<キー>"` を実行して会話の一覧を得る (新しい順)。複数選択の質問で、`excluded` が false の会話は「同期しない: <題名>」、true は「同期に戻す: <題名>」とする。ラベルの題名は 20 文字程度に縮め、説明に最終更新 (`last`)・ID の先頭 8 文字・場所 (`local` = このデバイス, `shared` = 共有先)・容量を書く。新しい 16 件まで並べる。探している会話が無ければ「その他」に題名の一部を入力してもらい、一覧 (`--limit 500`) から探して、もう一度選んでもらう。
5. 何も選ばれなければ「変更はありません」と伝えて終える。選ばれたら、まとめて反映する:

   ```
   bash "${CLAUDE_PLUGIN_ROOT}/scripts/run.sh" apply - <<'JSON'
   {"items": {"<名前>": true|false}, "projects": {"<キー>": 除外するなら true}, "sessions": [{"key": "<キー>", "id": "<会話ID>", "excluded": true|false}]}
   JSON
   ```

   items の値は「共有するか」、projects と sessions の値は「同期から除外するか」。使わない部分は省く。
6. 出力をユーザーの言語で短く伝える。設定は全デバイスに効くこと、同期しないものは共有先から削除するが各デバイスの手元の会話やファイルは残ることを添える。
