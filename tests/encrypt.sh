#!/usr/bin/env bash
# 共有先の暗号化の通しテスト: 暗号化をオンにする・鍵の受け渡し・暗号化したままの同期・同時の更新・
# 古い版のデバイス・平文の履歴の作り直し・暗号化をやめる・クラウドドライブ (フォルダ) の共有先
# 必要: python3 -m pip install cryptography
set -euo pipefail
S="$(cd "$(dirname "$0")/../plugins/session-share/scripts" && pwd)/ccshare.py"
T="$(cd "$(mktemp -d)" && pwd -P)"; trap 'rm -rf "$T"' EXIT
dev() { local n=$1; shift
  CCSHARE_HOME_OVERRIDE="$T/$n/home" CLAUDE_CONFIG_DIR="$T/$n/home/.claude" CCSHARE_DIR="$T/$n/home/.ccshare" \
  CCSHARE_DESKTOP_DIR="$T/no-desktop" CCSHARE_PART_LIMIT=4000 \
  GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@t GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@t "$@"; }
enc() { python3 -c "import re,sys;print(re.sub(r'[^A-Za-z0-9]','-',sys.argv[1]))" "$1"; }
fail() { echo "FAIL: $*"; exit 1; }
conv() { # デバイス フォルダ 会話ID 内容
  local d="$T/$1/home/.claude/projects/$(enc "$2")"; mkdir -p "$d"
  echo '{"type":"user","cwd":"'"$2"'","sessionId":"'$3'","message":{"role":"user","content":"'"$4"'"},"timestamp":"2026-12-01T10:00:00Z"}' >> "$d/$3.jsonl"
}
# 共有先 (bare リポジトリの全オブジェクト・作業ツリー) に平文が無いこと
noplain() { local where=$1; shift
  for w in "$@"; do
    if [ -d "$where/objects" ]; then
      git -C "$where" gc -q --prune=now
      git -C "$where" cat-file --batch-all-objects --batch | LC_ALL=C grep -a -F -- "$w" >/dev/null && fail "共有先 ($where) に平文 '$w' が残っている"
    else
      LC_ALL=C grep -r -a -F --exclude-dir=.git -- "$w" "$where" >/dev/null && fail "共有先 ($where) に平文 '$w' が残っている"
    fi
  done
  return 0
}
git init -q --bare "$T/remote.git"
git init -q "$T/origin" && (cd "$T/origin" && echo hi > a.txt && git add a.txt && git -c user.name=t -c user.email=t@t commit -qm i)
PA="$T/A/home/Git/app"; PB="$T/B/home/Git/app"; PC="$T/C/home/Git/app"
for d in "$PA" "$PB" "$PC"; do git clone -q "$T/origin" "$d"; git -C "$d" remote set-url origin git@example.com:me/secret-app.git; done
DA="$T/A/home/.claude/projects/$(enc "$PA")"; DB="$T/B/home/.claude/projects/$(enc "$PB")"
mkdir -p "$T/A/home/.claude" "$T/B/home/.claude" "$T/C/home/.claude"
echo '{"theme":"dark-secret-theme"}' > "$T/A/home/.claude/settings.json"
conv A "$PA" s1 "hello confidential-alpha"
# 分割される大きさの会話 (CCSHARE_PART_LIMIT=4000)
for i in $(seq 1 40); do conv A "$PA" big "line $i of the long confidential-bravo talk"; done
mkdir -p "$DA/memory"; echo "# memo confidential-charlie" > "$DA/memory/MEMORY.md"

dev A python3 "$S" init --remote "$T/remote.git" --device devA >/dev/null
(cd "$PA" && dev A python3 "$S" push) >/dev/null

echo "== A: 暗号化をオンにする"
OUT=$(dev A python3 "$S" encrypt on)
echo "$OUT"
echo "$OUT" | grep -F "共有先を暗号化しました" >/dev/null || fail "暗号化の結果"
echo "$OUT" | grep -F "ccsk1-" >/dev/null && fail "端末でないのに鍵の文字列を表示した"
echo "$OUT" | grep -F "過去の履歴には、暗号化する前の平文" >/dev/null || fail "平文の履歴の注意がない"
KEYFILE="$T/A/home/.ccshare/encryption-key.txt"
test -f "$KEYFILE" || fail "鍵が保存されていない"
[ "$(uname)" = Linux ] && [ "$(stat -c %a "$KEYFILE")" = 600 ] || [ "$(uname)" != Linux ] || fail "鍵の権限が 600 でない"
STORE="$T/A/home/.ccshare/store"
git -C "$STORE" ls-files | grep -v -E '^(encrypted/[0-9a-f]{2}/[0-9a-f]{40}\.bin|ccshare\.json|config|projects|\.gitattributes)$' && fail "暗号文以外のファイルが共有先にある"
test -f "$STORE/projects" && test -f "$STORE/config" || fail "古い版が書き込めないようにするファイルがない"
grep -F "key_id" "$STORE/ccshare.json" >/dev/null || fail "暗号化の印がない"
git -C "$STORE" log -1 --format=%s | grep -F devA && fail "コミットにデバイス名が残っている"
# 作業ツリーには平文が無い (履歴にはまだある)
for w in confidential-alpha confidential-bravo confidential-charlie dark-secret-theme secret-app "$PA"; do
  LC_ALL=C grep -r -a -F --exclude-dir=.git -- "$w" "$STORE" >/dev/null && fail "共有先の作業ツリーに '$w' がある"
done
git -C "$T/remote.git" cat-file --batch-all-objects --batch | LC_ALL=C grep -a -F confidential-alpha >/dev/null || fail "(前提) 履歴には平文が残っているはず"

echo "== 鍵のない B は同期できない / 取り込むと同期できる"
OUT=$(dev B python3 "$S" setup "file://$T/remote.git" --device devB --no-auto 2>&1)
echo "$OUT" | grep -F "鍵がありません" >/dev/null || fail "鍵のない B への案内: $OUT"
test ! -e "$DB/s1.jsonl" || fail "鍵なしで取り込めてしまった"
OUT=$( (cd "$PB" && dev B python3 "$S" pull) 2>&1) && fail "鍵なしの pull が成功した"
echo "$OUT" | grep -F "encrypt import" >/dev/null || fail "鍵の取り込み方の案内がない"
# 間違った鍵は受け付けない
python3 -c "
import sys; sys.path.insert(0, '$(dirname "$S")'); import ccshare, os
print(ccshare.format_key(os.urandom(32)))" > "$T/wrong.txt"
OUT=$(dev B python3 "$S" encrypt import --file "$T/wrong.txt" 2>&1) && fail "違う鍵を取り込めてしまった"
echo "$OUT" | grep -F "違います" >/dev/null || fail "違う鍵のエラー: $OUT"
sed 's/ccsk1-\(.\)/ccsk1-x/' "$KEYFILE" > "$T/typo.txt"
OUT=$(dev B python3 "$S" encrypt import --file "$T/typo.txt" 2>&1) && fail "打ち間違えた鍵を取り込めてしまった"
# 鍵の受け渡し: A で書き出し (端末でなければ --file か --show)、B で標準入力から取り込む
dev A python3 "$S" encrypt key --file "$T/key.txt" >/dev/null
OUT=$(dev A python3 "$S" encrypt key); echo "$OUT" | grep -F "ccsk1-" >/dev/null && fail "端末でないのに encrypt key が鍵を表示した"
dev A python3 "$S" encrypt key --show | grep -E '^ccsk1-' >/dev/null || fail "--show で鍵が出ない"
dev B python3 "$S" encrypt import --file - < "$T/key.txt" | grep -F "復号できました" >/dev/null || fail "鍵の取り込み"
(cd "$PB" && dev B python3 "$S" pull) >/dev/null
grep -F confidential-alpha "$DB/s1.jsonl" >/dev/null || fail "暗号化した共有先から取り込めない"
[ "$(wc -l < "$DB/big.jsonl")" -eq 40 ] || fail "分割した会話が復元されない"
grep -F '"cwd":"'"$PB"'"' "$DB/s1.jsonl" >/dev/null || fail "パスが B のものになっていない"
grep -F "confidential-charlie" "$DB/memory/MEMORY.md" >/dev/null || fail "メモリが取り込まれない"
grep -F "dark-secret-theme" "$T/B/home/.claude/settings.json" >/dev/null || fail "設定が取り込まれない"
dev B python3 "$S" status | grep -F "暗号化:   オン" >/dev/null || fail "status に暗号化の表示がない"

echo "== 暗号化したまま往復する"
conv B "$PB" s1 "reply from B confidential-delta"
conv B "$PB" b1 "new on B"
(cd "$PB" && dev B python3 "$S" push) >/dev/null
(cd "$PA" && dev A python3 "$S" pull) >/dev/null
grep -F confidential-delta "$DA/s1.jsonl" >/dev/null || fail "B の続きが A に来ない"
test -f "$DA/b1.jsonl" || fail "B の新しい会話が A に来ない"

echo "== 同時の更新: 別々の会話はどちらも残る / 同じ会話は分岐として両方残る"
conv A "$PA" a2 "A only"; conv B "$PB" b2 "B only"
conv A "$PA" s1 "A concurrent confidential-echo"; conv B "$PB" s1 "B concurrent confidential-foxtrot"
(cd "$PA" && dev A python3 "$S" push) >/dev/null
(cd "$PB" && dev B python3 "$S" push) > "$T/o.txt" 2>&1 || { cat "$T/o.txt"; fail "B の push"; }
(cd "$PB" && dev B python3 "$S" pull) > "$T/o.txt" 2>&1; cat "$T/o.txt"
test -f "$DB/a2.jsonl" || fail "A の別の会話が B に来ない"
grep -F confidential-foxtrot "$DB/s1.jsonl" >/dev/null || fail "B の手元の続きが消えた"
grep -l -F confidential-echo "$DB"/*.jsonl >/dev/null || fail "A の続きが B に (分岐として) 来ない"
(cd "$PB" && dev B python3 "$S" push) >/dev/null
(cd "$PA" && dev A python3 "$S" pull) >/dev/null
test -f "$DA/b2.jsonl" || fail "B の別の会話が A に来ない"
grep -l -F confidential-foxtrot "$DA"/*.jsonl >/dev/null || fail "B の続きが A に来ない"
grep -l -F confidential-echo "$DA"/*.jsonl >/dev/null || fail "A の続きが消えた"
# push の途中で相手が先に送った (push が拒否されて取り込み直す) 場合も、両方の会話が残る
conv A "$PA" a3 "A three"; (cd "$PA" && dev A python3 "$S" push --no-settings) >/dev/null
conv B "$PB" b3 "B three"
(cd "$PB" && dev B python3 "$S" push --no-settings) >/dev/null
git -C "$T/B/home/.ccshare/store" status --porcelain | grep . && fail "B のストアに未コミットのものがある"
git -C "$T/B/home/.ccshare/store" log -1 --format=%H > "$T/b.txt"
[ "$(git -C "$T/remote.git" rev-parse HEAD)" = "$(cat "$T/b.txt")" ] || fail "B の push が共有先に届いていない"
(cd "$PA" && dev A python3 "$S" pull --no-settings) >/dev/null
test -f "$DA/b3.jsonl" || fail "取り込み直したあとの B の会話が A に来ない"
(cd "$PB" && dev B python3 "$S" pull --no-settings) >/dev/null
test -f "$DB/a3.jsonl" || fail "A の会話が B に来ない (取り込み直し)"

echo "== 古い版のデバイスは共有先に平文を書き込めない"
OLD="$T/old/ccshare.py"; mkdir -p "$T/old"
git -C "$(dirname "$S")" show ea7e782:./ccshare.py > "$OLD" 2>/dev/null || git -C "$(dirname "$S")" show origin/main:./ccshare.py > "$OLD"
grep -q "def store_encryption" "$OLD" && fail "(前提) 古い版を取り出せていない"
conv C "$PC" c1 "from old device confidential-golf"
dev C python3 "$OLD" init --remote "$T/remote.git" --device devC >/dev/null 2>&1 || true
OUT=$( (cd "$PC" && dev C python3 "$OLD" push) 2>&1) && fail "古い版の push が成功した"
echo "$OUT" | grep -E "Errno|exists|directory" >/dev/null || fail "古い版が想定と違う理由で止まった: $OUT"
(cd "$PC" && dev C python3 "$OLD" push --no-settings >/dev/null 2>&1) && fail "古い版の push (設定なし) が成功した"
echo '{"cwd":"'"$PC"'"}' | dev C python3 "$OLD" hook end >/dev/null 2>&1 || true
noplain "$T/remote.git" confidential-golf

echo "== 平文の履歴を作り直す"
OUT=$(dev A python3 "$S" encrypt on --squash); echo "$OUT"
echo "$OUT" | grep -F "履歴を作り直しました" >/dev/null || fail "履歴の作り直し"
noplain "$T/remote.git" confidential-alpha confidential-bravo confidential-charlie confidential-delta confidential-echo \
  dark-secret-theme secret-app devA devB "$PA" "$PB"
[ "$(git -C "$T/remote.git" rev-list --all | wc -l)" -eq 1 ] || fail "履歴が 1 つにまとまっていない"
conv B "$PB" b4 "after squash"
(cd "$PB" && dev B python3 "$S" push --no-settings) > "$T/o.txt" 2>&1; cat "$T/o.txt"
(cd "$PA" && dev A python3 "$S" pull --no-settings) >/dev/null
test -f "$DA/b4.jsonl" || fail "履歴の作り直しのあとに B が合わせられない"
noplain "$T/remote.git" confidential-alpha devB

echo "== 暗号化をやめる"
dev A python3 "$S" encrypt off >/dev/null
test -d "$STORE/projects" && test ! -e "$STORE/encrypted" || fail "平文に戻っていない"
grep -r -F confidential-alpha "$STORE/projects" >/dev/null || fail "平文に戻した中身がない"
conv B "$PB" b5 "after decrypt"
(cd "$PB" && dev B python3 "$S" push --no-settings) >/dev/null
test ! -e "$T/B/home/.ccshare/plain" || fail "B の平文のコピーが残っている"
test -f "$T/B/home/.ccshare/store/projects/$(ls "$STORE/projects")/sessions/b5.jsonl" || fail "B が平文で送らない"
(cd "$PA" && dev A python3 "$S" pull --no-settings) >/dev/null
test -f "$DA/b5.jsonl" || fail "平文に戻したあとの同期"

echo "== クラウドドライブ (フォルダ) の共有先"
DRIVE="$T/drive/claude-sessions"; mkdir -p "$DRIVE"
PE="$T/E/home/Git/app"; PF="$T/F/home/Git/app"
for d in "$PE" "$PF"; do git clone -q "$T/origin" "$d"; git -C "$d" remote set-url origin git@example.com:me/secret-app.git; done
DE="$T/E/home/.claude/projects/$(enc "$PE")"; DF="$T/F/home/.claude/projects/$(enc "$PF")"
mkdir -p "$T/E/home/.claude" "$T/F/home/.claude"
conv E "$PE" e1 "drive confidential-hotel"
dev E python3 "$S" init --backend folder --store "$DRIVE" --device devE >/dev/null
(cd "$PE" && dev E python3 "$S" push) >/dev/null
dev E python3 "$S" encrypt on | grep -F "ごみ箱" >/dev/null || fail "クラウドドライブの注意がない"
noplain "$DRIVE" confidential-hotel secret-app devE
dev F python3 "$S" init --backend folder --store "$DRIVE" --device devF >/dev/null
dev E python3 "$S" encrypt key --show | dev F python3 "$S" encrypt import >/dev/null
(cd "$PF" && dev F python3 "$S" link >/dev/null && dev F python3 "$S" pull) >/dev/null
grep -F confidential-hotel "$DF/e1.jsonl" >/dev/null || fail "フォルダの共有先から取り込めない"
# ドライブが作った競合コピー (両方で更新) は、別の会話として取り込む
conv E "$PE" e1 "E side"; (cd "$PE" && dev E python3 "$S" push --no-settings) >/dev/null
F1=$(cd "$DRIVE/encrypted" && python3 -c "
import sys; sys.path.insert(0, '$(dirname "$S")'); import ccshare
from pathlib import Path
k = ccshare.EncKeys(ccshare.parse_key(open('$T/E/home/.ccshare/encryption-key.txt').read()))
for f in Path('.').rglob('*.bin'):
    rel, data = k.decrypt(f.read_bytes())
    if rel.endswith('/sessions/e1.jsonl'):
        print(f); break")
cp "$DRIVE/encrypted/$F1" "$T/e1-E.bin"
python3 -c "
import sys; sys.path.insert(0, '$(dirname "$S")'); import ccshare
k = ccshare.EncKeys(ccshare.parse_key(open('$T/E/home/.ccshare/encryption-key.txt').read()))
rel, data = k.decrypt(open('$T/e1-E.bin','rb').read())
data = data.replace(b'E side', b'other side confidential-india')
open('$DRIVE/encrypted/${F1%.bin} (1).bin','wb').write(k.encrypt(rel, data))"
(cd "$PF" && dev F python3 "$S" pull --no-settings) > "$T/o.txt"; cat "$T/o.txt"
grep -F "E side" "$DF/e1.jsonl" >/dev/null || fail "ドライブの共有先の更新"
grep -l -F confidential-india "$DF"/*.jsonl >/dev/null || fail "ドライブの競合コピーが取り込まれない"
# 同期の途中で欠けた暗号文は、壊さずに次の機会に回す
mkdir -p "$DRIVE/encrypted/ff"; printf 'CCSE\001broken' > "$DRIVE/encrypted/ff/$(printf 'f%.0s' $(seq 40)).bin"
(cd "$PF" && dev F python3 "$S" pull --no-settings) 2>&1 | grep -F "復号できませんでした" >/dev/null || fail "欠けた暗号文の注意がない"
echo "OK: encrypt"
