#!/usr/bin/env bash
# 共有先の一覧から選んで取り込む通しテスト: 取り込み先のフォルダの候補・作成、選んだ会話だけの取り込み、
# 取り込み済みの会話の更新、従来どおりの「すべて取り込む」
set -euo pipefail
S="$(cd "$(dirname "$0")/../plugins/session-share/scripts" && pwd)/ccshare.py"
T="$(cd "$(mktemp -d)" && pwd -P)"; trap 'rm -rf "$T"' EXIT
dev() { local n=$1; shift
  CCSHARE_HOME_OVERRIDE="$T/$n/home" CLAUDE_CONFIG_DIR="$T/$n/home/.claude" CCSHARE_DIR="$T/$n/home/.ccshare" \
  GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@t GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@t "$@"; }
enc() { python3 -c "import re,sys;print(re.sub(r'[^A-Za-z0-9]','-',sys.argv[1]))" "$1"; }
fail() { echo "FAIL: $*"; exit 1; }
json() { python3 -c "import json,sys;s=json.load(sys.stdin);$1" || fail "$2"; }
conv() { # デバイス フォルダ 会話ID 内容
  local d="$T/$1/home/.claude/projects/$(enc "$2")"; mkdir -p "$d"
  echo '{"type":"user","cwd":"'"$2"'","sessionId":"'$3'","message":{"role":"user","content":"'"$4"'"},"timestamp":"2026-12-01T10:00:00Z"}' >> "$d/$3.jsonl"
}
git init -q --bare "$T/remote.git"
git init -q "$T/origin" && (cd "$T/origin" && echo hi > a.txt && git add a.txt && git -c user.name=t -c user.email=t@t commit -qm i)
PA="$T/A/home/Git/app"; git clone -q "$T/origin" "$PA"; git -C "$PA" remote set-url origin git@example.com:me/app.git
NA="$T/A/home/docs/notes"; mkdir -p "$NA"
conv A "$PA" a1 "one"; conv A "$PA" a2 "two"; conv A "$PA" a3 "three"; conv A "$NA" n1 "note"
dev A python3 "$S" init --remote "$T/remote.git" --device devA >/dev/null
# A のデスクトップアプリでは、a1 と n1 が「事務所」セクション、a2 が「勉強」セクションに入っている (読むだけ)
export CCSHARE_DESKTOP_DIR="$T/no-desktop"
DA="$T/A/desktop"; mkdir -p "$DA/claude-code-sessions/acc/org"
echo '{"preferences": {"dframe-group-scopes": {"acc/org": {"groups": [{"id": "g1", "name": "事務所", "mode": "code"}, {"id": "g2", "name": "勉強", "mode": "code"}], "assignments": {"code:local_u1": "g1", "code:local_u2": "g2", "code:local_u3": "g1"}}}}}' > "$DA/claude_desktop_config.json"
for x in "u1 a1" "u2 a2" "u3 n1"; do set -- $x; echo '{"sessionId": "local_'$1'", "cliSessionId": "'$2'"}' > "$DA/claude-code-sessions/acc/org/local_$1.json"; done
CCSHARE_DESKTOP_DIR="$DA" dev A python3 "$S" apply '{"projects": {"example.com/me/app": "all", "notes": "all"}}' >/dev/null
dev B python3 "$S" init --remote "$T/remote.git" --device devB >/dev/null

# B: 共有先のプロジェクトと、各デバイスのフォルダ・取り込み先の候補が並ぶ
dev B python3 "$S" choices | json '
p = {x["key"]: x for x in s["projects"]}
a = p["example.com/me/app"]
assert a["devices"] == {"devA": "'"$PA"'"} and a["root"] is None and a["pull"] is None, a
assert a["suggest"] == "'"$T/B/home/Git/app"'", a["suggest"]
assert a["sections"] == ["事務所", "勉強"] and p["notes"]["sections"] == ["事務所"], (a, p["notes"])
assert p["notes"]["suggest"] == "'"$T/B/home/docs/notes"'", p["notes"]' "共有先の一覧"
dev B python3 "$S" choices --project example.com/me/app | json '
assert [r["id"] for r in s["sessions"]] and not any(r["pick"] or r["local"] for r in s["sessions"]), s
assert {r["id"]: r["section"] for r in s["sessions"]} == {"a1": "事務所", "a2": "勉強", "a3": None}, s["sessions"]
assert s["suggest"].endswith("/B/home/Git/app"), s' "まだ取り込んでいない会話の一覧"

# B: a2 だけを、候補のフォルダ (まだ無い) に取り込む
dev B python3 "$S" apply '{"pull": [{"key": "example.com/me/app", "sessions": ["a2"]}]}' > "$T/o.txt"
cat "$T/o.txt"
PB="$T/B/home/Git/app"; DB="$T/B/home/.claude/projects/$(enc "$PB")"
test -d "$PB" || fail "取り込み先のフォルダが作られていない"
test -f "$DB/a2.jsonl" || fail "選んだ会話が取り込まれていない"
test ! -e "$DB/a1.jsonl" && test ! -e "$DB/a3.jsonl" || fail "選んでいない会話まで取り込まれた"
grep -F '"cwd":"'"$PB"'"' "$DB/a2.jsonl" >/dev/null || fail "フォルダのパスが B のものになっていない"
dev B python3 "$S" choices --project example.com/me/app | json '
pk = {r["id"]: r["pick"] for r in s["sessions"]}
assert pk == {"a1": False, "a2": True, "a3": False} and s["pull"] == "selected", (pk, s["pull"])' "取り込みの状態"

# A で a2 を更新し a4 を足す → B の pull では a2 だけ更新され、a4 は取り込まない
conv A "$PA" a2 "two more"; conv A "$PA" a4 "four"
(cd "$PA" && dev A python3 "$S" push --no-settings) >/dev/null
(cd "$PB" && dev B python3 "$S" pull --no-settings) >/dev/null
grep -F "two more" "$DB/a2.jsonl" >/dev/null || fail "取り込み済みの会話が更新されない"
test ! -e "$DB/a4.jsonl" || fail "選んでいない新しい会話まで取り込まれた"
echo '{"cwd":"'"$PB"'"}' | dev B python3 "$S" hook start >/dev/null 2>&1 || true
test ! -e "$DB/a4.jsonl" || fail "自動の取り込みで選んでいない会話まで取り込まれた"

# 一覧からもう 1 つ選ぶ / 新しい会話もすべて取り込むにする
dev B python3 "$S" apply '{"pull": [{"key": "example.com/me/app", "sessions": ["a4"]}]}' >/dev/null
test -f "$DB/a4.jsonl" && test ! -e "$DB/a1.jsonl" || fail "追加で選んだ会話の取り込み"
dev B python3 "$S" apply '{"pull": [{"key": "example.com/me/app", "all": true}]}' >/dev/null
test -f "$DB/a1.jsonl" && test -f "$DB/a3.jsonl" || fail "すべて取り込むにしても取り込まれない"

# 取り込み先を自分で決める (git ではないフォルダ)
MB="$T/B/home/Documents/my-notes"
dev B python3 "$S" apply '{"pull": [{"key": "notes", "root": "'"$MB"'", "all": true}]}' >/dev/null
test -f "$T/B/home/.claude/projects/$(enc "$MB")/n1.jsonl" || fail "選んだフォルダに取り込まれない"
OUT=$(dev B python3 "$S" apply '{"pull": [{"key": "example.com/me/other", "root": "'"$MB"'"}]}' 2>&1) && fail "別のプロジェクトのフォルダに取り込めてしまう"
echo "$OUT" | grep -F "すでに notes のフォルダ" >/dev/null || fail "フォルダの重複のエラー: $OUT"

# 従来どおりにリンクしたプロジェクト (選んでいない) は、すべて取り込む
dev A python3 "$S" choices | json '
a = [x for x in s["projects"] if x["key"] == "example.com/me/app"][0]
assert a["pull"] == "all" and set(a["devices"]) == {"devA", "devB"}, a' "従来のリンクは すべて取り込む"
echo "OK"
