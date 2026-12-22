#!/usr/bin/env bash
# 旧名 session-share → session-sync の移行のテスト。
# 移行用の session-share (plugins/session-share) が session-sync を入れて自分を外すこと、
# session-sync が古い session-share (0.17.0 以前、自動同期あり) を見つけて外せることを確かめる。
# 本物の claude の代わりに、installed_plugins.json を書き換える偽物を使う
set -euo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd -P)"
M="$HERE/plugins/session-share/scripts/migrate.py"
S="$HERE/plugins/session-sync/scripts/ccshare.py"
T="$(cd "$(mktemp -d)" && pwd -P)"; trap 'rm -rf "$T"' EXIT
fail() { echo "FAIL: $*"; exit 1; }
PY="$(command -v python3)"
IP="$T/home/.claude/plugins/installed_plugins.json"
dev() { env -u CLAUDE_CODE_EXECPATH CCSHARE_HOME_OVERRIDE="$T/home" CLAUDE_CONFIG_DIR="$T/home/.claude" CCSHARE_DIR="$T/home/.ccshare" \
  CCSHARE_CLAUDE="$T/claude" FAKE_LOG="$T/log" FAKE_IP="$IP" "$@"; }
mkdir -p "$T/home/.claude/plugins"
installed() { # 名前@マーケットプレイス:版 ...
  "$PY" - "$IP" "$@" <<'EOF'
import json, sys
p = {}
for a in sys.argv[2:]:
    pid, ver = a.split(":")
    p[pid] = [{"scope": "user", "installPath": "/x/" + pid, "version": ver}]
json.dump({"version": 2, "plugins": p}, open(sys.argv[1], "w"))
EOF
}
ids() { "$PY" -c 'import json,sys;print(" ".join(sorted(json.load(open(sys.argv[1]))["plugins"])))' "$IP"; }

cat > "$T/fake.py" <<'EOF'
import json, os, sys
a = sys.argv[1:]
open(os.environ["FAKE_LOG"], "a").write(" ".join(a) + "\n")
ip = os.environ["FAKE_IP"]
d = json.load(open(ip))
def out(o, code=0):
    print(json.dumps(o)); sys.exit(code)
if a[:2] == ["plugin", "marketplace"]:
    open(os.environ["FAKE_LOG"] + ".mkt", "w").write("updated")
    out({"outcome": "ok"})
if a[:2] == ["plugin", "install"]:
    fails = os.environ.get("FAKE_INSTALL_FAIL")
    if fails == "always" or (fails == "until-mkt" and not os.path.exists(os.environ["FAKE_LOG"] + ".mkt")):
        out({"outcome": "error", "message": "Plugin not found"}, 1)
    d["plugins"][a[2]] = [{"scope": a[a.index("--scope") + 1], "installPath": "/x/" + a[2], "version": "0.18.0"}]
elif a[:2] == ["plugin", "uninstall"]:
    d["plugins"].pop(a[2], None)
json.dump(d, open(ip, "w"))
out({"outcome": "ok"})
EOF
printf '#!/usr/bin/env bash\nexec "%s" "%s" "$@"\n' "$PY" "$T/fake.py" > "$T/claude"; chmod +x "$T/claude"

echo "== 移行用の session-share: session-sync を入れてから、自分を外す"
installed "session-share@claude-session-share:0.18.0" "other@x:1.0.0"
OUT="$(echo '{}' | dev "$PY" "$M" --hook)"; echo "$OUT"
echo "$OUT" | grep -F '"systemMessage"' >/dev/null || fail "お知らせが出ない"
echo "$OUT" | grep -F "/session-sync-settings" >/dev/null || fail "新しいコマンドの案内が無い"
[ "$(ids)" = "other@x session-sync@claude-session-share" ] || fail "入れ替わっていない: $(ids)"
[ "$(sed -n 1p "$T/log")" = "plugin install session-sync@claude-session-share --scope user --json" ] || fail "1 つめ: $(sed -n 1p "$T/log")"
[ "$(sed -n 2p "$T/log")" = "plugin uninstall session-share@claude-session-share --scope user --json" ] || fail "2 つめ: $(sed -n 2p "$T/log")"
OUT="$(echo '{}' | dev "$PY" "$M" --hook)"; [ -z "$OUT" ] || fail "切り替え済みなのに何か出た: $OUT"
dev "$PY" "$M" --json | grep -F '"ok": true' >/dev/null || fail "切り替え済みの結果"
[ ! -e "$T/home/.ccshare/rename.lock" ] || fail "ロックが残っている"

echo "== マーケットプレイスの一覧が古いときは、更新してから入れ直す"
rm -f "$T/log" "$T/log.mkt"; installed "session-share@claude-session-share:0.18.0"
dev env FAKE_INSTALL_FAIL=until-mkt "$PY" "$M" --json | grep -F '"ok": true' >/dev/null || fail "更新してからの再試行"
grep -F "plugin marketplace update claude-session-share" "$T/log" >/dev/null || fail "マーケットプレイスを更新していない"
[ "$(ids)" = "session-sync@claude-session-share" ] || fail "入れ替わっていない: $(ids)"

echo "== 入れられないときは session-share を残し、手順を出す"
rm -f "$T/log" "$T/log.mkt"; installed "session-share@claude-session-share:0.18.0"
if dev env FAKE_INSTALL_FAIL=always "$PY" "$M" > "$T/out.txt"; then fail "失敗したのに成功扱い"; fi
cat "$T/out.txt"
[ "$(ids)" = "session-share@claude-session-share" ] || fail "入れられないのに外した: $(ids)"
grep -F "claude plugin install session-sync@claude-session-share --scope user" "$T/out.txt" >/dev/null || fail "手順が出ない"
OUT="$(echo '{}' | dev env FAKE_INSTALL_FAIL=always "$PY" "$M" --hook)"; echo "$OUT" | grep -F systemMessage >/dev/null || fail "フックで失敗を知らせない"

echo "== session-sync: 古い session-share (自動同期あり) が残っていたら知らせて、外す"
rm -f "$T/log"; installed "session-sync@claude-session-sync:0.18.0" "session-share@claude-session-share:0.17.0"
J="$(dev "$PY" "$S" update --check --json)"; echo "$J"
echo "$J" | grep -F '"legacy": ["session-share@claude-session-share"]' >/dev/null || fail "古い版を見つけない"
OUT="$(echo '{"cwd":"/nowhere"}' | dev "$PY" "$S" hook start)"; echo "$OUT"
echo "$OUT" | grep -F "二重に動きます" >/dev/null || fail "フックで知らせない"
dev "$PY" "$S" migrate --json | grep -F '"removed": ["session-share@claude-session-share"]' >/dev/null || fail "外せない"
[ "$(ids)" = "session-sync@claude-session-sync" ] || fail "外れていない: $(ids)"
OUT="$(echo '{"cwd":"/nowhere"}' | dev "$PY" "$S" hook start)"; [ -z "$OUT" ] || fail "外したのにまだ知らせる: $OUT"
dev "$PY" "$S" update --check --json | grep -F '"legacy": []' >/dev/null || fail "外したあとも残っている扱い"

echo "== 移行用 (0.18.0 以降) の session-share は自動同期をしないので、知らせない"
installed "session-sync@claude-session-sync:0.18.0" "session-share@claude-session-sync:0.18.0"
OUT="$(echo '{"cwd":"/nowhere"}' | dev "$PY" "$S" hook start)"; [ -z "$OUT" ] || fail "移行用なのに知らせた: $OUT"
echo "OK: rename"
