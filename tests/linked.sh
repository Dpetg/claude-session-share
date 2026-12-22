#!/usr/bin/env bash
# 同期の除外 (プロジェクト・会話)、プラン・スナップショット (file-history)・MCP 設定の共有の通しテスト
set -euo pipefail
S="$(cd "$(dirname "$0")/../plugins/session-share/scripts" && pwd)/ccshare.py"
T="$(cd "$(mktemp -d)" && pwd -P)"; trap 'rm -rf "$T"' EXIT
dev() { local n=$1; shift
  CCSHARE_HOME_OVERRIDE="$T/$n/home" CLAUDE_CONFIG_DIR="$T/$n/home/.claude" CCSHARE_DIR="$T/$n/home/.ccshare" \
  GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@t GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@t "$@"; }
enc() { python3 -c "import re,sys;print(re.sub(r'[^A-Za-z0-9]','-',sys.argv[1]))" "$1"; }
fail() { echo "FAIL: $*"; exit 1; }
has() { grep -F -- "$1" "$2" >/dev/null; }
git init -q --bare "$T/remote.git"
git init -q "$T/origin" && (cd "$T/origin" && echo hi > a.txt && git add a.txt && git -c user.name=t -c user.email=t@t commit -qm i)
mk() { git clone -q "$T/origin" "$1"; git -C "$1" remote set-url origin "$2"; }
PA="$T/A/home/work/demo"; PB="$T/B/home/src/demo"; QA="$T/A/home/work/secret"; QB="$T/B/home/src/secret"
mk "$PA" git@example.com:me/demo.git; mk "$PB" git@example.com:me/demo.git
mk "$QA" git@example.com:me/secret.git; mk "$QB" git@example.com:me/secret.git
CA="$T/A/home/.claude"; CB="$T/B/home/.claude"
DA="$CA/projects/$(enc "$PA")"; DB="$CB/projects/$(enc "$PB")"; EA="$CA/projects/$(enc "$QA")"
mkdir -p "$DA" "$CB" "$EA" "$CA/plans" "$CA/file-history/s1"
TOKEN="ghp_$(printf 'b%.0s' $(seq 36))"
line() { echo '{"type":"user","cwd":"'"$1"'","sessionId":"'"$2"'","slug":"'"$3"'","message":{"role":"user","content":"'"$4"'"},"timestamp":"2026-12-01T00:00:00Z"}'; }
line "$PA" s1 calm-blue-fox "plan it" > "$DA/s1.jsonl"
echo '{"type":"file-history-snapshot","messageId":"m1","snapshot":{"messageId":"m1","trackedFileBackups":{"'"$PA"'/a.txt":{"backupFileName":"abc@v1","version":1}},"timestamp":"2026-12-01T00:00:00Z"}}' >> "$DA/s1.jsonl"
line "$PA" s2 quiet-red-owl "private talk" > "$DA/s2.jsonl"
line "$QA" q1 none "secret project" > "$EA/q1.jsonl"
printf '# Plan\nEdit %s/a.txt\n' "$PA" > "$CA/plans/calm-blue-fox.md"
echo "sub plan" > "$CA/plans/calm-blue-fox-agent-a1b2.md"
echo "other plan" > "$CA/plans/quiet-red-owl.md"
echo "unrelated" > "$CA/plans/lone-wolf.md"
echo "hi" > "$CA/file-history/s1/abc@v1"
echo "API_KEY=$TOKEN" > "$CA/file-history/s1/def@v1"
printf '\x00\x01binary' > "$CA/file-history/s1/bin@v1"
cat > "$CA/.claude.json" <<J
{"numStartups": 3,
 "mcpServers": {
   "github": {"type": "stdio", "command": "npx", "args": ["-y", "@modelcontextprotocol/server-github"], "env": {"GITHUB_TOKEN": "$TOKEN", "LOG": "\${LOG_LEVEL:-info}"}},
   "docs": {"type": "http", "url": "https://docs.example.com/mcp", "headers": {"Authorization": "Bearer abc123secret"}},
   "files": {"type": "stdio", "command": "$T/A/home/bin/files-mcp", "args": ["--root", "$T/A/home/notes"]}
 },
 "projects": {"$PA": {"hasTrustDialogAccepted": true, "mcpServers": {"db": {"type": "stdio", "command": "db-mcp", "args": ["$PA/data.db"]}}}}}
J
cp "$CA/.claude.json" "$T/claude.json.orig"

dev A python3 "$S" init --remote "$T/remote.git" --device devA >/dev/null
STORE="$T/A/home/.ccshare/store"; P="$STORE/projects/example.com_me_demo"

echo "== 既定: プランは共有、file-history と MCP は共有しない"
dev A python3 "$S" items | tee "$T/o.txt"
has "plans: 共有する" "$T/o.txt" || fail "plans が既定でオンでない"
has "mcp: 共有しない" "$T/o.txt" || fail "mcp が既定でオフでない"
(cd "$PA" && dev A python3 "$S" push) | tee "$T/o.txt"
has "プラン 3 件" "$T/o.txt" || fail "プランの件数"
test -f "$P/plans/calm-blue-fox.md" && test -f "$P/plans/calm-blue-fox-agent-a1b2.md" || fail "会話のプランが送られていない"
test ! -e "$P/plans/lone-wolf.md" || fail "会話と関係ないプランまで送った"
has "{{CCSHARE_PROJECT}}/a.txt" "$P/plans/calm-blue-fox.md" || fail "プランのパスがプレースホルダになっていない"
has '"{{CCSHARE_PROJECT}}/a.txt"' "$P/sessions/s1.jsonl" || fail "trackedFileBackups のキーのパスが変換されていない"
test ! -e "$P/file-history" || fail "file-history は既定では送らない"
test ! -e "$STORE/mcp.json" || fail "MCP は既定では送らない"

echo "== 会話の除外"
(cd "$PA" && dev A python3 "$S" exclude session s2) | tee "$T/o.txt"
has "同期から除外しました: セッション s2" "$T/o.txt" || fail "会話の除外の表示"
test ! -e "$P/sessions/s2.jsonl" || fail "除外した会話が共有先に残っている"
test ! -e "$P/plans/quiet-red-owl.md" || fail "除外した会話のプランが共有先に残っている"
test -f "$DA/s2.jsonl" || fail "手元の会話まで消した"
echo '{"type":"assistant","cwd":"'"$PA"'","sessionId":"s2","message":{"role":"assistant","content":"more"},"timestamp":"2026-12-02T00:00:00Z"}' >> "$DA/s2.jsonl"
(cd "$PA" && dev A python3 "$S" push --no-settings) >/dev/null
test ! -e "$P/sessions/s2.jsonl" || fail "除外した会話をまた送った"

echo "== 今の会話 (最後に更新した会話) を除外 / 取り消し"
line "$PA" s3 none "newest" > "$DA/s3.jsonl"; touch -d '+1 minute' "$DA/s3.jsonl" 2>/dev/null || touch "$DA/s3.jsonl"
(cd "$PA" && dev A python3 "$S" exclude session) | tee "$T/o.txt"
has "セッション s3" "$T/o.txt" || fail "引数なしで今の会話を除外しない"
(cd "$PA" && dev A python3 "$S" include session s3) | tee "$T/o.txt"
has "同期に戻しました" "$T/o.txt" || fail "include の表示"
(cd "$PA" && dev A python3 "$S" push --no-settings) >/dev/null
test -f "$P/sessions/s3.jsonl" || fail "除外を取り消した会話が送られない"

echo "== プロジェクトの除外"
(cd "$QA" && dev A python3 "$S" push --no-settings) >/dev/null
test -d "$STORE/projects/example.com_me_secret" || fail "準備: secret プロジェクトが送られていない"
(cd "$QA" && dev A python3 "$S" exclude project) | tee "$T/o.txt"
has "作業フォルダ example.com/me/secret" "$T/o.txt" || fail "プロジェクトの除外の表示"
test ! -e "$STORE/projects/example.com_me_secret" || fail "除外したプロジェクトが共有先に残っている"
(cd "$QA" && dev A python3 "$S" push --no-settings) | tee "$T/o.txt"
has "同期から除外しています" "$T/o.txt" || fail "除外したプロジェクトの push で知らせない"
test ! -e "$STORE/projects/example.com_me_secret" || fail "除外したプロジェクトをまた送った"
dev A python3 "$S" push --all --no-settings >/dev/null
test ! -e "$STORE/projects/example.com_me_secret" || fail "--all で除外したプロジェクトを送った"
echo '{"cwd":"'"$QA"'","session_id":"x"}' | dev A python3 "$S" hook end
test ! -e "$STORE/projects/example.com_me_secret" || fail "自動同期で除外したプロジェクトを送った"
dev A python3 "$S" exclude | tee "$T/o.txt"
has "example.com/me/secret" "$T/o.txt" && has "[example.com/me/demo] s2" "$T/o.txt" || fail "除外の一覧"

echo "== file-history と MCP を有効に"
dev A python3 "$S" items add file-history >/dev/null
dev A python3 "$S" items add mcp >/dev/null
(cd "$PA" && dev A python3 "$S" push) | tee "$T/o.txt"
has "スナップショット 2 件" "$T/o.txt" || fail "スナップショットの件数"
test -f "$P/file-history/s1/abc@v1" && test -f "$P/file-history/s1/bin@v1" || fail "スナップショットが送られていない"
test ! -e "$P/file-history/s1/def@v1" || fail "秘密情報を含むスナップショットを送った"
has "def@v1" "$T/o.txt" || fail "送らなかったスナップショットを知らせない"
grep -rF "$TOKEN" "$STORE" --exclude-dir=.git >/dev/null && fail "トークンが共有先に残っている"
grep -rF "abc123secret" "$STORE" --exclude-dir=.git >/dev/null && fail "ヘッダの秘密が共有先に残っている"
has '"LOG": "${LOG_LEVEL:-info}"' "$STORE/mcp.json" || fail '${VAR} 参照は残すはず'
has '{{CCSHARE_HOME}}/bin/files-mcp' "$STORE/mcp.json" || fail "MCP のパスがプレースホルダになっていない"
has '{{CCSHARE_PROJECT}}/data.db' "$P/mcp.json" || fail "local スコープの MCP が送られていない"
cmp -s "$CA/.claude.json" "$T/claude.json.orig" || fail "push で手元の .claude.json を書き換えた"
OUT=$(cd "$PA" && dev A python3 "$S" push); echo "$OUT" | grep -F "MCP" >/dev/null && fail "変更が無いのに MCP を送り直した: $OUT"

echo "== 2台目で取り込む"
mkdir -p "$CB"
echo '{"numStartups": 1, "mcpServers": {"docs": {"type": "http", "url": "https://docs.example.com/mcp", "headers": {"Authorization": "Bearer mine-on-B"}}}}' > "$CB/.claude.json"
dev B python3 "$S" init --remote "$T/remote.git" --device devB >/dev/null
(cd "$PB" && dev B python3 "$S" pull) | tee "$T/o.txt"
test -f "$DB/s1.jsonl" && test ! -e "$DB/s2.jsonl" || fail "除外した会話を取り込んだ / s1 が無い"
has "Edit $PB/a.txt" "$CB/plans/calm-blue-fox.md" || fail "プランが届かない (パスも変換される)"
has '"'"$PB"'/a.txt"' "$DB/s1.jsonl" || fail "trackedFileBackups のキーが B のパスに戻っていない"
cmp -s "$CB/file-history/s1/bin@v1" "$CA/file-history/s1/bin@v1" || fail "スナップショットが届かない"
python3 - "$CB/.claude.json" "$PB" "$T/B/home" <<'PY' || fail "B の .claude.json が期待どおりでない"
import json, sys
d = json.load(open(sys.argv[1])); pb, home = sys.argv[2], sys.argv[3]
m = d["mcpServers"]
assert d["numStartups"] == 1, "他の値を消した"
assert "github" not in m, "秘密が無いサーバを追加した"
assert m["docs"]["headers"]["Authorization"] == "Bearer mine-on-B", "手元の秘密を伏せ字で上書きした"
assert m["files"]["command"] == home + "/bin/files-mcp", m["files"]
assert d["projects"][pb]["mcpServers"]["db"]["args"] == [pb + "/data.db"], d["projects"]
PY
has "github は秘密の値 (env.GITHUB_TOKEN)" "$T/o.txt" || fail "秘密が足りないサーバを知らせない"
(cd "$QB" && dev B python3 "$S" pull) | tee "$T/o.txt"
has "同期から除外しています" "$T/o.txt" || fail "除外したプロジェクトを B で知らせない"

echo "== 秘密の値を B で入れると一致として扱う。削除は相手に伝わる"
python3 - "$CB/.claude.json" "$TOKEN" <<'PY'
import json, sys
d = json.load(open(sys.argv[1]))
d["mcpServers"]["github"] = {"type": "stdio", "command": "npx", "args": ["-y", "@modelcontextprotocol/server-github"],
                             "env": {"GITHUB_TOKEN": "other-token-on-B-123", "LOG": "${LOG_LEVEL:-info}"}}
del d["mcpServers"]["files"]
json.dump(d, open(sys.argv[1], "w"), indent=2)
PY
(cd "$PB" && dev B python3 "$S" push) | tee "$T/o.txt"
grep -F "other-token-on-B" "$STORE/mcp.json" >/dev/null 2>&1 && fail "B の秘密が送られた"
(cd "$PA" && dev A python3 "$S" pull) | tee "$T/o.txt"
python3 - "$CA/.claude.json" "$TOKEN" <<'PY' || fail "A の .claude.json が期待どおりでない"
import json, sys
m = json.load(open(sys.argv[1]))["mcpServers"]
assert "files" not in m, "B で削除したサーバが A に残っている"
assert m["github"]["env"]["GITHUB_TOKEN"] == sys.argv[2], "A の秘密が変わった"
PY
ls "$T/A/home/.ccshare/backup-claude-json/"*.json >/dev/null || fail ".claude.json のバックアップが無い"

echo "== items remove で共有先から消す"
dev A python3 "$S" items remove file-history >/dev/null
test ! -e "$P/file-history" || fail "file-history が共有先に残っている"
dev A python3 "$S" items remove mcp >/dev/null
test ! -e "$STORE/mcp.json" && test ! -e "$P/mcp.json" || fail "MCP の設定が共有先に残っている"
echo "OK"
