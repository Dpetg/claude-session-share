#!/usr/bin/env bash
# 選択式の切り替え (/session-share:choose) が使う choices / apply の通しテスト
set -euo pipefail
S="$(cd "$(dirname "$0")/../plugins/session-share/scripts" && pwd)/ccshare.py"
T="$(cd "$(mktemp -d)" && pwd -P)"; trap 'rm -rf "$T"' EXIT
dev() { CCSHARE_HOME_OVERRIDE="$T/A/home" CLAUDE_CONFIG_DIR="$T/A/home/.claude" CCSHARE_DIR="$T/A/home/.ccshare" \
  GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@t GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@t "$@"; }
enc() { python3 -c "import re,sys;print(re.sub(r'[^A-Za-z0-9]','-',sys.argv[1]))" "$1"; }
fail() { echo "FAIL: $*"; exit 1; }
git init -q --bare "$T/remote.git"
git init -q "$T/origin" && (cd "$T/origin" && echo hi > a.txt && git add a.txt && git -c user.name=t -c user.email=t@t commit -qm i)
PA="$T/A/home/work/demo"; git clone -q "$T/origin" "$PA"; git -C "$PA" remote set-url origin git@example.com:me/demo.git
DA="$T/A/home/.claude/projects/$(enc "$PA")"; mkdir -p "$DA"
for i in 1 2; do
  echo '{"type":"user","cwd":"'"$PA"'","sessionId":"s'$i'","message":{"role":"user","content":"task '$i'"},"timestamp":"2026-12-0'$i'T10:00:00Z"}' > "$DA/s$i.jsonl"
  echo '{"type":"ai-title","sessionId":"s'$i'","aiTitle":"題名 '$i'"}' >> "$DA/s$i.jsonl"
done
dev python3 "$S" init --remote "$T/remote.git" --device devA >/dev/null
(cd "$PA" && dev python3 "$S" push) >/dev/null

dev python3 "$S" choices > "$T/c.json"
python3 - "$T/c.json" <<'PY' || fail "choices の内容"
import json, sys
s = json.load(open(sys.argv[1]))
items = {i["name"]: i["on"] for i in s["items"]}
assert items == {"plans": True, "file-history": False, "mcp": False, "rules": False}, items
assert "settings.json" in s["always_shared"]
p = s["projects"]
assert [x["key"] for x in p] == ["example.com/me/demo"] and p[0]["shared"] == 2 and not p[0]["excluded"], p
PY
dev python3 "$S" choices --project example.com/me/demo --limit 1 > "$T/s.json"
python3 - "$T/s.json" <<'PY' || fail "choices --project の内容"
import json, sys
s = json.load(open(sys.argv[1]))
assert s["total"] == 2 and len(s["sessions"]) == 1, s
r = s["sessions"][0]
assert r["id"] == "s2" and r["title"] == "題名 2" and r["local"] and r["shared"] and r["last"].startswith("2026-12-02"), r
PY
(cd "$PA" && dev python3 "$S" choices --project . >/dev/null) || fail "パスでプロジェクトを指定できない"

dev python3 "$S" apply - > "$T/o.txt" <<'J'
{"items": {"mcp": true, "rules": true}, "sessions": [{"key": "example.com/me/demo", "id": "s1", "excluded": true}]}
J
cat "$T/o.txt"
grep -F "同期から除外しました: セッション s1 (題名 1)" "$T/o.txt" >/dev/null || fail "会話の除外の表示"
STORE="$T/A/home/.ccshare/store"
test ! -e "$STORE/projects/example.com_me_demo/sessions/s1.jsonl" || fail "除外した会話が共有先に残っている"
git -C "$T/remote.git" log --oneline | grep "settings from devA" >/dev/null || fail "共有先に送られていない"
dev python3 "$S" choices | python3 -c "import json,sys;s=json.load(sys.stdin);i={x['name']:x['on'] for x in s['items']};assert i['mcp'] and i['rules'],i" || fail "項目が切り替わらない"
dev python3 "$S" apply '{"projects": {"example.com/me/demo": true}}' | grep -F "作業フォルダ example.com/me/demo" >/dev/null || fail "プロジェクトの除外"
test ! -e "$STORE/projects/example.com_me_demo" || fail "除外したプロジェクトが共有先に残っている"
dev python3 "$S" apply '{"projects": {"example.com/me/demo": false}, "sessions": [{"key": "example.com/me/demo", "id": "s1", "excluded": false}]}' >/dev/null
(cd "$PA" && dev python3 "$S" push --no-settings) >/dev/null
test -f "$STORE/projects/example.com_me_demo/sessions/s1.jsonl" || fail "同期に戻した会話が送られない"
OUT=$(dev python3 "$S" apply '{"items": {"settings.json": false}}' 2>&1) && fail "既定の項目を外せてしまう"
echo "$OUT" | grep -F "外せません" >/dev/null || fail "既定の項目のエラー表示: $OUT"
OUT=$(dev python3 "$S" apply 'not json' 2>&1) && fail "壊れた JSON で成功した"
echo "$OUT" | grep -F "JSON を読めませんでした" >/dev/null || fail "壊れた JSON の扱い: $OUT"
echo "OK"
