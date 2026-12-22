#!/usr/bin/env bash
# プラグインの更新 (ccshare update) のテスト。
# installed_plugins.json / known_marketplaces.json を手で作り、本物の claude の代わりに引数を記録する偽物を使う
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../plugins/session-share" && pwd -P)"
S="$ROOT/scripts/ccshare.py"
T="$(cd "$(mktemp -d)" && pwd -P)"; trap 'rm -rf "$T"' EXIT
fail() { echo "FAIL: $*"; exit 1; }
PY="$(command -v python3)"
CUR="$("$PY" -c 'import json,sys;print(json.load(open(sys.argv[1]))["version"])' "$ROOT/.claude-plugin/plugin.json")"
dev() { env -u CLAUDE_CODE_EXECPATH CCSHARE_HOME_OVERRIDE="$T/home" CLAUDE_CONFIG_DIR="$T/home/.claude" CCSHARE_DIR="$T/home/.ccshare" "$@"; }
mkdir -p "$T/home/.claude/plugins" "$T/mkt/plugins/session-share/.claude-plugin"
setver() { echo '{"name":"session-share","version":"'"$1"'"}' > "$T/mkt/plugins/session-share/.claude-plugin/plugin.json"; }
setver "$CUR"
cat > "$T/home/.claude/plugins/known_marketplaces.json" <<JSON
{"claude-session-share": {"source": {"source": "directory", "path": "$T/mkt"}, "installLocation": "$T/mkt"}}
JSON
cat > "$T/home/.claude/plugins/installed_plugins.json" <<JSON
{"version": 2, "plugins": {"session-share@claude-session-share": [{"scope": "user", "installPath": "$ROOT", "version": "$CUR",
  "entryDeclarations": {"relativeSource": "./plugins/session-share"}}]}}
JSON

cat > "$T/claude" <<'SH'
#!/usr/bin/env bash
echo "$* CLAUDECODE=${CLAUDECODE:-}" >> "$FAKE_LOG"
case "$2" in
  marketplace) echo '{"command":"marketplace-update","outcome":"ok"}' ;;
  update) [ -n "${FAKE_FAIL:-}" ] && { echo '{"command":"update","outcome":"error","message":"network unreachable"}'; exit 1; }
          echo '{"command":"update","outcome":"ok","updateOutcome":"updated","oldVersion":"'"$FAKE_OLD"'","newVersion":"'"$FAKE_NEW"'"}' ;;
esac
SH
chmod +x "$T/claude"
export FAKE_LOG="$T/log" FAKE_OLD="$CUR" FAKE_NEW=9.9.9

# 最新なら更新しない
J="$(dev env CCSHARE_CLAUDE="$T/claude" "$PY" "$S" update --check --json)"; echo "$J"
echo "$J" | grep -F '"update": false' >/dev/null || fail "最新なのに更新ありになった"
echo "$J" | grep -F '"claude": true' >/dev/null || fail "claude が見つからない扱い"
dev env CCSHARE_CLAUDE="$T/claude" "$PY" "$S" update > "$T/out.txt"; cat "$T/out.txt"
grep -F "最新です" "$T/out.txt" >/dev/null || fail "最新の表示"
[ ! -e "$T/log" ] || fail "最新なのに claude を実行した"

# 新しい版が出た。12 時間以内に確かめた結果は使い回し、--force で確かめ直す
setver 9.9.9
dev env CCSHARE_CLAUDE="$T/claude" "$PY" "$S" update --check --json | grep -F '"update": false' >/dev/null || fail "前の結果を使っていない"
J="$(dev env CCSHARE_CLAUDE="$T/claude" "$PY" "$S" update --check --force --json)"; echo "$J"
echo "$J" | grep -F '"latest": "9.9.9"' >/dev/null || fail "新しい版を見つけられない"
echo "$J" | grep -F '"update": true' >/dev/null || fail "更新ありにならない"

# 更新は claude plugin marketplace update → claude plugin update の順で、親の Claude Code の印を外して実行する
dev env CCSHARE_CLAUDE="$T/claude" CLAUDECODE=1 "$PY" "$S" update --json > "$T/out.txt"; cat "$T/out.txt"; cat "$T/log"
grep -F '"new": "9.9.9"' "$T/out.txt" >/dev/null || fail "更新の結果"
[ "$(sed -n 1p "$T/log")" = "plugin marketplace update claude-session-share --json CLAUDECODE=" ] || fail "1 行目: $(sed -n 1p "$T/log")"
[ "$(sed -n 2p "$T/log")" = "plugin update session-share@claude-session-share --scope user --json CLAUDECODE=" ] || fail "2 行目: $(sed -n 2p "$T/log")"

# 更新済みで、まだ反映していない (installed_plugins.json は新しい版、動いているのは古い版)
sed -i.bak 's/"version": "'"$CUR"'"/"version": "9.9.9"/' "$T/home/.claude/plugins/installed_plugins.json"
J="$(dev env CCSHARE_CLAUDE="$T/claude" "$PY" "$S" update --check --json)"; echo "$J"
echo "$J" | grep -F '"installed_version": "9.9.9"' >/dev/null || fail "更新済みの版"
echo "$J" | grep -F '"update": false' >/dev/null || fail "更新済みなのに更新ありになった"
mv "$T/home/.claude/plugins/installed_plugins.json.bak" "$T/home/.claude/plugins/installed_plugins.json"

# claude が失敗したら、理由と手で更新する方法を出す
rm -f "$T/log"
if dev env CCSHARE_CLAUDE="$T/claude" FAKE_FAIL=1 "$PY" "$S" update > "$T/out.txt" 2>&1; then fail "失敗したのに成功扱い"; fi
cat "$T/out.txt"
grep -F "network unreachable" "$T/out.txt" >/dev/null || fail "失敗の理由が出ない"
grep -F "claude plugin update session-share@claude-session-share" "$T/out.txt" >/dev/null || fail "手順が出ない"

# claude コマンドが見つからない
J="$(dev env PATH=/nonexistent "$PY" "$S" update --check --json)"; echo "$J"
echo "$J" | grep -F '"claude": false' >/dev/null || fail "claude が無いことを返さない"
if dev env PATH=/nonexistent "$PY" "$S" update > "$T/out.txt" 2>&1; then fail "claude が無いのに成功扱い"; fi
cat "$T/out.txt"
grep -F "claude コマンドが見つからない" "$T/out.txt" >/dev/null || fail "claude が無い案内"
grep -F "claude plugin marketplace update claude-session-share" "$T/out.txt" >/dev/null || fail "手順が出ない"

# 確かめられない (オフライン): ほかの機能を止めないよう、--check は失敗せずに error を返す
cat > "$T/home/.claude/plugins/known_marketplaces.json" <<JSON
{"claude-session-share": {"source": {"source": "git", "url": "https://127.0.0.1:9/none.git"}, "installLocation": "$T/nowhere"}}
JSON
J="$(dev env CCSHARE_CLAUDE="$T/claude" "$PY" "$S" update --check --force --json)"; echo "$J"
echo "$J" | grep -F '"error": "新しい版を確かめられませんでした' >/dev/null || fail "確かめられないときの error"

# マーケットプレイスから入れていない (--plugin-dir など)
rm "$T/home/.claude/plugins/installed_plugins.json"
J="$(dev env CCSHARE_CLAUDE="$T/claude" "$PY" "$S" update --check --json)"; echo "$J"
echo "$J" | grep -F '"installed": false' >/dev/null || fail "入れていないことを返さない"
echo "OK: update"
