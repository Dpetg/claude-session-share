#!/usr/bin/env bash
# 設定画面で、このデバイスにあってまだ共有していないプロジェクト・会話を選んで共有する通しテスト
set -euo pipefail
S="$(cd "$(dirname "$0")/../plugins/session-sync/scripts" && pwd)/ccshare.py"
T="$(cd "$(mktemp -d)" && pwd -P)"; trap 'rm -rf "$T"' EXIT
dev() { CCSHARE_HOME_OVERRIDE="$T/A/home" CLAUDE_CONFIG_DIR="$T/A/home/.claude" CCSHARE_DIR="$T/A/home/.ccshare" \
  GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@t GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@t "$@"; }
enc() { python3 -c "import re,sys;print(re.sub(r'[^A-Za-z0-9]','-',sys.argv[1]))" "$1"; }
fail() { echo "FAIL: $*"; exit 1; }
conv() { # フォルダ 会話ID 日
  local d="$T/A/home/.claude/projects/$(enc "$1")"; mkdir -p "$d"
  echo '{"type":"user","cwd":"'"$1"'","sessionId":"'$2'","message":{"role":"user","content":"task '$2'"},"timestamp":"2026-12-0'$3'T10:00:00Z"}' > "$d/$2.jsonl"
}
json() { python3 -c "import json,sys;s=json.load(sys.stdin);$1" || fail "$2"; }
git init -q --bare "$T/remote.git"
git init -q "$T/origin" && (cd "$T/origin" && echo hi > a.txt && git add a.txt && git -c user.name=t -c user.email=t@t commit -qm i)
PA="$T/A/home/work/app"; git clone -q "$T/origin" "$PA"; git -C "$PA" remote set-url origin git@example.com:me/app.git
mkdir -p "$PA/sub"
PN="$T/A/home/notes"; mkdir -p "$PN"   # git ではないフォルダ
PG="$T/A/home/gone"                    # 消えたフォルダ
conv "$PA" a1 1; conv "$PA" a2 2; conv "$PA/sub" a3 3; conv "$PN" n1 4; conv "$PG" g1 5
dev python3 "$S" init --remote "$T/remote.git" --device devA >/dev/null
STORE="$T/A/home/.ccshare/store"

# まだ何も共有していない: このデバイスのプロジェクトが「共有しない」で並ぶ
dev python3 "$S" choices | json '
p = {x["key"]: x for x in s["projects"]}
assert set(p) == {"example.com/me/app", "notes"}, list(p)
a = p["example.com/me/app"]
assert a["mode"] == "none" and not a["linked"] and a["local"] == 3 and a["root"].endswith("/work/app"), a
assert p["notes"]["mode"] == "none" and p["notes"]["local"] == 1, p["notes"]' "未共有のプロジェクトが一覧に出ない"
dev python3 "$S" choices --project example.com/me/app | json '
assert s["mode"] == "none" and [r["id"] for r in s["sessions"]] == ["a3", "a2", "a1"], s
assert not any(r["on"] for r in s["sessions"]) and all(r["local"] for r in s["sessions"]), s' "未共有のプロジェクトの会話"

# 会話を 1 つだけ選んで共有する: その場で送られ、ほかの会話は送られない
dev python3 "$S" apply '{"sessions": [{"key": "example.com/me/app", "id": "a2", "share": true}]}' > "$T/o.txt"
cat "$T/o.txt"
P="$STORE/projects/example.com_me_app/sessions"
test -f "$P/a2.jsonl" || fail "選んだ会話が送られていない"
test ! -e "$P/a1.jsonl" && test ! -e "$P/a3.jsonl" || fail "選んでいない会話まで送られた"
git -C "$T/remote.git" log --oneline | grep "settings from devA" >/dev/null || fail "共有先に送られていない"
(cd "$PA" && dev python3 "$S" push --no-settings) >/dev/null
test ! -e "$P/a1.jsonl" || fail "push で選んでいない会話まで送られた"
dev python3 "$S" choices | json '
a = [x for x in s["projects"] if x["key"] == "example.com/me/app"][0]
assert a["mode"] == "some" and a["selected"] == 1 and a["linked"], a' "一部だけ共有の表示"
dev python3 "$S" choices --project example.com/me/app | json '
on = {r["id"]: r["on"] for r in s["sessions"]}
assert on == {"a1": False, "a2": True, "a3": False}, on' "一部だけ共有の会話の表示"

# 会話ごとの共有の印 (設定画面が入力欄の右に出す)
(cd "$PA" && dev python3 "$S" shared --session a2) | json 'assert s["on"] and s["stored"] and s["mode"] == "some", s' "共有した会話の印"
(cd "$PA" && dev python3 "$S" shared --session a1) | json 'assert not s["on"] and not s["stored"], s' "共有していない会話の印"
(cd "$PN" && dev python3 "$S" shared --session n1) | json 'assert s["mode"] == "none" and not s["on"], s' "未共有のプロジェクトの印"
CCSHARE_DIR="$T/none" python3 "$S" shared | json 'assert s == {"setup": False}, s' "未設定のときの印"

# デスクトップアプリのセクション (読むだけ)。アプリの保存のしかたをまねたフォルダを用意する
D="$T/desktop"; mkdir -p "$D/claude-code-sessions/acc/org"
cat > "$D/claude_desktop_config.json" <<'J'
{"preferences": {"dframe-group-scopes": {"acc/org": {
  "groups": [{"id": "cg-1", "name": "事務所", "mode": "code"}, {"id": "cg-2", "name": "勉強", "mode": "code"}, {"id": "cg-9", "name": "チャット", "mode": "chat"}],
  "assignments": {"code:local_u1": "cg-1", "code:local_u2": "cg-1", "code:local_u3": "cg-2", "code:local_u9": "cg-1"},
  "order": {}}}}, "preferences": {"dframe-group-scopes": {"acc/org": {
  "groups": [{"id": "cg-1", "name": "事務所", "mode": "code"}, {"id": "cg-2", "name": "勉強", "mode": "code"}, {"id": "cg-9", "name": "チャット", "mode": "chat"}],
  "assignments": {"code:local_u1": "cg-1", "code:local_u2": "cg-1", "code:local_u3": "cg-2", "code:local_u9": "cg-1"},
  "order": {}}}}}
J
echo '{"sessionId": "local_u1", "cliSessionId": "a1"}' > "$D/claude-code-sessions/acc/org/local_u1.json"
echo '{"sessionId": "local_u2", "cliSessionId": "n1"}' > "$D/claude-code-sessions/acc/org/local_u2.json"
echo '{"sessionId": "local_u3", "cliSessionId": "a3"}' > "$D/claude-code-sessions/acc/org/local_u3.json"
echo '{"sessionId": "local_u9", "cliSessionId": "zz"}' > "$D/claude-code-sessions/acc/org/local_u9.json"
sum_before=$(cat "$D/claude_desktop_config.json" "$D"/claude-code-sessions/acc/org/* | cksum)
CCSHARE_DESKTOP_DIR="$D" dev python3 "$S" choices --sections | json '
assert s["found"], s
g = {x["name"]: x for x in s["sections"]}
assert list(g) == ["事務所", "勉強"], list(g)
assert sorted((r["key"], r["id"]) for r in g["事務所"]["sessions"]) == [("example.com/me/app", "a1"), ("notes", "n1")], g["事務所"]
assert [(r["id"], r["on"]) for r in g["勉強"]["sessions"]] == [("a3", False)], g["勉強"]' "デスクトップアプリのセクション"
test "$sum_before" = "$(cat "$D/claude_desktop_config.json" "$D"/claude-code-sessions/acc/org/* | cksum)" || fail "アプリのファイルを書き換えた"
CCSHARE_DESKTOP_DIR="$T/no-desktop" dev python3 "$S" choices --sections | json 'assert s == {"found": False, "sections": []}, s' "アプリが無いときのセクション"

# もう 1 つ足す / 1 つ外す
dev python3 "$S" apply '{"sessions": [{"key": "example.com/me/app", "id": "a1", "share": true}, {"key": "example.com/me/app", "id": "a2", "share": false}]}' >/dev/null
test -f "$P/a1.jsonl" && test ! -e "$P/a2.jsonl" || fail "会話の追加と取り消し"
# 最後の 1 つを外すと、プロジェクトごと共有しない
dev python3 "$S" apply '{"sessions": [{"key": "example.com/me/app", "id": "a1", "share": false}]}' >/dev/null
test ! -e "$STORE/projects/example.com_me_app" || fail "共有をやめたプロジェクトが共有先に残っている"
dev python3 "$S" choices | json '
a = [x for x in s["projects"] if x["key"] == "example.com/me/app"][0]
assert a["mode"] == "none", a' "共有をやめた表示"

# プロジェクトごと共有する: すべての会話がその場で送られる
dev python3 "$S" apply '{"projects": {"example.com/me/app": "all", "notes": "all"}}' >/dev/null
for i in a1 a2 a3; do test -f "$P/$i.jsonl" || fail "すべて共有で $i が送られていない"; done
test -f "$STORE/projects/notes/sessions/n1.jsonl" || fail "git ではないフォルダのプロジェクトが送られていない"
dev python3 "$S" choices | json '
m = {x["key"]: x["mode"] for x in s["projects"]}
assert m == {"example.com/me/app": "all", "notes": "all"}, m' "すべて共有の表示"

# 入力欄の上の帯のボタン: まだリンクしていない git のフォルダの今のセッションを、その場で共有する / やめる
PB="$T/A/home/work/band"; git clone -q "$T/origin" "$PB"; git -C "$PB" remote set-url origin git@example.com:me/band.git
mkdir -p "$PB/sub"; conv "$PB" b1 6; conv "$PB" b2 7
(cd "$PB/sub" && dev python3 "$S" shared --session b2) > "$T/b.json"
json 'assert s["key"] == "example.com/me/band" and not s["linked"] and s["mode"] == "none" and not s["on"], s
assert s["root"].endswith("/work/band"), s' "未リンクの git フォルダの印" < "$T/b.json"
ROOT=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["root"])' "$T/b.json")
dev python3 "$S" apply '{"sessions": [{"key": "example.com/me/band", "id": "b2", "share": true}], "roots": {"example.com/me/band": "'"$ROOT"'"}}' >/dev/null
PBS="$STORE/projects/example.com_me_band/sessions"
test -f "$PBS/b2.jsonl" || fail "帯で共有したセッションが送られていない"
test ! -e "$PBS/b1.jsonl" || fail "帯で選んでいないセッションまで送られた"
(cd "$PB" && dev python3 "$S" shared --session b2) | json 'assert s["linked"] and s["on"] and s["stored"] and s["mode"] == "some", s' "帯で共有したあとの印"
dev python3 "$S" apply '{"sessions": [{"key": "example.com/me/band", "id": "b2", "share": false}], "roots": {}}' >/dev/null
test ! -e "$PBS/b2.jsonl" || fail "帯で共有をやめたのに共有先に残っている"
test -f "$T/A/home/.claude/projects/$(enc "$PB")/b2.jsonl" || fail "帯で共有をやめたら手元のセッションまで消えた"
(cd "$PB" && dev python3 "$S" shared --session b2) | json 'assert not s["on"] and not s["stored"], s' "帯で共有をやめたあとの印"
echo "OK"
