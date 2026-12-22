#!/usr/bin/env bash
# 取り込んだセッションをデスクトップアプリで開く (ccshare open → claude --desktop --resume) のテスト。
# 本物の claude の代わりに、端末が付いているか・引数・作業フォルダを記録する偽物を使う
set -euo pipefail
S="$(cd "$(dirname "$0")/../plugins/session-share/scripts" && pwd)/ccshare.py"
T="$(cd "$(mktemp -d)" && pwd -P)"; trap 'rm -rf "$T"' EXIT
fail() { echo "FAIL: $*"; exit 1; }
enc() { python3 -c "import re,sys;print(re.sub(r'[^A-Za-z0-9]','-',sys.argv[1]))" "$1"; }
dev() { CCSHARE_HOME_OVERRIDE="$T/home" CLAUDE_CONFIG_DIR="$T/home/.claude" CCSHARE_DIR="$T/home/.ccshare" "$@"; }
P="$T/home/work/demo"; mkdir -p "$P"
D="$T/home/.claude/projects/$(enc "$P")"; mkdir -p "$D"
SID=4f1c2d3e-0000-4000-8000-000000000001
echo '{"type":"user","cwd":"'"$P"'","sessionId":"'$SID'","message":{"role":"user","content":"見積書を直す"},"timestamp":"2026-12-01T10:00:00Z"}' > "$D/$SID.jsonl"
echo '{"type":"ai-title","sessionId":"'$SID'","aiTitle":"見積書の改修"}' >> "$D/$SID.jsonl"

cat > "$T/claude" <<'SH'
#!/usr/bin/env bash
if [ -t 1 ]; then TTY=tty; else TTY=notty; fi
{ echo "$TTY"; pwd -P; echo "$*"; echo "CLAUDECODE=${CLAUDECODE:-}"; } > "$FAKE_LOG"
[ -t 1 ] || { echo "--desktop opens the Claude Desktop app and can't run non-interactively" >&2; exit 1; }
echo "Opening session $3 in Claude Desktop"
exit "${FAKE_EXIT:-0}"
SH
chmod +x "$T/claude"
export FAKE_LOG="$T/log"

# ID の先頭の数文字で開く。出力はパイプでも、claude には端末が付く
dev env CCSHARE_CLAUDE="$T/claude" CLAUDECODE=1 python3 "$S" open 4f1c > "$T/out.txt" || { cat "$T/out.txt"; fail "open が失敗した"; }
cat "$T/out.txt"
grep -F "デスクトップアプリで開きます: 見積書の改修 (4f1c2d3e)" "$T/out.txt" >/dev/null || fail "開く表示"
grep -F "Opening session $SID in Claude Desktop" "$T/out.txt" >/dev/null || fail "claude の出力が出ない"
[ "$(sed -n 1p "$T/log")" = tty ] || fail "claude に端末が付いていない"
[ "$(sed -n 2p "$T/log")" = "$P" ] || fail "セッションの作業フォルダで実行していない: $(sed -n 2p "$T/log")"
[ "$(sed -n 3p "$T/log")" = "--desktop --resume $SID" ] || fail "引数: $(sed -n 3p "$T/log")"
[ "$(sed -n 4p "$T/log")" = "CLAUDECODE=" ] || fail "親の Claude Code の印が残っている"

# 省略時は、この作業フォルダで最後に更新したセッション
rm -f "$T/log"
(cd "$P" && dev env CCSHARE_CLAUDE="$T/claude" python3 "$S" open >/dev/null) || fail "省略時に開けない"
[ "$(sed -n 3p "$T/log")" = "--desktop --resume $SID" ] || fail "省略時の引数"

# 手で実行するコマンド
dev python3 "$S" open "$SID" --print-command | grep -F "claude --desktop --resume $SID" >/dev/null || fail "--print-command"

# claude が失敗したら、理由と手で開く方法を出して失敗する
if dev env CCSHARE_CLAUDE="$T/claude" FAKE_EXIT=1 python3 "$S" open "$SID" > "$T/out.txt" 2>&1; then fail "失敗が伝わらない"; fi
cat "$T/out.txt"
grep -F "デスクトップアプリで開けませんでした (終了コード 1)" "$T/out.txt" >/dev/null || fail "失敗の表示"
grep -F "/resume" "$T/out.txt" >/dev/null || fail "/resume の案内が無い"

# このデバイスに無いセッション
if dev env CCSHARE_CLAUDE="$T/claude" python3 "$S" open ffff > "$T/out.txt" 2>&1; then fail "無いセッションで成功した"; fi
grep -F "このデバイスにありません" "$T/out.txt" >/dev/null || fail "無いセッションの表示"
echo "open: OK"
