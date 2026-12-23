#!/usr/bin/env python3
"""ccshare: Claude Code のセッション履歴と設定を、デバイス・OS をまたいで共有する。

標準ライブラリのみ (Python 3.8+)。Windows / macOS / Linux 共通。

ストア (共有先) の構成:
    <store>/
      .gitattributes            改行変換を無効化 (* -text)
      config/                   ~/.claude の共有対象 (settings.json, CLAUDE.md, agents/ ...)
      config/settings.<os>.json OS ごとの上書き (任意, 手で作る)
      projects/<key>/project.json
      projects/<key>/manifest.json         最後に push したデバイスのファイル一覧とハッシュ
      projects/<key>/sessions/<id>.jsonl   パスをプレースホルダ化したセッション履歴
      projects/<key>/sessions/<id>.jsonl.001, .002 ...
                                           40MB を超えるセッションは行単位で分割して置く
      projects/<key>/sessions/<id>/        サブエージェント等の付随ファイル
      projects/<key>/memory/               作業フォルダの自動メモリ
      projects/<key>/plans/                セッションで作ったプラン (プランモード) のファイル
      projects/<key>/file-history/<id>/    セッションの編集前スナップショット (チェックポイントの復元用, 任意)
      projects/<key>/mcp.json              この作業フォルダだけの MCP サーバ (local スコープ, 秘密情報は除く, 任意)
      mcp.json                             全作業フォルダ共通の MCP サーバ (user スコープ, 秘密情報は除く, 任意)
      ccshare.json                         全デバイス共通のオプション (秘密情報の扱い・除外・共有する項目)

暗号化したストア (encrypt on) では、上の中身を 1 ファイルずつ暗号化して encrypted/ に置き、平文は各デバイスの
~/.ccshare/plain に置く (詳しくは「暗号化」の節)。鍵は ~/.ccshare/encryption-key.txt (同期しない)。

ローカル設定 (同期しない): ~/.ccshare/config.json, ~/.ccshare/state.json
"""
import argparse
import base64
import datetime
import fnmatch
import hashlib
import hmac
import importlib
import json
import os
import platform
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import uuid
import zlib
from pathlib import Path

PH_PROJECT = "{{CCSHARE_PROJECT}}"
PH_HOME = "{{CCSHARE_HOME}}"
FORK_NS = uuid.UUID("6c2b8e8e-6f0a-4d38-9a43-5b8d3c1e7a10")
# GitHub は 50MB を超えるファイルで警告し、100MB を超えると push を拒否する
PART_LIMIT = int(os.environ.get("CCSHARE_PART_LIMIT") or 40 * 1024 * 1024)
HARD_LIMIT = int(os.environ.get("CCSHARE_HARD_LIMIT") or 95 * 1024 * 1024)

CONFIG_ITEMS = ["settings.json", "CLAUDE.md", "keybindings.json",
                "agents", "commands", "skills", "output-styles", "hooks"]
# 追加で共有できる (Claude Code が既定では作らない) もの。`ccshare.py items add <名前>` で有効化する
OPTIONAL_ITEMS = ["rules"]
# 単純なコピーではなく、セッションや作業フォルダに結び付けて共有するもの。値は既定でオンかどうか
#   plans:        プランモードで作ったプラン (~/.claude/plans/<slug>.md)。セッションと一緒に送る
#   file-history: 編集前のスナップショット (~/.claude/file-history/<セッションID>/)。別デバイスでもチェックポイントを戻せる
#   mcp:          ~/.claude.json の MCP サーバ設定 (user / local スコープ)。環境変数・ヘッダの値などの秘密は送らない
LINKED_ITEMS = {"plans": True, "file-history": False, "mcp": False}
# 認証情報や端末固有のデータなので共有しない
NEVER_ITEMS = [".credentials.json", "settings.local.json", "projects", "sessions", "session-env",
               "shell-snapshots", "statsig", "todos", "ide", "file-history", "backups", "plugins"]
# 環境固有なので比較しない (作業フォルダの .ccshareignore で追加できる)
DEFAULT_IGNORES = [".env", ".env.*", "*.local.*", ".claude/settings.local.json",
                   ".venv/", "venv/", "node_modules/", "__pycache__/", "*.pyc",
                   ".DS_Store", "Thumbs.db", "desktop.ini", ".idea/", ".vscode/"]


# ---------------------------------------------------------------- 基本情報

def os_name():
    s = platform.system().lower()
    return {"darwin": "mac", "windows": "windows"}.get(s, "linux" if s == "linux" else s)


def is_windows():
    return os_name() == "windows"


def home_dir():
    return Path(os.environ.get("CCSHARE_HOME_OVERRIDE") or Path.home())


def claude_dir():
    d = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(d) if d else home_dir() / ".claude"


def ccshare_dir():
    d = os.environ.get("CCSHARE_DIR")
    return Path(d) if d else home_dir() / ".ccshare"


def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_json(p, default):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save_json(p, data):
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, p)


def load_config():
    cfg = load_json(ccshare_dir() / "config.json", None)
    if not cfg:
        sys.exit("ccshare: 未初期化です。先に初期設定 (/session-sync:setup または `ccshare.py init`) を行ってください。")
    return cfg


def save_config(cfg):
    save_json(ccshare_dir() / "config.json", cfg)


def same_path(a, b):
    a, b = str(a).replace("\\", "/").rstrip("/"), str(b).replace("\\", "/").rstrip("/")
    return a.lower() == b.lower() if is_windows() else a == b


def under(child, root):
    c = str(child).replace("\\", "/").rstrip("/")
    r = str(root).replace("\\", "/").rstrip("/")
    if is_windows():
        c, r = c.lower(), r.lower()
    return c == r or c.startswith(r + "/")


def encode_project_dir(cwd):
    """Claude Code が ~/.claude/projects/ 以下に使うディレクトリ名 (英数字以外を - に置換)。"""
    return re.sub(r"[^A-Za-z0-9]", "-", str(cwd))


def run(cmd, cwd=None, check=True):
    # 認証の入力待ちで止まらないようにする (フックから呼ばれることもある)
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       env=dict(os.environ, GIT_TERMINAL_PROMPT="0"))
    if check and r.returncode != 0:
        raise RuntimeError("{} 失敗:\n{}{}".format(" ".join(cmd), r.stdout, r.stderr))
    return r


# ---------------------------------------------------------------- パスの置換

class PathMapper:
    """デバイス固有の絶対パスとプレースホルダを相互変換する。"""

    def __init__(self, project_root=None, home=None, windows=None, aliases=()):
        self.windows = is_windows() if windows is None else windows
        self.project = str(project_root) if project_root else None
        self.home = str(home or home_dir())
        groups = []
        if self.project:
            # aliases: シンボリックリンク経由など、同じ作業フォルダを指す別の表記 (macOS の /var と /private/var 等)
            groups.append(([self.project] + [str(a) for a in aliases], PH_PROJECT))
        groups.append(([self.home, os.path.realpath(self.home)], PH_HOME))
        self.out_patterns = []
        for reals, ph in groups:
            variants = set()
            for real in reals:
                variants |= {real, real.replace("\\", "/"), real.replace("/", "\\")}
            alts = "|".join(re.escape(v) for v in sorted(variants, key=len, reverse=True))
            flags = re.IGNORECASE if self.windows else 0
            # 直後がパス区切りか、パスに使われない文字であるときだけ置換 (/proj が /project2 に当たらないように)
            self.out_patterns.append((re.compile("(?:%s)(?=[/\\\\]|$|[^A-Za-z0-9._\\-])" % alts, flags), ph))

    def to_store(self, s):
        for pat, ph in self.out_patterns:
            s = pat.sub(lambda m, ph=ph: ph, s)
        return s

    def to_local(self, s):
        if "{{CCSHARE_" not in s:
            return s

        def repl(m):
            real = self.project if m.group(1) == PH_PROJECT else self.home
            tail = m.group(2) or ""
            if not self.windows:
                tail = tail.replace("\\", "/")  # Windows で書かれたパスの続きを / に直す
            return (real or m.group(1)) + tail
        return re.sub(r"(%s|%s)((?:[/\\][^\s\"'<>|*?`]*)?)" % (re.escape(PH_PROJECT), re.escape(PH_HOME)), repl, s)

    def walk(self, obj, fn, key=None):
        if isinstance(obj, str):
            v = fn(obj)
            if key == "cwd" and fn == self.to_local:
                v = v.replace("/", "\\") if self.windows else v.replace("\\", "/")
            return v
        if isinstance(obj, list):
            return [self.walk(x, fn) for x in obj]
        if isinstance(obj, dict):
            # キーがパスのこともある (file-history-snapshot の trackedFileBackups 等)
            return {(fn(k) if isinstance(k, str) and ("/" in k or "\\" in k or "{{CCSHARE_" in k) else k):
                    self.walk(v, fn, k) for k, v in obj.items()}
        return obj


def convert_jsonl(text, fn_obj):
    out = []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            out.append(json.dumps(fn_obj(json.loads(line)), ensure_ascii=False, separators=(",", ":")))
        except ValueError:
            out.append(line)  # 壊れた行はそのまま
    return "\n".join(out) + ("\n" if out else "")


def read_text(p):
    with open(p, encoding="utf-8", errors="surrogateescape", newline="") as f:
        return f.read()


def write_text(p, s):
    """書きかけのファイルをクラウドドライブ等に拾われないよう、一時ファイルに書いてから置き換える。
    中身が同じなら書かない (クラウドドライブで無駄なアップロードが起きないように)。"""
    write_bytes(p, s.encode("utf-8", "surrogateescape"))


def write_bytes(p, data):
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    try:
        if p.stat().st_size == len(data) and p.read_bytes() == data:
            return
    except OSError:
        pass
    tmp = p.with_name(".{}.ccshare-tmp".format(p.name))
    try:
        tmp.write_bytes(data)
        os.replace(str(tmp), str(p))
    except OSError:
        # Windows で相手のファイルが開かれていて置き換えられないときは、直接書く
        try:
            tmp.unlink()
        except OSError:
            pass
        p.write_bytes(data)


def sha(s):
    return hashlib.sha256(s.encode("utf-8", "surrogateescape")).hexdigest()


# ストア内のセッションファイル。p は論理パス (<id>.jsonl)。大きいものは <id>.jsonl.001 ... に分かれている

def part_files(p):
    p = Path(p)
    return sorted(f for f in p.parent.glob(p.name + ".*") if re.fullmatch(r"\.\d{3}", f.suffix))


def stored_exists(p):
    return Path(p).exists() or bool(part_files(p))


def read_stored(p):
    p = Path(p)
    return read_text(p) if p.exists() else "".join(read_text(f) for f in part_files(p))


def stored_size(p):
    p = Path(p)
    return sum(f.stat().st_size for f in ([p] if p.exists() else part_files(p)))


def remove_stored(p):
    p = Path(p)
    for f in ([p] if p.exists() else []) + part_files(p):
        f.unlink()


def write_stored(p, s):
    """PART_LIMIT を超えるセッションは行単位で分割する。セッションは追記されていくので、
    前の方の分割ファイルは中身が変わらず、git の履歴も増えない。"""
    p = Path(p)
    old = part_files(p)
    if len(s.encode("utf-8", "surrogateescape")) <= PART_LIMIT:
        for f in old:
            f.unlink()
        write_text(p, s)
        return
    if p.exists():
        p.unlink()
    chunks, cur, size = [], [], 0
    for line in s.splitlines(True):
        n = len(line.encode("utf-8", "surrogateescape"))
        if cur and size + n > PART_LIMIT:
            chunks.append("".join(cur))
            cur, size = [], 0
        cur.append(line)
        size += n
    if cur:
        chunks.append("".join(cur))
    keep = set()
    for i, c in enumerate(chunks, 1):
        f = p.with_name("{}.{:03d}".format(p.name, i))
        keep.add(f.name)
        write_text(f, c)
    for f in old:
        if f.name not in keep:
            f.unlink()


UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)


def conflict_base(stem):
    """クラウドドライブが作る競合コピーの名前なら、元のセッション ID を返す。
    例: "<id> (1)" (Google Drive), "<id> (Shota's conflicted copy ...)" (Dropbox), "<id>-DESKTOP-ABC" (OneDrive)"""
    m = UUID_RE.match(stem)
    if m:
        return m.group(0) if len(stem) > 36 else None
    if " (" in stem:
        return stem.split(" (", 1)[0]
    return None


def stored_sessions(d):
    """ストアの sessions/ にあるセッション: {id: 論理パス} (競合コピーは除く)"""
    d = Path(d)
    if not d.is_dir():
        return {}
    out = {f.stem: f for f in d.glob("*.jsonl") if not conflict_base(f.stem)}
    for f in d.glob("*.jsonl.001"):
        sid = f.name[: -len(".jsonl.001")]
        if not conflict_base(sid):
            out.setdefault(sid, f.with_name(f.name[:-4]))
    return out


def conflict_copies(d):
    """クラウドドライブの競合コピー: [(元のセッション ID, パス)]"""
    d = Path(d)
    if not d.is_dir():
        return []
    return sorted((conflict_base(f.stem), f) for f in d.glob("*.jsonl") if conflict_base(f.stem))


# ---------------------------------------------------------------- 秘密情報

SECRET_PATTERNS = [
    ("秘密鍵", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----")),
    ("Anthropic API キー", re.compile(r"sk-ant-[A-Za-z0-9_\-]{20,}")),
    ("OpenAI API キー", re.compile(r"sk-(?:proj-|svcacct-)?[A-Za-z0-9_\-]{32,}")),
    ("GitHub トークン", re.compile(r"(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,}")),
    ("GitLab トークン", re.compile(r"glpat-[A-Za-z0-9_\-]{20,}")),
    ("AWS アクセスキー", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("Google API キー", re.compile(r"AIza[0-9A-Za-z_\-]{35}")),
    ("Slack トークン", re.compile(r"xox[abposr]-[A-Za-z0-9\-]{10,}")),
    ("Stripe キー", re.compile(r"\b(?:sk|rk)_live_[A-Za-z0-9]{20,}")),
    ("session-sync の暗号化の鍵", re.compile(r"ccsk1-[a-z2-7]{5}(?:-[a-z2-7]{1,5}){6,}")),
    ("JWT", re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}")),
]
# KEY=値 / "password": "値" のような代入。値がコードらしいもの (関数呼び出しや変数参照) は除く
SECRET_ASSIGN = re.compile(
    r"(?i)((?:api[_-]?key|secret[_-]?key|client[_-]?secret|access[_-]?token|auth[_-]?token|password|passwd)"
    r"[\"']?\s*[:=]\s*[\"']?)([^\s\"'`,;(){}\[\]$<>]{12,})")
REDACTED = "[REDACTED:{}]"


class SecretFilter:
    """共有先に送る文字列から秘密情報を探す。mode: mask (伏せ字にする) / warn (警告のみ) / block (送らない)"""

    def __init__(self, mode="mask"):
        self.mode = mode if mode in ("mask", "warn", "block") else "mask"
        self.found = {}

    def __call__(self, s):
        if len(s) < 16:
            return s
        for kind, pat in SECRET_PATTERNS:
            if pat.search(s):
                self.found[kind] = self.found.get(kind, 0) + len(pat.findall(s))
                if self.mode == "mask":
                    s = pat.sub(REDACTED.format(kind), s)

        def assign(m):
            v = m.group(2)
            if v.startswith("[REDACTED") or not (re.search(r"\d", v) and re.search(r"[A-Za-z]", v)) \
                    or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)+", v):
                return m.group(0)  # 英字だけ・数字だけの値や process.env.X のような参照は秘密とみなさない
            self.found["パスワード等の代入"] = self.found.get("パスワード等の代入", 0) + 1
            return m.group(1) + REDACTED.format("secret") if self.mode == "mask" else m.group(0)
        return SECRET_ASSIGN.sub(assign, s)

    def summary(self):
        return ", ".join("{} {}件".format(k, v) for k, v in sorted(self.found.items()))


def secret_mode(cfg):
    return store_options(cfg).get("secrets", "mask")


def store_converter(mapper, filt, slim=None):
    """ローカル -> 共有先の変換 (容量の削減 + パスのプレースホルダ化 + 秘密情報の処理)。"""
    walk = lambda o: mapper.walk(o, lambda s: filt(mapper.to_store(s)))
    return (lambda o: walk(slim(o))) if slim else walk


# ---------------------------------------------------------------- 容量の削減 (共有先のコピーだけ)

SLIM_DEFAULTS = {"hooks": True, "images": False}
HOOK_KEEP = 500
CUT_MARK = "文字を省略]"
IMAGE_NOTE = "[ccshare: 画像を省略]"


def slim_options(cfg):
    return dict(SLIM_DEFAULTS, **store_options(cfg).get("slim", {}))


def cut(v, keep):
    if isinstance(v, str) and len(v) > keep and not v.endswith(CUT_MARK):
        return v[:keep] + "\n…[ccshare: {} {}".format(len(v) - keep, CUT_MARK)
    return v


def drop_image_data(o):
    """表示用の toolUseResult に入っている画像データ (セッション本文の画像と重複している) を空にする。"""
    if isinstance(o, list):
        return [drop_image_data(x) for x in o]
    if isinstance(o, dict):
        out = {}
        for k, v in o.items():
            if k in ("base64", "data") and isinstance(v, str) and len(v) > 1000:
                v = ""
            out[k] = drop_image_data(v)
        return out
    return o


def drop_images(o):
    """セッション本文の画像ブロックを、省略したことを示すテキストに置き換える。"""
    if isinstance(o, list):
        return [drop_images(x) for x in o]
    if isinstance(o, dict):
        if o.get("type") == "image" and isinstance(o.get("source"), dict) and o["source"].get("type") == "base64":
            return {"type": "text", "text": IMAGE_NOTE}
        return {k: drop_images(v) for k, v in o.items()}
    return o


def slimmer(cfg):
    """セッションの 1 行 (dict) を共有用に小さくする関数。--resume に要らないものだけを削る。"""
    opts = slim_options(cfg)

    def slim(o):
        if not isinstance(o, dict):
            return o
        if opts["hooks"]:
            a = o.get("attachment")
            # フックが標準出力に返したもの (入力をそのまま返すフックだとセッションの半分以上を占める)。
            # モデルに渡る additionalContext は content 側にあるので残す
            if o.get("type") == "attachment" and isinstance(a, dict) and \
                    str(a.get("type", "")).startswith(("hook", "async_hook")):
                o = dict(o, attachment=dict(a, **{k: cut(a[k], HOOK_KEEP) for k in ("stdout", "stderr", "command") if k in a}))
        if opts["images"]:
            if "toolUseResult" in o:
                o = dict(o, toolUseResult=drop_image_data(o["toolUseResult"]))
            if isinstance(o.get("message"), dict):
                o = dict(o, message=drop_images(o["message"]))
        return o
    return slim


# ---------------------------------------------------------------- ストア / バックエンド

def git_store(cfg):
    return cfg.get("backend", "git") == "git"


def store_has_remote(st):
    return bool(run(["git", "remote"], cwd=st, check=False).stdout.strip())


def store_fetch(cfg):
    st = repo_path(cfg)
    if git_store(cfg) and store_has_remote(st):
        if not run(["git", "ls-remote", "--heads", "origin"], cwd=st, check=False).stdout.strip():
            pass  # リモートが空 (最初の push 前)
        elif follow_squash(st):
            pass
        elif store_encryption(cfg) or remote_encrypted(st):
            enc_integrate(cfg, st, fetch=False)
        else:
            r = run(["git", "pull", "--rebase", "--autostash"], cwd=st, check=False)
            unmerged = run(["git", "diff", "--name-only", "--diff-filter=U"], cwd=st, check=False).stdout.strip()
            if unmerged or "CONFLICT" in r.stdout + r.stderr:
                # 競合したまま進むと、競合マーカー入りのファイルを push してしまう
                sys.exit("ccshare: ストアの git pull で競合しました。{} を確認してから再実行してください:\n{}".format(
                    st, unmerged or r.stderr.strip()))
            if r.returncode != 0:
                print("警告: ストアの git pull に失敗しました:\n" + r.stderr.strip())
    if store_encryption(cfg):
        decrypt_sync(cfg)
    elif plain_dir().exists():
        # 暗号化をやめた共有先: 前の平文のコピーは使わない (残すと、消したものを送り直してしまう)
        shutil.rmtree(str(plain_dir()), ignore_errors=True)
        try:
            plain_index_path().unlink()
        except OSError:
            pass


def remote_encrypted(st):
    """fetch した相手側の ccshare.json が暗号化を示しているか。"""
    run(["git", "fetch", "-q", "origin"], cwd=st, check=False)
    branch = run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=st, check=False).stdout.strip()
    ref = "origin/" + (branch if branch and branch != "HEAD" else remote_default_branch(st))
    try:
        return bool(json.loads((git_blob(st, ref, "ccshare.json") or b"{}").decode("utf-8")).get("encryption"))
    except ValueError:
        return False


def follow_squash(st):
    """別のデバイスが prune --squash で履歴を作り直していたら、手元のストアをそれに合わせる。
    ストアの中身は各デバイスの ~/.claude から作り直せるので、手元の未送信分は次の push で送り直される。"""
    run(["git", "fetch", "-q", "origin"], cwd=st, check=False)
    branch = run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=st).stdout.strip()
    remote = "origin/" + branch
    if run(["git", "rev-parse", "--verify", "-q", remote], cwd=st, check=False).returncode != 0:
        return False
    theirs = run(["git", "show", remote + ":ccshare.json"], cwd=st, check=False).stdout
    try:
        their_epoch = json.loads(theirs).get("history_epoch") if theirs else None
    except ValueError:
        their_epoch = None
    mine = load_json(st / "ccshare.json", {}).get("history_epoch")
    if their_epoch and their_epoch != mine and \
            run(["git", "merge-base", "--is-ancestor", "HEAD", remote], cwd=st, check=False).returncode != 0:
        run(["git", "reset", "-q", "--hard", remote], cwd=st)
        print("共有先の履歴が整理されていたので、手元のコピーを合わせました。")
        return True
    return False


def store_commit(cfg, message):
    st = repo_path(cfg)
    encrypted = store_encryption(cfg)
    if encrypted:
        encrypt_sync(cfg)
        write_blockers(st)
        message = "ccshare: sync"  # 暗号化しているときは、デバイス名などをコミットに残さない
    if not git_store(cfg):
        return
    # まだ送れていないコミットは 1 つにまとめ直す。push を拒否されたファイル
    # (大きすぎるセッションなど) が履歴に残ったままだと、何度やり直しても送れないため
    up = run(["git", "rev-parse", "--verify", "-q", "@{u}"], cwd=st, check=False).stdout.strip()
    if up and run(["git", "merge-base", "--is-ancestor", up, "HEAD"], cwd=st, check=False).returncode == 0:
        run(["git", "reset", "-q", "--soft", up], cwd=st)
    elif not up and store_has_remote(st) and \
            run(["git", "rev-parse", "--verify", "-q", "HEAD"], cwd=st, check=False).returncode == 0 and \
            not run(["git", "ls-remote", "--heads", "origin"], cwd=st, check=False).stdout.strip():
        run(["git", "update-ref", "-d", "HEAD"], cwd=st)  # 共有先が空: 最初のコミットから作り直す
    # ccshare が書くものだけをコミットする (tools/ など手で編集したものは巻き込まない)
    paths = [p for p in STORE_DATA if (st / p).exists() or run(["git", "ls-files", "--", p], cwd=st).stdout.strip()]
    if paths:
        run(["git", "add", "-A", "--"] + paths, cwd=st)
    staged = run(["git", "diff", "--cached", "--name-only", "-z", "--diff-filter=AM"], cwd=st).stdout.split("\0")
    for name in filter(None, staged):
        f = st / name
        if f.is_file() and f.stat().st_size > HARD_LIMIT:
            run(["git", "rm", "-q", "--cached", "--", name], cwd=st)
            print("警告: {} は {} あり、git サーバの上限を超えるので送りません。".format(name, human(f.stat().st_size)))
    if not run(["git", "diff", "--cached", "--name-only"], cwd=st).stdout.strip():
        return
    run(["git", "commit", "-q", "-m", message], cwd=st)
    if store_has_remote(st):
        errors = []
        for _ in range(2):
            r = run(["git", "push", "-q", "-u", "origin", "HEAD"], cwd=st, check=False)
            if r.returncode == 0:
                return
            errors.append(r.stderr.strip())
            if encrypted:
                enc_integrate(cfg, st)
                decrypt_sync(cfg, quiet=True)
                continue
            r = run(["git", "pull", "--rebase", "--autostash"], cwd=st, check=False)
            if r.returncode != 0:
                errors.append(r.stderr.strip())
                if (st / ".git" / "rebase-merge").exists() or (st / ".git" / "rebase-apply").exists():
                    # 途中で止まった rebase を残すと、次の pull / push もすべて失敗する
                    run(["git", "rebase", "--abort"], cwd=st, check=False)
                break
        print("警告: ストアの git push に失敗しました ({})。手元のストアには記録済みです。\n"
              "git の出力:\n{}".format(st, "\n".join(e for e in errors if e) or "(なし)"))


def device_id(cfg):
    return cfg["device"]


# ---------------------------------------------------------------- 暗号化 (任意)
#
# 共有先 (git リポジトリやクラウドドライブ) には暗号文だけを置き、平文は各デバイスの ~/.ccshare/plain に置く。
# ccshare のほかの処理は store_path() (暗号化しているときは ~/.ccshare/plain) だけを読み書きし、
# 共有先との出し入れ (store_fetch / store_commit) のところで、復号と暗号化をまとめて行う。
#
# 暗号化した共有先の構成:
#   ccshare.json           平文。暗号化の方式・鍵の指紋・履歴の世代 (history_epoch) だけ
#   encrypted/ab/<名前>.bin 1 ファイルずつ暗号化したもの。名前は元のパスの HMAC (元のパスは暗号文の中)
#   config, projects       古い版の ccshare が平文を書き込めないようにするための、ただのファイル
#
# 暗号: AES-256-GCM (Python の cryptography ライブラリ)。鍵は 32 バイトの乱数で、HKDF-SHA256 で
# 暗号化用・ファイル名用・指紋用の鍵を作る。中身は zlib で圧縮してから暗号化する。

ENC_DIR = "encrypted"
ENC_BLOCKERS = ("config", "projects")
ENC_MAGIC = b"CCSE\x01"
ENC_FORMAT = 1
KEY_PREFIX = "ccsk1-"
ENC_PART_LIMIT = int(os.environ.get("CCSHARE_ENC_PART_LIMIT") or 4 * 1024 * 1024)
BLOCKER_TEXT = ("This store is encrypted by session-share 0.17.0 or later (now named session-sync). Update the plugin on this device.\n"
                "この共有先は session-share 0.17.0 以降 (今の名前は session-sync) で暗号化されています。このデバイスのプラグインを更新してください。\n")
_enc_cache = {}


def repo_path(cfg):
    """共有先の手元コピー (git のリポジトリかクラウドドライブのフォルダ) そのもの。"""
    return Path(cfg["store"]).expanduser()


def plain_dir():
    return ccshare_dir() / "plain"


def plain_index_path():
    return ccshare_dir() / "plain-index.json"


def key_path():
    return ccshare_dir() / "encryption-key.txt"


def store_encryption(cfg):
    """共有先が暗号化されていれば、その情報 (ccshare.json の encryption) を返す。"""
    p = repo_path(cfg) / "ccshare.json"
    try:
        mt = p.stat().st_mtime_ns
    except OSError:
        return None
    hit = _enc_cache.get(str(p))
    if hit and hit[0] == mt:
        return hit[1]
    e = load_json(p, {}).get("encryption")
    e = e if isinstance(e, dict) else None
    _enc_cache[str(p)] = (mt, e)
    return e


def store_path(cfg):
    """ccshare が読み書きする共有先の中身 (平文)。暗号化しているときは、このデバイスの復号済みのコピー。"""
    if store_encryption(cfg):
        global PART_LIMIT
        enc_keys(cfg)  # 鍵が無ければここで止まる
        PART_LIMIT = min(PART_LIMIT, ENC_PART_LIMIT)  # 暗号文は git で差分圧縮できないので、細かく分けて送り直す量を減らす
        return plain_dir()
    return repo_path(cfg)


# --- ライブラリ

def pylib_dir():
    return ccshare_dir() / "pylib" / "py{}{}".format(*sys.version_info[:2])


def crypto_lib():
    """cryptography ライブラリ (無ければ None)。encrypt install で ~/.ccshare/pylib に入れたものも探す。"""
    for attempt in (0, 1):
        try:
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM
            from cryptography.hazmat.primitives.kdf.hkdf import HKDF
            from cryptography.hazmat.primitives import hashes
            return AESGCM, HKDF, hashes
        except ImportError:
            d = str(pylib_dir())
            if attempt or not Path(d).is_dir() or d in sys.path:
                return None
            sys.path.insert(0, d)
    return None


def install_hint():
    return ("暗号化に使うライブラリ cryptography がこのデバイスにありません。次のどちらかで入れてください:\n"
            "  /session-sync:encrypt install  (または ccshare.py encrypt install)\n"
            "  {} -m pip install --user cryptography".format("py -3" if is_windows() else "python3"))


def install_crypto():
    if crypto_lib():
        return True
    d = pylib_dir()
    print("暗号化に使うライブラリ cryptography を {} に入れます (pip)...".format(d))
    r = subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "--quiet",
                        "--upgrade", "--target", str(d), "cryptography"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        print((r.stderr or r.stdout).strip()[-1500:])
        print("入れられませんでした。" + ("pip が無い場合は `sudo apt install python3-cryptography` などでも入れられます。"
                                       if os_name() == "linux" else ""))
        return False
    importlib.invalidate_caches()
    if not crypto_lib():
        print("入れたライブラリを読み込めませんでした ({})。".format(d))
        return False
    print("入れました。")
    return True


# --- 鍵

def format_key(raw):
    s = base64.b32encode(raw + hashlib.sha256(raw).digest()[:2]).decode().rstrip("=").lower()
    return KEY_PREFIX + "-".join(s[i:i + 5] for i in range(0, len(s), 5))


def parse_key(text):
    """鍵の文字列 (ccsk1-xxxxx-...) を 32 バイトに戻す。打ち間違いは確認用の 2 バイトで見つける。"""
    t = re.sub(r"[\s\-]", "", (text or "").strip().lower())
    pre = KEY_PREFIX.replace("-", "")
    if not t.startswith(pre):
        raise ValueError("鍵は {} で始まる文字列です。".format(KEY_PREFIX))
    body = t[len(pre):].upper()
    try:
        data = base64.b32decode(body + "=" * (-len(body) % 8))
    except (ValueError, TypeError):
        raise ValueError("鍵に使えない文字が含まれています (a-z と 2-7 だけです)。")
    if len(data) != 34 or hashlib.sha256(data[:32]).digest()[:2] != data[32:]:
        raise ValueError("鍵が正しくありません (どこかの文字が違うか、足りません)。")
    return data[:32]


def load_key():
    try:
        return parse_key(key_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def save_key(raw):
    p = key_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(format_key(raw) + "\n")
    if not is_windows():
        os.chmod(tmp, 0o600)
    os.replace(tmp, p)


class EncKeys:
    def __init__(self, raw):
        lib = crypto_lib()
        if not lib:
            raise RuntimeError(install_hint())
        AESGCM, HKDF, hashes = lib

        def derive(info):
            return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=info).derive(raw)
        self.aead = AESGCM(derive(b"ccshare v1 file"))
        self.name_key = derive(b"ccshare v1 name")
        self.key_id = derive(b"ccshare v1 key id").hex()[:16]

    def name(self, rel):
        h = hmac.new(self.name_key, rel.encode("utf-8", "surrogateescape"), hashlib.sha256).hexdigest()[:40]
        return "{}/{}.bin".format(h[:2], h)

    def encrypt(self, rel, data):
        r = rel.encode("utf-8", "surrogateescape")
        payload = zlib.compress(struct.pack(">I", len(r)) + r + data, 6)
        nonce = os.urandom(12)
        return ENC_MAGIC + nonce + self.aead.encrypt(nonce, payload, ENC_MAGIC)

    def decrypt(self, blob):
        """(元のパス, 中身)。鍵が違う・壊れている・同期の途中で欠けているときは ValueError。"""
        if not blob.startswith(ENC_MAGIC) or len(blob) < len(ENC_MAGIC) + 12 + 16:
            raise ValueError("暗号文ではありません")
        n = len(ENC_MAGIC)
        try:
            payload = zlib.decompress(self.aead.decrypt(blob[n:n + 12], blob[n + 12:], ENC_MAGIC))
        except Exception:  # cryptography の InvalidTag など
            raise ValueError("復号できません (鍵が違うか、ファイルが壊れているか、同期の途中です)")
        size = struct.unpack(">I", payload[:4])[0]
        rel = payload[4:4 + size].decode("utf-8", "surrogateescape")
        return rel, payload[4 + size:]


_keys = {}


def enc_keys(cfg, enc=None):
    enc = enc or store_encryption(cfg)
    raw = load_key()
    if raw is None:
        raise RuntimeError("共有先は暗号化されていますが、このデバイスに鍵がありません。\n"
                           "暗号化をオンにしたデバイスで鍵を確かめ (/session-sync:encrypt key)、"
                           "このデバイスで取り込んでください (/session-sync:encrypt import)。")
    k = _keys.get(raw)
    if not k:
        k = _keys[raw] = EncKeys(raw)
    if enc and enc.get("key_id") and enc["key_id"] != k.key_id:
        raise RuntimeError("このデバイスの鍵 (指紋 {}) は、共有先の暗号化に使った鍵 (指紋 {}) と違います。\n"
                           "正しい鍵を取り込み直してください (/session-sync:encrypt import)。".format(k.key_id, enc["key_id"]))
    return k


# --- 平文のコピーと暗号文の出し入れ

def safe_rel(rel):
    parts = rel.split("/")
    return bool(rel) and not rel.startswith("/") and "\\" not in rel and ":" not in parts[0] and \
        all(p not in ("", ".", "..") for p in parts)


def conflict_rel(rel, tag):
    """クラウドドライブの競合コピーを、ccshare の競合コピーの名前 (<名前> (<印>).<拡張子>) にする。"""
    d, _s, name = rel.rpartition("/")
    stem, dot, ext = name.partition(".")
    return "{}{} (c{}){}{}".format(d + "/" if d else "", stem, tag, dot, ext)


def load_plain_index(cfg, keys):
    idx = load_json(plain_index_path(), {})
    if idx.get("repo") != str(repo_path(cfg).resolve()) or idx.get("key_id") != keys.key_id:
        # 共有先か鍵が変わった: 平文のコピーを作り直す (記録が無いのは暗号化をオンにした直後なので、そのまま使う)
        if idx and plain_dir().exists():
            shutil.rmtree(str(plain_dir()))
        idx = {"repo": str(repo_path(cfg).resolve()), "key_id": keys.key_id, "files": {}}
    idx.setdefault("files", {})
    return idx


def plain_files():
    d = plain_dir()
    if not d.is_dir():
        return {}
    out = {}
    for f in d.rglob("*"):
        if f.is_file() and not f.name.endswith((".ccshare-tmp", ".json.tmp")):
            out[f.relative_to(d).as_posix()] = f
    return out


def enc_files(cfg):
    d = repo_path(cfg) / ENC_DIR
    if not d.is_dir():
        return {}
    return {f.relative_to(d).as_posix(): f for f in d.rglob("*")
            if f.is_file() and not f.name.startswith(".") and not f.name.endswith(".ccshare-tmp")}


def file_sha(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def decrypt_sync(cfg, quiet=False):
    """共有先の暗号文 -> 平文のコピー。変わったものだけ復号する。戻り値: 復号できなかったファイルの数"""
    keys = enc_keys(cfg)
    idx = load_plain_index(cfg, keys)
    files = idx["files"]
    pd = plain_dir()
    bad = 0
    present = enc_files(cfg)
    for name, f in sorted(present.items()):
        stt = f.stat()
        e = files.get(name)
        if e and e.get("csize") == stt.st_size and e.get("cmtime") == stt.st_mtime_ns:
            continue
        blob = f.read_bytes()
        ch = hashlib.sha256(blob).hexdigest()
        if e and e.get("cipher") == ch:
            e.update(csize=stt.st_size, cmtime=stt.st_mtime_ns)
            continue
        try:
            rel, data = keys.decrypt(blob)
        except ValueError:
            bad += 1  # クラウドドライブで同期の途中など。次の同期でもう一度試す
            continue
        if not safe_rel(rel):
            bad += 1
            continue
        if keys.name(rel) != name:
            rel = conflict_rel(rel, hashlib.sha256(name.encode()).hexdigest()[:8])
        write_bytes(pd / rel, data)
        p = pd / rel
        files[name] = {"path": rel, "plain": hashlib.sha256(data).hexdigest(), "psize": p.stat().st_size,
                       "pmtime": p.stat().st_mtime_ns, "cipher": ch, "csize": stt.st_size, "cmtime": stt.st_mtime_ns}
    # 共有先から消えたもの (ほかのデバイスが消した) は、平文のコピーからも消す
    for name in [n for n in files if n not in present]:
        rel = files.pop(name).get("path")
        if rel and not any(e.get("path") == rel for e in files.values()):
            try:
                (pd / rel).unlink()
            except OSError:
                pass
    save_json(plain_index_path(), idx)
    if bad and not quiet:
        print("注意: 共有先の {} 個のファイルを復号できませんでした (同期の途中なら、次の同期で取り込みます)。".format(bad))
    return bad


def encrypt_sync(cfg):
    """平文のコピー -> 共有先の暗号文。変わったものだけ暗号化し、平文のコピーで消したものは共有先からも消す。"""
    keys = enc_keys(cfg)
    idx = load_plain_index(cfg, keys)
    files = idx["files"]
    by_path = {e["path"]: n for n, e in files.items() if e.get("path")}
    ed = repo_path(cfg) / ENC_DIR
    keep = set()
    for rel, p in sorted(plain_files().items()):
        name = by_path.get(rel) or keys.name(rel)
        keep.add(name)
        e = files.get(name)
        stt = p.stat()
        if e and e.get("psize") == stt.st_size and e.get("pmtime") == stt.st_mtime_ns and (ed / name).exists():
            continue
        h = file_sha(p)
        if e and e.get("plain") == h and (ed / name).exists():
            e.update(psize=stt.st_size, pmtime=stt.st_mtime_ns)
            continue
        blob = keys.encrypt(rel, p.read_bytes())
        write_bytes(ed / name, blob)
        cst = (ed / name).stat()
        files[name] = {"path": rel, "plain": h, "psize": stt.st_size, "pmtime": stt.st_mtime_ns,
                       "cipher": hashlib.sha256(blob).hexdigest(), "csize": cst.st_size, "cmtime": cst.st_mtime_ns}
    for name in [n for n in files if n not in keep]:
        files.pop(name)
        try:
            (ed / name).unlink()
        except OSError:
            pass
    save_json(plain_index_path(), idx)
    # 履歴の世代 (prune --squash) は、ほかのデバイスが鍵なしで読めるよう平文の ccshare.json にも書く
    outer = load_json(repo_path(cfg) / "ccshare.json", {})
    epoch = load_json(plain_dir() / "ccshare.json", {}).get("history_epoch")
    if epoch and outer.get("history_epoch") != epoch:
        outer["history_epoch"] = epoch
        save_json(repo_path(cfg) / "ccshare.json", outer)


def write_blockers(st):
    for n in ENC_BLOCKERS:
        p = st / n
        if p.is_dir():
            shutil.rmtree(str(p))
        write_text(p, BLOCKER_TEXT)


def forget_base(rel):
    """共有先の rel を相手側の版にしたとき、前回の同期の記録を消す。次の pull で「両方で変わった」とみなされ、
    手元の版を残したまま相手側の版を別セッション (メモリなどは .from-other-device.) として取り込むので、どちらも失わない。"""
    m = re.match(r"^projects/([^/]+)/(sessions|memory|plans)/(.+)$", rel)
    if not m:
        return
    sk, kind, rest = m.groups()
    state = load_state()
    if kind == "sessions":
        sid = re.sub(r"\.jsonl(\.\d{3})?$", "", rest.split("/")[0])
        ns, item = state["sessions"], sid
    else:
        ns, item = state.get(kind, {}), rest
    changed = False
    for k in list(ns):
        if k.endswith("/" + item) and safe_key(k[: -len(item) - 1]) == sk:
            ns.pop(k)
            changed = True
    if changed:
        save_state(state)


def git_blob(st, rev, path):
    r = subprocess.run(["git", "show", "{}:{}".format(rev, path)], cwd=str(st), capture_output=True)
    return r.stdout if r.returncode == 0 else None


def name_status(st, a, b):
    out = run(["git", "diff", "--name-only", "--no-renames", "-z", a, b], cwd=st).stdout
    return set(filter(None, out.split("\0")))


def merge_text(keys, base, ours, theirs, rel):
    """3 つの版 (平文) を git merge-file でまとめる。まとめられなければ None。"""
    try:
        texts = [x.decode("utf-8") for x in (base, ours, theirs)]
    except UnicodeDecodeError:
        return None
    tmp = Path(tempfile.mkdtemp(prefix="merge-", dir=str(ccshare_dir())))
    try:
        names = []
        for n, t in zip(("ours", "base", "theirs"), (texts[1], texts[0], texts[2])):
            (tmp / n).write_bytes(t.encode("utf-8"))
            names.append(str(tmp / n))
        r = subprocess.run(["git", "merge-file", "-p", "-q"] + names, capture_output=True)
        if r.returncode != 0:
            return None
        if rel.endswith(".json"):
            json.loads(r.stdout.decode("utf-8"))
        return r.stdout
    except ValueError:
        return None
    finally:
        shutil.rmtree(str(tmp), ignore_errors=True)


def enc_integrate(cfg, st, fetch=True):
    """暗号化した共有先で、相手の変更を取り込む (git pull の代わり)。暗号文は git では混ぜられないので、
    両方で変わったファイルは復号して混ぜ、混ぜられなければ相手側の版にして、手元の版は次の pull で別に取り込む。"""
    if fetch:
        run(["git", "fetch", "-q", "origin"], cwd=st, check=False)
    branch = run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=st, check=False).stdout.strip()
    remote = "origin/" + (branch if branch and branch != "HEAD" else remote_default_branch(st))
    if run(["git", "rev-parse", "--verify", "-q", remote], cwd=st, check=False).returncode != 0:
        return
    head = run(["git", "rev-parse", "--verify", "-q", "HEAD"], cwd=st, check=False).stdout.strip()
    if not head:
        run(["git", "reset", "-q", "--hard", remote], cwd=st)
        run(["git", "branch", "-q", "--set-upstream-to=" + remote], cwd=st, check=False)
        return
    if run(["git", "merge-base", "--is-ancestor", remote, "HEAD"], cwd=st, check=False).returncode == 0:
        return  # 相手側に新しいものはない
    if run(["git", "merge-base", "--is-ancestor", "HEAD", remote], cwd=st, check=False).returncode == 0:
        run(["git", "reset", "-q", "--hard", remote], cwd=st)  # 早送り
        return
    base = run(["git", "merge-base", "HEAD", remote], cwd=st).stdout.strip()
    ours = name_status(st, base, head)
    theirs = name_status(st, base, remote)
    run(["git", "reset", "-q", "--hard", remote], cwd=st)
    keys = None
    kept = 0
    try:
        remote_enc = json.loads((git_blob(st, remote, "ccshare.json") or b"{}").decode("utf-8")).get("encryption")
    except ValueError:
        remote_enc = None
    for path in sorted(ours):
        if path.startswith(ENC_DIR + "/") and not remote_enc:
            # ほかのデバイスが暗号化をやめていた: 暗号文は戻さず、手元の ~/.claude から次の push で平文で送り直す
            mine = git_blob(st, head, path)
            try:
                keys = keys or enc_keys(cfg)
                forget_base(keys.decrypt(mine)[0]) if mine else None
            except (ValueError, RuntimeError):
                pass
            continue
        if not path.startswith(ENC_DIR + "/"):
            # 暗号化する前の平文の変更 (まだ送っていなかったもの)。手元の ~/.claude から次の push で送り直す
            if path.startswith("projects/"):
                forget_base(path)
            continue
        mine = git_blob(st, head, path)
        if path not in theirs:
            if mine is None:
                run(["git", "rm", "-q", "--ignore-unmatch", "--", path], cwd=st, check=False)
            else:
                write_bytes(st / path, mine)
            continue
        other = git_blob(st, remote, path)
        if mine is None or mine == other:
            continue  # 手元で消した / 同じ: 相手側のまま
        if other is None:
            write_bytes(st / path, mine)  # 相手側で消したが手元で書き換えた: 手元の版を残す
            continue
        keys = keys or enc_keys(cfg)
        try:
            rel, o = keys.decrypt(mine)
            _rel, t = keys.decrypt(other)
            bb = git_blob(st, base, path)
            b = keys.decrypt(bb)[1] if bb else b""
        except ValueError:
            continue
        merged = merge_text(keys, b, o, t, rel)
        if merged is not None:
            write_bytes(st / path, keys.encrypt(rel, merged))
        else:
            forget_base(rel)
            kept += 1
    run(["git", "add", "-A", "--", ENC_DIR], cwd=st, check=False)
    if run(["git", "diff", "--cached", "--name-only"], cwd=st).stdout.strip():
        run(["git", "commit", "-q", "-m", "ccshare: sync"], cwd=st)
    if kept:
        print("注意: {} 個のファイルがほかのデバイスでも同時に更新されていました。相手側の版を共有先に残し、"
              "手元の版は次の pull で別のセッション (またはファイル) として取り込みます。".format(kept))


# ---------------------------------------------------------------- 作業フォルダ

def git_remote_key(path):
    r = run(["git", "config", "--get", "remote.origin.url"], cwd=path, check=False)
    url = r.stdout.strip()
    if r.returncode != 0 or not url:
        return None
    return normalize_remote(url)


def normalize_remote(url):
    """同じリポジトリを指す URL を、SSH / HTTPS・ポート番号の違いによらず同じキーにする。
    例: git@git.example.com:me/app.git, ssh://git@git.example.com:2222/me/app,
        https://git.example.com/me/app.git -> git.example.com/me/app"""
    url = url.strip().rstrip("/")
    m = re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://(?:[^@/]+@)?([^/:]+)(?::\d+)?(/.*)?$", url)
    if m:
        host, path = m.group(1), m.group(2) or ""
    else:
        m = re.match(r"^(?:[^@/]+@)?([^/:]+):(.*)$", url)  # scp 形式 user@host:path
        if m and not re.match(r"^[A-Za-z]:[\\/]", url):
            host, path = m.group(1), m.group(2)
        else:
            host, path = "local", url.replace("\\", "/")  # ローカルパス (NAS のマウント等)
    path = re.sub(r"\.git$", "", path.rstrip("/"))
    path = re.sub(r"^/*~[^/]*/", "", path)  # ssh://host/~user/repo
    path = re.sub(r"/+", "/", path).strip("/")
    return "{}/{}".format(host, path).lower()


def safe_key(key):
    return re.sub(r"[^A-Za-z0-9._-]", "_", key)


def find_project(cfg, path=None):
    path = Path(path or os.getcwd()).resolve()
    for key, root in cfg.get("projects", {}).items():
        if under(path, root):
            return key, root
    return None, None


def default_project_key(path=None):
    """未リンクのディレクトリを登録するときに使うキー (git remote、無ければフォルダ名)。git の外なら None。"""
    path = Path(path or os.getcwd()).resolve()
    top = run(["git", "rev-parse", "--show-toplevel"], cwd=path, check=False).stdout.strip()
    if not top:
        return None
    return git_remote_key(top) or Path(top).resolve().name


def link_project(cfg, path, key=None, quiet=False):
    path = str(Path(path).resolve())
    key = key or git_remote_key(path) or Path(path).name
    cfg.setdefault("projects", {})[key] = path
    save_config(cfg)
    pj = store_path(cfg) / "projects" / safe_key(key) / "project.json"
    info = load_json(pj, {"key": key, "devices": {}})
    info["key"] = key
    info.setdefault("devices", {})[device_id(cfg)] = {"path": path, "os": os_name(), "home": str(home_dir().resolve())}
    save_json(pj, info)
    if not quiet:
        print("リンク: {} -> {}".format(key, path))
    return key


def auto_link(cfg, path=None):
    """カレントディレクトリが未リンクなら、git remote が一致するストア上の作業フォルダに自動でリンクする。"""
    key, root = find_project(cfg, path)
    if key:
        return (None, None) if project_excluded(cfg, key) else (key, root)
    path = Path(path or os.getcwd()).resolve()
    top = run(["git", "rev-parse", "--show-toplevel"], cwd=path, check=False).stdout.strip()
    if not top:
        return None, None
    rk = git_remote_key(top)
    if rk and not project_excluded(cfg, rk) and (store_path(cfg) / "projects" / safe_key(rk)).is_dir():
        link_project(cfg, top, rk)
        return rk, str(Path(top).resolve())
    return None, None


def target_projects(cfg, args):
    excluded = exclusions(cfg)[0]
    if getattr(args, "all", False):
        skipped = [k for k in cfg.get("projects", {}) if k in excluded]
        if skipped:
            print("同期から除外している作業フォルダ: {}".format(", ".join(skipped)))
        return [(k, r) for k, r in cfg.get("projects", {}).items() if k not in excluded]
    here, _r = find_project(cfg, getattr(args, "project", None))
    here = here or default_project_key(getattr(args, "project", None))
    if here in excluded:
        print("この作業フォルダ ({}) は同期から除外しています (戻すには include project)。".format(here))
        return []
    key, root = auto_link(cfg, getattr(args, "project", None))
    if not key and args.cmd == "push":
        # 初めて push する作業フォルダは自動で登録する
        path = Path(getattr(args, "project", None) or os.getcwd()).resolve()
        top = run(["git", "rev-parse", "--show-toplevel"], cwd=path, check=False).stdout.strip()
        if not top:
            print("git リポジトリの外なので、セッションは送らず設定だけを扱います (git 以外のフォルダは `link --key` で登録)。")
            return []
        root = str(Path(top).resolve())
        key = link_project(cfg, root)
    if not key and args.cmd == "pull":
        print("このディレクトリはリンクされていないので、設定だけを取り込みました。")
        return []
    if not key:
        sys.exit("ccshare: このディレクトリはリンクされていません。`ccshare.py link` を実行するか --all を使ってください。")
    return [(key, root)]


# ---------------------------------------------------------------- ファイル一致の確認

def load_ignores(root):
    pats = list(DEFAULT_IGNORES)
    f = Path(root) / ".ccshareignore"
    if f.exists():
        pats += [l.strip() for l in read_text(f).splitlines() if l.strip() and not l.startswith("#")]
    return pats


def ignored(rel, pats):
    parts = rel.split("/")
    for p in pats:
        if p.endswith("/"):
            if p.rstrip("/") in parts[:-1] or fnmatch.fnmatch(rel, p + "*"):
                return True
        elif fnmatch.fnmatch(rel, p) or fnmatch.fnmatch(parts[-1], p):
            return True
    return False


def file_digest(p):
    with open(p, "rb") as f:
        data = f.read()
    if b"\0" not in data[:8000]:
        data = data.replace(b"\r\n", b"\n")  # 改行コードの違いは無視
    return hashlib.sha256(data).hexdigest()


def build_manifest(root):
    root = Path(root)
    pats = load_ignores(root)
    r = run(["git", "ls-files", "-z", "-co", "--exclude-standard"], cwd=root, check=False)
    if r.returncode == 0:
        rels = [x for x in r.stdout.split("\0") if x]
        git = {
            "head": run(["git", "rev-parse", "HEAD"], cwd=root, check=False).stdout.strip(),
            "branch": run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=root, check=False).stdout.strip(),
            "dirty": bool(run(["git", "status", "--porcelain"], cwd=root, check=False).stdout.strip()),
        }
    else:
        rels = [str(p.relative_to(root)).replace("\\", "/") for p in root.rglob("*") if p.is_file()]
        git = None
    files = {}
    for rel in sorted(rels):
        p = root / rel
        if ignored(rel, pats) or not p.is_file():
            continue
        files[rel] = file_digest(p)
    return {"time": now(), "os": os_name(), "git": git, "files": files}


def compare_manifest(local, remote):
    lf, rf = local["files"], remote["files"]
    diff = {
        "modified": sorted(k for k in lf.keys() & rf.keys() if lf[k] != rf[k]),
        "missing": sorted(rf.keys() - lf.keys()),
        "extra": sorted(lf.keys() - rf.keys()),
    }
    lg, rg = local.get("git") or {}, remote.get("git") or {}
    diff["head"] = (lg.get("head"), rg.get("head")) if lg.get("head") != rg.get("head") else None
    return diff


def report_verify(key, root, st, limit=20):
    remote = load_json(st / "projects" / safe_key(key) / "manifest.json", None)
    if not remote:
        print("  [ファイル確認] ストアにマニフェストがまだありません。")
        return True
    d = compare_manifest(build_manifest(root), remote)
    src = "{} ({}, {})".format(remote.get("device", "?"), remote.get("os", "?"), remote.get("time", "?"))
    ok = not (d["modified"] or d["missing"] or d["extra"] or d["head"])
    if ok:
        print("  [ファイル確認] {} の状態と一致しています。".format(src))
        return True
    print("  [ファイル確認] {} の状態と差があります:".format(src))
    if d["head"]:
        print("    git HEAD: ここ={} / 相手={}".format((d["head"][0] or "-")[:10], (d["head"][1] or "-")[:10]))
    for label, name in (("内容が異なる", "modified"), ("ここに無い", "missing"), ("ここにだけある", "extra")):
        items = d[name]
        if items:
            print("    {} ({}件): {}{}".format(label, len(items), ", ".join(items[:limit]),
                                            " ..." if len(items) > limit else ""))
    return False


# ---------------------------------------------------------------- セッション

def first_cwd(p):
    try:
        with open(p, encoding="utf-8", errors="replace") as f:
            for i, line in enumerate(f):
                if '"cwd"' in line:
                    try:
                        c = json.loads(line).get("cwd")
                        if c:
                            return c
                    except ValueError:
                        pass
                if i > 200:
                    break
    except OSError:
        pass
    return None


def local_sessions(root):
    """root 以下で開かれたローカルのセッション: {id: (jsonl パス, cwd)}"""
    out = {}
    pdir = claude_dir() / "projects"
    if not pdir.is_dir():
        return out
    for d in pdir.iterdir():
        if not d.is_dir():
            continue
        for f in d.glob("*.jsonl"):
            cwd = first_cwd(f)
            if cwd and (under(cwd, root) or under(os.path.realpath(cwd), root)):
                prev = out.get(f.stem)
                if not prev or f.stat().st_mtime > prev[0].stat().st_mtime:
                    out[f.stem] = (f, cwd)
    return out


def root_aliases(root, cwds):
    """セッションに記録された cwd のうち、root と表記が違うもの (リンク経由) から root の別表記を求める。"""
    out = set()
    for c in cwds:
        if under(c, root):
            continue
        real = os.path.realpath(c)
        if not under(real, root):
            continue
        rel = os.path.relpath(real, root)
        alias = c if rel == "." else c[: len(c) - len(rel) - 1]
        if alias:
            out.add(alias)
    return sorted(out, key=len, reverse=True)


def session_title(text):
    title, prompt = None, None
    for line in text.splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if d.get("type") in ("ai-title", "custom-title", "summary"):
            title = d.get("aiTitle") or d.get("customTitle") or d.get("summary") or title
        elif d.get("type") == "user" and prompt is None and not d.get("isMeta"):
            c = d.get("message", {}).get("content")
            if isinstance(c, str):
                prompt = c
    return (title or prompt or "").strip().replace("\n", " ")[:60]


def copy_session_dir(src, dst, fn_obj, to_store=False):
    """<id>/ 付随ディレクトリをコピー。jsonl はパス変換する (ストアへは大きければ分割して書く)。"""
    if dst.exists():
        shutil.rmtree(dst)
    if not src.is_dir():
        return
    for p in src.rglob("*"):
        if p.is_file():
            m = re.fullmatch(r"(.*\.jsonl)\.(\d{3})", p.name)
            if m:
                if m.group(2) != "001":
                    continue
                p = p.with_name(m.group(1))
            t = dst / p.relative_to(src)
            t.parent.mkdir(parents=True, exist_ok=True)
            if p.suffix == ".jsonl":
                text = convert_jsonl(read_stored(p), fn_obj)
                write_stored(t, text) if to_store else write_text(t, text)
            else:
                shutil.copy2(p, t)


def state_key(key, sid):
    return "{}/{}".format(key, sid)


def memory_dir(root):
    """Claude Code が作業フォルダごとに書き溜める自動メモリの場所。"""
    return claude_dir() / "projects" / encode_project_dir(root) / "memory"


def push_files(cfg, state, ns, key, files, st_dir, mapper):
    """テキストファイルを共有先へ送る (3-way: 前回の同期時のハッシュを state[ns] に持つ)。
    files: {相対パス: 手元のパス}。戻り値: (送った数, 両方で変わっていて送らなかったもの)"""
    mode = secret_mode(cfg)
    base = state.setdefault(ns, {})
    pushed, conflicts = 0, []
    for rel, f in sorted(files.items()):
        filt = SecretFilter(mode)
        local = filt(mapper.to_store(read_text(f)))
        if filt.found and mode == "block":
            continue
        L, dst = sha(local), st_dir / rel
        S = sha(read_text(dst)) if dst.exists() else None
        B = base.get(state_key(key, rel))
        if S == L:
            base[state_key(key, rel)] = L
        elif S is None or S == B:
            write_text(dst, local)
            base[state_key(key, rel)] = L
            pushed += 1
        elif L != B:
            conflicts.append(rel)
    return pushed, conflicts


def pull_files(cfg, state, ns, key, st_dir, dst_root, mapper, only=None):
    """共有先のテキストファイルを手元に取り込む。両方で変わっていたら相手側の版を <名前>.from-other-device.<拡張子> に置く。
    only: 取り込む相対パスを絞る関数"""
    if not st_dir.is_dir():
        return 0, []
    filt = SecretFilter(secret_mode(cfg))
    base = state.setdefault(ns, {})
    pulled, conflicts = 0, []
    for f in sorted(st_dir.rglob("*")):
        if not f.is_file() or f.name.endswith(".ccshare-tmp"):
            continue
        rel = str(f.relative_to(st_dir)).replace("\\", "/")
        if only and not only(rel):
            continue
        stored = read_text(f)
        S, B = sha(stored), base.get(state_key(key, rel))
        dst = Path(dst_root) / rel
        if dst.exists():
            L = sha(filt(mapper.to_store(read_text(dst))))
            if L == S:
                base[state_key(key, rel)] = S
                continue
            if S == B:
                continue  # 手元の方が新しい
            if L != B:
                # 両方で書き換わっている: 相手側の版を隣に置き、手元はそのまま残す
                other = dst.with_name(dst.stem + ".from-other-device" + dst.suffix)
                write_text(other, mapper.to_local(stored))
                base[state_key(key, rel)] = S
                conflicts.append(str(other.name))
                continue
        write_text(dst, mapper.to_local(stored))
        base[state_key(key, rel)] = S
        pulled += 1
    return pulled, conflicts


def push_memory(cfg, state, key, root):
    src = memory_dir(root)
    if not src.is_dir():
        return 0, []
    # .from-other-device. は競合時に置いた相手側の版で、このデバイスで確認するためのもの
    files = {str(f.relative_to(src)).replace("\\", "/"): f for f in src.rglob("*")
             if f.is_file() and ".from-other-device." not in f.name}
    return push_files(cfg, state, "memory", key, files, project_store(cfg, key) / "memory", PathMapper(root))


def pull_memory(cfg, state, key, root):
    return pull_files(cfg, state, "memory", key, project_store(cfg, key) / "memory", memory_dir(root), PathMapper(root))


def project_store(cfg, key):
    return store_path(cfg) / "projects" / safe_key(key)


# ---------------------------------------------------------------- 共有する項目 (セッション・作業フォルダに結び付くもの)

def linked_items(cfg):
    """plans / file-history / mcp を共有するか ({名前: bool})。共有先に保存されるので全デバイスで共通。"""
    return dict(LINKED_ITEMS, **store_options(cfg).get("linked_items", {}))


SLUG_RE = re.compile(r'"slug"\s*:\s*"([A-Za-z0-9_.-]+)"')


def session_slugs(text):
    """セッションが使ったプランの名前 (プランは <slug>.md, サブエージェントのものは <slug>-agent-<ID>.md)。"""
    return set(SLUG_RE.findall(text))


def plans_dir(root=None):
    """プランの置き場所。設定 plansDirectory があればそれ (相対パスは作業フォルダのルートから)。"""
    cands = []
    if root:
        cands += [Path(root) / ".claude" / "settings.local.json", Path(root) / ".claude" / "settings.json"]
    cands.append(claude_dir() / "settings.json")
    for c in cands:
        v = load_json(c, {}).get("plansDirectory") if c.exists() else None
        if isinstance(v, str) and v.strip():
            d = Path(os.path.expanduser(v.strip()))
            if not d.is_absolute():
                d = Path(root or home_dir()) / d
            return d
    return claude_dir() / "plans"


def plan_files(root, slugs):
    d = plans_dir(root)
    out = {}
    if not d.is_dir():
        return out
    for slug in slugs:
        for f in [d / (slug + ".md")] + sorted(d.glob(glob_escape(slug) + "-agent-*.md")):
            if f.is_file():
                out[f.name] = f
    return out


def glob_escape(s):
    return re.sub(r"([*?\[])", r"[\1]", s)


def push_plans(cfg, state, key, root, slugs):
    return push_files(cfg, state, "plans", key, plan_files(root, slugs), project_store(cfg, key) / "plans",
                      PathMapper(root))


def pull_plans(cfg, state, key, root):
    return pull_files(cfg, state, "plans", key, project_store(cfg, key) / "plans", plans_dir(root), PathMapper(root),
                      only=lambda rel: ".from-other-device." not in rel)


def file_history_dir(sid):
    return claude_dir() / "file-history" / sid


def push_file_history(cfg, state, key, sids, report):
    """編集前のスナップショットを送る。スナップショットは一度書かれると変わらないので、増えた分だけ送る。
    秘密情報を含むものは、伏せ字にするとチェックポイントの復元で壊れたファイルを書き戻すことになるので送らない
    (secrets warn のときだけそのまま送る)。report: {"skipped": [...], "warned": [...]}"""
    st = project_store(cfg, key) / "file-history"
    seen = state.setdefault("file_history", {})
    mode = secret_mode(cfg)
    n = 0
    for sid in sorted(sids):
        src = file_history_dir(sid)
        if not src.is_dir():
            continue
        for f in sorted(src.rglob("*")):
            if not f.is_file():
                continue
            rel = sid + "/" + str(f.relative_to(src)).replace("\\", "/")
            stamp = "{}:{}".format(f.stat().st_size, f.stat().st_mtime_ns)
            dst = st / rel
            if seen.get(state_key(key, rel)) == stamp and dst.exists():
                continue
            if f.stat().st_size > HARD_LIMIT:
                report.setdefault("skipped", []).append(rel + " (大きすぎるため)")
                seen[state_key(key, rel)] = stamp
                continue
            data = f.read_bytes()
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                text = None
            if text is not None:
                filt = SecretFilter("warn")
                filt(text)
                if filt.found:
                    if mode != "warn":
                        report.setdefault("skipped", []).append("{} ({})".format(rel, filt.summary()))
                        seen[state_key(key, rel)] = stamp
                        if dst.exists():
                            dst.unlink()
                        continue
                    report.setdefault("warned", []).append("{} ({})".format(rel, filt.summary()))
            if not dst.exists() or dst.read_bytes() != data:
                write_bytes(dst, data)
                n += 1
            seen[state_key(key, rel)] = stamp
    return n


def pull_file_history(cfg, key, sids=None, forks=()):
    """共有先のスナップショットを手元に置く。手元に同じ名前のものがあれば手元を優先する。
    forks: [(元のセッションID, 取り込んだ別のセッションID)]。別のセッションとして取り込んだセッションにも同じものを置く"""
    st = project_store(cfg, key) / "file-history"
    if not st.is_dir():
        return 0
    targets = {}
    for d in st.iterdir():
        if d.is_dir() and (sids is None or d.name in sids):
            targets.setdefault(d.name, []).append(d.name)
    for sid, fid in forks:
        if (st / sid).is_dir():
            targets.setdefault(sid, []).append(fid)
    n = 0
    for sid, names in targets.items():
        for f in sorted((st / sid).rglob("*")):
            if not f.is_file() or f.name.endswith(".ccshare-tmp"):
                continue
            rel = f.relative_to(st / sid)
            for name in names:
                dst = file_history_dir(name) / rel
                if not dst.exists():
                    write_bytes(dst, f.read_bytes())
                    n += 1
    return n


# ---------------------------------------------------------------- MCP サーバの設定 (~/.claude.json)

MCP_SECRET_KEY = re.compile(r"(?i)secret|token|password|passwd|api[_-]?key|credential|authorization|cookie")
MCP_VALUE_REF = re.compile(r"^\$\{[A-Za-z_][A-Za-z0-9_]*(?::-[^}]*)?\}$")


def claude_json_path():
    """ユーザー単位の MCP サーバ (user / local スコープ) が入っているファイル。"""
    d = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(d) / ".claude.json" if d else home_dir() / ".claude.json"


def mcp_redact(server):
    """共有先に送る形にする。env と headers の値はすべて伏せる (${VAR} 参照だけは残す)。
    名前が秘密らしい項目 (token, secret, password ...) も伏せ、残りの文字列も秘密情報のパターンで伏せる。"""
    filt = SecretFilter("mask")

    def walk(o, key=None, in_secret_map=False):
        if isinstance(o, dict):
            return {k: walk(v, k, in_secret_map or k in ("env", "headers")) for k, v in o.items()}
        if isinstance(o, list):
            return [walk(x, key, in_secret_map) for x in o]
        if isinstance(o, str):
            if MCP_VALUE_REF.match(o) or o.startswith("[REDACTED:"):
                return o
            if in_secret_map or (key and MCP_SECRET_KEY.search(key)):
                return REDACTED.format(key or "secret")
            return filt(o)
        return o
    return walk(server)


def redacted_keys(o, path=""):
    """伏せ字のまま残っている項目の場所 (env.API_KEY など)。"""
    out = []
    if isinstance(o, dict):
        for k, v in o.items():
            out += redacted_keys(v, "{}.{}".format(path, k) if path else k)
    elif isinstance(o, list):
        for i, v in enumerate(o):
            out += redacted_keys(v, "{}[{}]".format(path, i))
    elif isinstance(o, str) and "[REDACTED:" in o:
        out.append(path)
    return out


def jhash(o):
    return None if o is None else sha(json.dumps(o, sort_keys=True, ensure_ascii=False))


def load_claude_json():
    p = claude_json_path()
    if not p.exists():
        return {}
    data = load_json(p, None)
    if not isinstance(data, dict):
        raise RuntimeError("{} を読めませんでした (壊れているか書き込み中)。MCP の設定は同期しません。".format(p))
    return data


def project_entry_key(data, root):
    for k in (data.get("projects") or {}):
        if same_path(k, root):
            return k
    return str(root).replace("\\", "/") if is_windows() else str(root)


def mcp_local(data, root=None):
    if root is None:
        return dict(data.get("mcpServers") or {})
    return dict(((data.get("projects") or {}).get(project_entry_key(data, root)) or {}).get("mcpServers") or {})


def mcp_store_file(cfg, key=None):
    return (project_store(cfg, key) if key else store_path(cfg)) / "mcp.json"


def push_mcp(cfg, state, key=None, root=None):
    """手元の MCP サーバを共有先に送る (サーバごとの 3-way)。戻り値: (送った数, 競合したサーバ名)"""
    data = load_claude_json()
    local = mcp_local(data, root)
    mapper = PathMapper(root)
    sf = mcp_store_file(cfg, key)
    stored = load_json(sf, {}).get("servers", {})
    base = state.setdefault("mcp", {})
    ns = key or "~user"
    out, n, conflicts = dict(stored), 0, []
    for name in sorted(set(local) | set(stored)):
        l = mapper.walk(mcp_redact(local[name]), mapper.to_store) if name in local else None
        L, S, B = jhash(l), jhash(stored.get(name)), base.get(state_key(ns, name))
        if L == S:
            base[state_key(ns, name)] = L
        elif S == B:
            if l is None:
                del out[name]  # このデバイスで削除した
                base.pop(state_key(ns, name), None)
            else:
                out[name] = l
                base[state_key(ns, name)] = L
            n += 1
        elif L != B:
            conflicts.append(name)
    if out != stored:
        if out or sf.exists():
            save_json(sf, {"servers": out})
    return n, conflicts


def pull_mcp(cfg, state, key=None, root=None):
    """共有先の MCP サーバを ~/.claude.json に反映する。戻り値: (反映した数, 秘密が足りないサーバ, 競合したサーバ名)
    秘密 (伏せ字) の値は手元の同じサーバにあればそれを使う。無ければそのサーバは追加せず知らせる。"""
    sf = mcp_store_file(cfg, key)
    if not sf.exists():
        return 0, [], []
    stored = load_json(sf, {}).get("servers", {})
    data = load_claude_json()
    local = mcp_local(data, root)
    mapper = PathMapper(root)
    base = state.setdefault("mcp", {})
    ns = key or "~user"
    new, n, missing, conflicts = dict(local), 0, [], []
    for name in sorted(set(local) | set(stored)):
        l, s = local.get(name), stored.get(name)
        L = jhash(mapper.walk(mcp_redact(l), mapper.to_store)) if l is not None else None
        S, B = jhash(s), base.get(state_key(ns, name))
        if L == S:
            base[state_key(ns, name)] = S
            continue
        if L == B or (l is None and B is None):  # 手元は前回の同期から変わっていない
            if s is None:
                del new[name]  # 別のデバイスで削除された
                base.pop(state_key(ns, name), None)
                n += 1
                continue
            v = keep_redacted(mapper.walk(s, mapper.to_local), l or {})
            lack = redacted_keys(v)
            if lack:
                missing.append((name, lack))
                continue
            new[name] = v
            base[state_key(ns, name)] = S
            n += 1
        elif S == B:
            continue  # 手元の方が新しい。push で送る
        else:
            conflicts.append(name)  # 両方で変わっている: 手元を残す
    if new != local:
        save_mcp_local(data, new, root)
    return n, missing, conflicts


def save_mcp_local(data, servers, root=None):
    """~/.claude.json の mcpServers だけを書き換える。Claude Code が書いている途中の値を消さないよう、直前に読み直す。"""
    p = claude_json_path()
    fresh = load_claude_json() if p.exists() else data
    if p.exists():
        b = ccshare_dir() / "backup-claude-json"
        b.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, b / datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f.json"))
        for old in sorted(b.iterdir())[:-5]:
            old.unlink()
    if root is None:
        fresh["mcpServers"] = servers
    else:
        projects = fresh.setdefault("projects", {})
        projects.setdefault(project_entry_key(fresh, root), {})["mcpServers"] = servers
    write_text(p, json.dumps(fresh, ensure_ascii=False, indent=2) + "\n")


def mcp_lines(n, missing, conflicts, label, pushed=False):
    lines = []
    if n:
        lines.append("  MCP ({}): {} 件を{}".format(label, n, "送信" if pushed else "反映 (Claude Code の次回起動から有効)"))
    for name, keys in missing:
        lines.append("  MCP ({}): {} は秘密の値 ({}) がこのデバイスに無いため追加していません。"
                     "`claude mcp add` で値を入れて追加すると、以後はこの設定と一致して同期されます。".format(
                         label, name, ", ".join(keys)))
    for name in conflicts:
        lines.append("  MCP ({}): {} は両方のデバイスで変更されています。手元の設定を残しました。".format(label, name))
    return lines


# ---------------------------------------------------------------- 同期の除外

def exclusions(cfg):
    """(除外した作業フォルダのキーの集合, {キー: 除外したセッションIDの集合})。共有先に保存されるので全デバイスで共通。"""
    ex = store_options(cfg).get("exclude", {})
    return set(ex.get("projects", [])), {k: set(v) for k, v in ex.get("sessions", {}).items()}


def project_excluded(cfg, key):
    return key in exclusions(cfg)[0]


def excluded_sessions(cfg, key):
    return exclusions(cfg)[1].get(key, set())


def only_sessions(cfg, key):
    """一部のセッションだけを共有している作業フォルダなら、そのセッション ID の集合。すべて共有しているなら None。"""
    only = store_options(cfg).get("only", {})
    return set(only[key]) if key in only else None


def purge_session(cfg, key, sid):
    """共有先からセッションと、それに付随するもの (サブエージェント・プラン・スナップショット) を消す。"""
    pd = project_store(cfg, key)
    f = pd / "sessions" / (sid + ".jsonl")
    removed = False
    if stored_exists(f):
        for slug in session_slugs(read_stored(f)):
            for p in [pd / "plans" / (slug + ".md")] + list((pd / "plans").glob(glob_escape(slug) + "-agent-*.md")):
                if p.exists():
                    p.unlink()
        remove_stored(f)
        removed = True
    for c in (pd / "sessions").glob(glob_escape(sid) + "*.jsonl") if (pd / "sessions").is_dir() else []:
        if conflict_base(c.stem) == sid:
            c.unlink()
            removed = True
    for d in (pd / "sessions" / sid, pd / "file-history" / sid):
        if d.is_dir():
            shutil.rmtree(d)
            removed = True
    return removed


def push_project(cfg, state, key, root):
    """セッション・メモリ・プラン・スナップショット・MCP・ファイルのマニフェストを送る。結果の表示用の行を返す。"""
    lines = []
    secrets = {}
    shared = {}
    n, conflicts = push_sessions(cfg, state, key, root, report=secrets, shared=shared)
    mn, mconf = push_memory(cfg, state, key, root)
    items = linked_items(cfg)
    extra = []
    pconf = []
    if items["plans"]:
        pn, pconf = push_plans(cfg, state, key, root, set().union(*shared.values()) if shared else set())
        if pn:
            extra.append("プラン {} 件".format(pn))
    fh = {}
    if items["file-history"]:
        fn = push_file_history(cfg, state, key, shared.keys(), fh)
        if fn:
            extra.append("スナップショット {} 件".format(fn))
    m = build_manifest(root)
    m["device"] = device_id(cfg)
    save_json(project_store(cfg, key) / "manifest.json", m)
    lines.append("[{}] セッション {} 件・メモリ {} 件{}を送信、ファイル {} 件のマニフェストを記録".format(
        key, n, mn, "".join("・" + e for e in extra), len(m["files"])))
    if m.get("git") and m["git"].get("dirty"):
        lines.append("  注意: 未コミットの変更があります。ファイルは Git で別途共有してください。")
    for sid in conflicts:
        lines.append("  競合: {} は別のデバイスでも更新されています。先に pull してください。".format(sid))
    for rel in mconf:
        lines.append("  競合: メモリ {} は別のデバイスでも更新されています。先に pull してください。".format(rel))
    for rel in pconf:
        lines.append("  競合: プラン {} は別のデバイスでも更新されています。先に pull してください。".format(rel))
    mode = secret_mode(cfg)
    for sid, summary in sorted(secrets.items()):
        what = {"mask": "伏せ字にして送りました", "warn": "そのまま送りました", "block": "送りませんでした"}[mode]
        lines.append("  秘密情報: {} に {} が含まれていたため、{}。".format(sid, summary, what))
    for rel in fh.get("skipped", [])[:20]:
        lines.append("  スナップショット {} は送りませんでした (伏せ字にすると復元で壊れるため)。".format(rel))
    for rel in fh.get("warned", [])[:20]:
        lines.append("  秘密情報: スナップショット {} をそのまま送りました。".format(rel))
    if items["mcp"]:
        try:
            mn2, mc2 = push_mcp(cfg, state, key, root)
            lines += mcp_lines(mn2, [], mc2, "この作業フォルダ", pushed=True)
        except RuntimeError as e:
            lines.append("  " + str(e))
    return lines


def pull_project(cfg, state, key, root, skip=()):
    lines = []
    n, forks = pull_sessions(cfg, state, key, root, skip=skip)
    mn, mconf = pull_memory(cfg, state, key, root)
    items = linked_items(cfg)
    extra, pconf, total = [], [], n + len(forks) + mn
    if items["plans"]:
        pn, pconf = pull_plans(cfg, state, key, root)
        total += pn
        if pn:
            extra.append("プラン {} 件".format(pn))
    if items["file-history"]:
        fn = pull_file_history(cfg, key, forks=forks)
        if fn:
            extra.append("スナップショット {} 件".format(fn))
    lines.append("[{}] セッション {} 件・メモリ {} 件{}を取り込みました ({})".format(
        key, n, mn, "".join("・" + e for e in extra), root))
    for sid, fid in forks:
        lines.append("  競合: {} は両方で更新されていたため、相手側の版を {} として取り込みました。".format(sid, fid))
    for what, names in (("メモリ", mconf), ("プラン", pconf)):
        for name in names:
            lines.append("  競合: {}が両方で更新されていたため、相手側の版を {} として置きました。内容をまとめてください。".format(
                what, name))
    if items["mcp"]:
        try:
            lines += mcp_lines(*pull_mcp(cfg, state, key, root), label="この作業フォルダ")
        except RuntimeError as e:
            lines.append("  " + str(e))
    return lines, total


def pruned_ids(cfg, key):
    return load_json(store_path(cfg) / "projects" / safe_key(key) / "pruned.json", {})


def push_sessions(cfg, state, key, root, report=None, shared=None):
    """report: 秘密情報が見つかったセッションを {id: 概要} で受け取る dict
    shared: 共有している (除外していない) セッションを {id: 使ったプランの名前の集合} で受け取る dict"""
    st = store_path(cfg) / "projects" / safe_key(key) / "sessions"
    sessions = local_sessions(root)
    mapper = PathMapper(root, aliases=root_aliases(root, [c for _f, c in sessions.values()]))
    mode = secret_mode(cfg)
    slim = slimmer(cfg)
    pruned = pruned_ids(cfg, key)
    excluded = excluded_sessions(cfg, key)
    only = only_sessions(cfg, key)
    pushed, conflicts = 0, []
    names = {}
    for sid, (f, _cwd) in sorted(sessions.items()):
        if sid in excluded or (only is not None and sid not in only and conflict_base(sid) not in only):
            continue
        if section_name(sid):
            names[sid] = section_name(sid)
        filt = SecretFilter(mode)
        to_store = store_converter(mapper, filt, slim)
        local = convert_jsonl(read_text(f), to_store)
        if shared is not None:
            shared[sid] = session_slugs(local)
        L = sha(local)
        dst = st / (sid + ".jsonl")
        S = sha(read_stored(dst)) if stored_exists(dst) else None
        B = state["sessions"].get(state_key(key, sid))
        if sid in pruned and L == B:
            continue  # 整理 (prune) 済みで、その後このセッションを続けていない
        if filt.found and report is not None:
            report[sid] = filt.summary()
        if filt.found and mode == "block":
            continue
        if S == L:
            if dst.exists() and dst.stat().st_size > PART_LIMIT:
                write_stored(dst, local)  # 以前の版で分割せずに置いた大きなセッションを分割し直す
            state["sessions"][state_key(key, sid)] = L
            continue
        if S is None or S == B:
            if sid in pruned:
                del pruned[sid]  # 整理後に続きを書いたセッションは、また共有する
                save_json(store_path(cfg) / "projects" / safe_key(key) / "pruned.json", pruned)
            write_stored(dst, local)
            copy_session_dir(f.with_suffix(""), st / sid, to_store, to_store=True)
            state["sessions"][state_key(key, sid)] = L
            pushed += 1
        elif L == B:
            pass  # ストアの方が新しい。pull で取り込む
        else:
            conflicts.append(sid)
    record_sections(cfg, key, names, set(sessions))
    return pushed, conflicts


def record_sections(cfg, key, names, local_ids):
    """このデバイスで、どのセッションがデスクトップアプリのどのセクションに入っているかを共有先に書いておく
    (取り込む側でセクションの名前を出すため)。デバイスごとに別のファイルにして、ほかのデバイスとぶつからないようにする。"""
    f = project_store(cfg, key) / "sections" / (safe_key(device_id(cfg)) + ".json")
    old = load_json(f, {})
    # このデバイスにもう無いセッションの記録は残す (今あるものは今のセクションで書き直す)
    keep = {k: v for k, v in old.items() if k not in local_ids} if isinstance(old, dict) else {}
    new = dict(sorted({**keep, **names}.items()))
    if new == old:
        return
    if new:
        save_json(f, new)
    elif f.exists():
        f.unlink()


def stored_sections(cfg, key):
    """共有先に書かれたセクションの名前: {セッション ID: 名前}。このデバイスの記録を優先する。"""
    d = project_store(cfg, key) / "sections"
    out = {}
    if not d.is_dir():
        return out
    mine = safe_key(device_id(cfg)) + ".json"
    for f in sorted(d.glob("*.json"), key=lambda f: f.name == mine):
        v = load_json(f, {})
        if isinstance(v, dict):
            out.update({k: str(n) for k, n in v.items() if isinstance(n, str) and n})
    return out


def store_options(cfg):
    return load_json(store_path(cfg) / "ccshare.json", {})


def config_items(cfg):
    return CONFIG_ITEMS + [i for i in store_options(cfg).get("extra_items", []) if i not in CONFIG_ITEMS]


def push_settings(cfg):
    st = store_path(cfg) / "config"
    src = claude_dir()
    mapper = PathMapper(None)
    for item in config_items(cfg):
        s, d = src / item, st / item
        if item == "settings.json":
            if s.exists():
                local = load_json(s, {})
                overlay = load_json(st / "settings.{}.json".format(os_name()), {})
                common = load_json(d, {})
                filt = SecretFilter(secret_mode(cfg))
                out = store_converter(mapper, filt)(strip_overlay(local, overlay, common))
                if filt.found and filt.mode == "block":
                    print("  settings.json に秘密情報らしき値があるため送りませんでした ({})".format(filt.summary()))
                    continue
                save_json(d, out)
                if filt.found:
                    print("  settings.json に秘密情報らしき値があります ({}): {}".format(
                        filt.summary(), "伏せ字にして送りました" if filt.mode == "mask" else "そのまま送りました"))
            continue
        if s.is_dir():
            if d.exists():
                shutil.rmtree(d)
            shutil.copytree(s, d, ignore=shutil.ignore_patterns(".git", "__pycache__"))
        elif s.is_file():
            d.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(s, d)


def config_hash(cfg):
    st = store_path(cfg) / "config"
    h = hashlib.sha256()
    if st.is_dir():
        for p in sorted(st.rglob("*")):
            if p.is_file():
                h.update(str(p.relative_to(st)).replace("\\", "/").encode())
                h.update(file_digest(p).encode())
    return h.hexdigest()


def store_config_empty(cfg):
    st = store_path(cfg) / "config"
    return not st.is_dir() or not any(st.iterdir())


def strip_overlay(local, overlay, common):
    """OS 上書きで入った値は共通設定に書き戻さない。"""
    out = dict(local)
    for k, v in overlay.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = strip_overlay(out[k], v, common.get(k, {}) if isinstance(common.get(k), dict) else {})
        elif k in out and out[k] == v:
            if k in common:
                out[k] = common[k]
            else:
                del out[k]
    return out


def keep_redacted(new, local):
    """共有先で伏せ字になっている値は、手元に本物があればそれを残す。"""
    if isinstance(new, dict):
        return {k: keep_redacted(v, local.get(k) if isinstance(local, dict) else None) for k, v in new.items()}
    if isinstance(new, str) and "[REDACTED:" in new and isinstance(local, str):
        return local
    return new


def deep_merge(base, over):
    out = dict(base)
    for k, v in over.items():
        out[k] = deep_merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def tree_digests(root):
    """ファイル -> ハッシュ。root がファイルなら {"": ハッシュ}。"""
    root = Path(root)
    if root.is_file():
        return {"": file_digest(root)}
    if not root.is_dir():
        return {}
    return {str(p.relative_to(root)): file_digest(p) for p in root.rglob("*") if p.is_file()}


def pull_settings(cfg, keep_backups=5):
    st = store_path(cfg) / "config"
    if not st.is_dir():
        return
    dst = claude_dir()
    backup_root = ccshare_dir() / "backup"
    backup = backup_root / datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    mapper = PathMapper(None)
    changed = []
    for item in config_items(cfg):
        s, d = st / item, dst / item
        if not s.exists():
            continue
        if item == "settings.json":
            common = mapper.walk(load_json(s, {}), mapper.to_local)
            overlay = mapper.walk(load_json(st / "settings.{}.json".format(os_name()), {}), mapper.to_local)
            new = keep_redacted(deep_merge(common, overlay), load_json(d, {}))
            if d.exists() and load_json(d, None) == new:
                continue
        else:
            local = tree_digests(d)
            incoming = tree_digests(s)
            # 手元にだけあるもの (新しく作ったスキル等) は消さないので、共有先の分が一致していれば変更なし
            if all(local.get(k) == v for k, v in incoming.items()):
                continue
        if d.exists():
            b = backup / item
            b.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(d, b) if d.is_dir() else shutil.copy2(d, b)
        if item == "settings.json":
            save_json(d, new)
        elif s.is_dir():
            shutil.copytree(s, d, dirs_exist_ok=True)
        else:
            d.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(s, d)
        changed.append(item)
    if changed:
        print("設定を反映しました: {}".format(", ".join(changed)))
    if backup.exists():
        print("  以前の設定のバックアップ: {}".format(backup))
        olds = sorted(p for p in backup_root.iterdir() if p.is_dir())
        for old in olds[:-keep_backups]:
            shutil.rmtree(old, ignore_errors=True)


def pull_sessions(cfg, state, key, root, skip=()):
    st = store_path(cfg) / "projects" / safe_key(key) / "sessions"
    if not st.is_dir():
        return 0, []
    have = local_sessions(root)
    mapper = PathMapper(root, aliases=root_aliases(root, [c for _f, c in have.values()]))
    to_store = store_converter(mapper, SecretFilter(secret_mode(cfg)), slimmer(cfg))
    to_local = lambda o: mapper.walk(o, mapper.to_local)
    skip = set(skip) | excluded_sessions(cfg, key)
    # このデバイスで「選んだセッションだけ取り込む」作業フォルダ: 取り込み済みのセッションの更新と、選んだセッションだけ
    pick = pull_pick(cfg, key)
    if pick is not None:
        skip |= {sid for sid in stored_sessions(st) if sid not in have and sid not in pick}
    pulled, forks = 0, []
    for sid, src in conflict_copies(st):
        if sid in skip or (pick is not None and sid not in have and sid not in pick):
            continue
        # クラウドドライブが両方の版を残した: セッションの競合と同じく、別セッションとして取り込む
        stored = read_stored(src)
        if not stored.endswith("\n"):
            continue
        fid = str(uuid.uuid5(FORK_NS, sid + sha(stored)))
        if fid in have or state_key(key, fid) in state["sessions"]:
            continue
        fork_obj = lambda o, fid=fid, sid=sid: rename_session(to_local(o), sid, fid)
        text = convert_jsonl(stored, fork_obj)
        dst = claude_dir() / "projects" / encode_project_dir(first_cwd_from_text(text) or root) / (fid + ".jsonl")
        write_text(dst, text)
        state["sessions"][state_key(key, fid)] = "conflict-copy"
        forks.append((sid, fid))
    for sid, src in sorted(stored_sessions(st).items()):
        if sid in skip:
            continue  # 今開いているセッションは書き換えない
        stored = read_stored(src)
        if stored and not stored.endswith("\n"):
            continue  # クラウドドライブで同期の途中 (最後の行が欠けている)。次の pull で取り込む
        S = sha(stored)
        B = state["sessions"].get(state_key(key, sid))
        local_text = convert_jsonl(stored, to_local)
        cwd = first_cwd_from_text(local_text) or root
        if sid in have:
            f = have[sid][0]
            L = sha(convert_jsonl(read_text(f), to_store))
            if L == S:
                state["sessions"][state_key(key, sid)] = S
                continue
            if S == B:
                continue  # 手元の方が新しい。push で送る
            if L != B:
                # 両方で進んでいる: ストア側を別セッションとして取り込み、手元はそのまま残す
                fid = str(uuid.uuid5(FORK_NS, sid + S))
                fork_obj = lambda o, fid=fid, sid=sid: rename_session(to_local(o), sid, fid)
                dst = claude_dir() / "projects" / encode_project_dir(cwd) / (fid + ".jsonl")
                write_text(dst, convert_jsonl(stored, fork_obj))
                copy_session_dir(src.with_suffix(""), dst.with_suffix(""), fork_obj)
                state["sessions"][state_key(key, sid)] = S
                forks.append((sid, fid))
                continue
            dst = f
        else:
            dst = claude_dir() / "projects" / encode_project_dir(cwd) / (sid + ".jsonl")
        write_text(dst, local_text)
        copy_session_dir(src.with_suffix(""), dst.with_suffix(""), to_local)
        state["sessions"][state_key(key, sid)] = S
        pulled += 1
    return pulled, forks


def rename_session(obj, old, new):
    if isinstance(obj, dict) and obj.get("sessionId") == old:
        obj = dict(obj, sessionId=new)
    return obj


def first_cwd_from_text(text):
    for line in text.splitlines():
        if '"cwd"' in line:
            try:
                c = json.loads(line).get("cwd")
                if c:
                    return c
            except ValueError:
                pass
    return None


def load_state():
    s = load_json(ccshare_dir() / "state.json", {})
    s.setdefault("sessions", {})
    return s


def save_state(s):
    save_json(ccshare_dir() / "state.json", s)


# ---------------------------------------------------------------- コマンド

def remote_default_branch(st):
    """共有先の既定ブランチ名 (分からなければ手元のブランチ名)。"""
    out = run(["git", "ls-remote", "--symref", "origin", "HEAD"], cwd=st, check=False).stdout
    m = re.search(r"^ref: refs/heads/(\S+)\s+HEAD", out, re.M)
    if m and run(["git", "rev-parse", "--verify", "-q", "refs/remotes/origin/" + m.group(1)],
                  cwd=st, check=False).returncode == 0:
        return m.group(1)
    return run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=st).stdout.strip()


REMOTE_HINTS = """接続できない場合の確認点:
  - SSH (git@host:path, ssh://host:port/path): `ssh -T git@<host>` が通るか。鍵を指定するなら init に --ssh-key <鍵のパス>
  - HTTPS: `git ls-remote <URL>` が通るか。認証は git の credential helper で設定する
  - 自己署名の証明書: init に --ca-cert <CA 証明書のパス>
  - サーバ側に空のリポジトリがあるか (例: サーバで `git init --bare /srv/git/claude-sessions.git`)"""


def store_git_config(st, args):
    """このデバイスのストアにだけ効く接続設定 (共有はされない)。"""
    if getattr(args, "ssh_key", None):
        key = str(Path(args.ssh_key).expanduser().resolve()).replace("\\", "/")
        run(["git", "config", "core.sshCommand", 'ssh -i "{}" -o IdentitiesOnly=yes'.format(key)], cwd=st)
    if getattr(args, "ca_cert", None):
        run(["git", "config", "http.sslCAInfo", str(Path(args.ca_cert).expanduser().resolve())], cwd=st)


def git_env_args(args):
    """接続確認・clone 用に、まだストアが無い段階でも同じ設定を -c で渡す。"""
    out = []
    if getattr(args, "ssh_key", None):
        key = str(Path(args.ssh_key).expanduser().resolve()).replace("\\", "/")
        out += ["-c", 'core.sshCommand=ssh -i "{}" -o IdentitiesOnly=yes'.format(key)]
    if getattr(args, "ca_cert", None):
        out += ["-c", "http.sslCAInfo={}".format(Path(args.ca_cert).expanduser().resolve())]
    return out


STORE_DATA = ("config", "projects", "ccshare.json", "mcp.json", ENC_DIR)


def cmd_init(args):
    cfg = load_json(ccshare_dir() / "config.json", {}) or {}
    prev = Path(cfg["store"]) if cfg.get("store") else None
    if args.store:
        st = Path(args.store).expanduser().resolve()
    elif args.backend == "git" and cfg.get("backend") == "folder":
        st = ccshare_dir() / "store"  # クラウドドライブの中に git のリポジトリは作らない
    else:
        st = Path(cfg.get("store") or ccshare_dir() / "store")
    cfg["store"] = str(st)
    cfg["backend"] = args.backend
    cfg.setdefault("device", args.device or "{}-{}".format(socket.gethostname().split(".")[0], os_name()))
    if args.backend == "git":
        if args.remote:
            # 先に接続を確かめる (認証や証明書の問題を、後の push で気付くのではなくここで出す)
            env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
            r = subprocess.run(["git"] + git_env_args(args) + ["ls-remote", "--heads", args.remote],
                               capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)
            if r.returncode != 0:
                sys.exit("ccshare: 共有先 {} に接続できませんでした:\n{}\n\n{}".format(
                    args.remote, r.stderr.strip(), REMOTE_HINTS))
            remote_empty = not r.stdout.strip()
        if args.remote and not (st / ".git").exists():
            if st.exists() and any(st.iterdir()):
                sys.exit("ccshare: {} は空ではありません。".format(st))
            st.parent.mkdir(parents=True, exist_ok=True)
            if remote_empty:
                st.mkdir(parents=True, exist_ok=True)
                run(["git", "init", "-q"], cwd=st)
                run(["git", "remote", "add", "origin", args.remote], cwd=st)
            else:
                run(["git"] + git_env_args(args) + ["clone", "-q", args.remote, str(st)])
        elif not (st / ".git").exists():
            st.mkdir(parents=True, exist_ok=True)
            run(["git", "init", "-q"], cwd=st)
        elif args.remote:
            cur = run(["git", "config", "--get", "remote.origin.url"], cwd=st, check=False).stdout.strip()
            if cur and cur != args.remote:
                # 共有先の引っ越し (例: GitHub -> 自前の git サーバ)。手元のストアの中身を新しい共有先へ送る
                run(["git", "remote", "set-url", "origin", args.remote], cwd=st)
                store_git_config(st, args)
                if not remote_empty:
                    # 他のデバイスが引っ越し済みの共有先なら、同じ履歴の続きなので受け入れる
                    run(["git", "fetch", "-q", "origin", "+refs/heads/*:refs/remotes/origin/*"], cwd=st, check=False)
                    target = "origin/" + remote_default_branch(st)
                    same = run(["git", "merge-base", "--is-ancestor", "HEAD", target], cwd=st, check=False)
                    if same.returncode != 0:
                        run(["git", "remote", "set-url", "origin", cur], cwd=st)
                        sys.exit("ccshare: 新しい共有先 {} には別の内容が入っています。空のリポジトリか、"
                                 "他のデバイスが引っ越しに使ったリポジトリを指定してください。".format(args.remote))
                    run(["git", "merge", "-q", "--ff-only", target], cwd=st)
                    run(["git", "branch", "-q", "--set-upstream-to=" + target], cwd=st, check=False)
                print("共有先を変更しました: {} -> {}".format(cur, args.remote))
            elif not cur:
                run(["git", "remote", "add", "origin", args.remote], cwd=st)
        run(["git", "config", "core.autocrlf", "false"], cwd=st)
        store_git_config(st, args)
    st.mkdir(parents=True, exist_ok=True)
    if prev and not same_path(str(prev), str(st)) and prev.is_dir() and not any((st / n).exists() for n in STORE_DATA):
        # 共有先の引っ越し (例: GitHub -> クラウドドライブ)。前の共有先の手元コピーから中身を移す
        for n in STORE_DATA:
            if (prev / n).is_dir():
                shutil.copytree(str(prev / n), str(st / n))
            elif (prev / n).is_file():
                shutil.copy2(str(prev / n), str(st / n))
        print("前の共有先 ({}) の内容を移しました。".format(prev))
    ga = st / ".gitattributes"
    if not ga.exists():
        write_text(ga, "* -text\n")
    save_config(cfg)
    if args.backend == "git" and args.remote and remote_empty:
        if run(["git", "rev-parse", "--verify", "-q", "HEAD"], cwd=st, check=False).returncode != 0:
            run(["git", "add", "-A"], cwd=st)
            run(["git", "commit", "-q", "-m", "ccshare: init"], cwd=st)
        r = run(["git", "push", "-q", "-u", "origin", "HEAD"], cwd=st, check=False)
        if r.returncode != 0:
            sys.exit("ccshare: 共有先への push に失敗しました:\n{}\n\n{}".format(r.stderr.strip(), REMOTE_HINTS))
    print("初期化しました: ストア={} ({}) デバイス={}".format(st, args.backend, cfg["device"]))


GH_DEFAULT_REPO = "claude-sessions"


def gh(*a, check=True):
    return run([os.environ.get("CCSHARE_GH") or "gh"] + list(a), check=check)


def gh_repo(name):
    """GitHub CLI (gh) で private リポジトリを用意し、git の URL を返す (無ければ作る)。"""
    exe = os.environ.get("CCSHARE_GH") or shutil.which("gh")
    if not exe:
        sys.exit("ccshare: 共有先を自動で用意するには GitHub CLI (gh) が要ります。\n"
                 "  gh をインストールして `gh auth login` するか、共有先の URL / フォルダを指定してください\n"
                 "  (例: setup https://github.com/<user>/claude-sessions)。")
    if gh("auth", "status", check=False).returncode != 0:
        sys.exit("ccshare: gh が GitHub にログインしていません。`gh auth login` を実行してから、もう一度 setup してください。")
    full = name if "/" in name else gh("api", "user", "--jq", ".login").stdout.strip() + "/" + name
    r = gh("repo", "view", full, "--json", "visibility", "--jq", ".visibility", check=False)
    if r.returncode == 0:
        if r.stdout.strip().upper() != "PRIVATE":
            sys.exit("ccshare: {} は private ではありません。セッションにはコードや秘密情報が含まれ得るので、"
                     "private に変更するか、別の名前を指定してください。".format(full))
        print("既存の private リポジトリ {} を使います。".format(full))
    else:
        gh("repo", "create", full, "--private", "--description", "Claude Code conversations and settings (session-sync)")
        print("private リポジトリ {} を作りました。".format(full))
    url = "https://github.com/{}.git".format(full)
    if run(["git", "ls-remote", "--heads", url], check=False).returncode != 0:
        # git が gh のログイン情報を使えるようにする (git の credential helper に gh を登録)
        gh("auth", "setup-git", check=False)
        print("git の認証に gh のログイン情報を使うよう設定しました (gh auth setup-git)。")
    return url


DRIVE_ALIASES = {"onedrive": "OneDrive", "dropbox": "Dropbox", "gdrive": "Google Drive", "googledrive": "Google Drive",
                 "google": "Google Drive", "icloud": "iCloud Drive", "box": "Box"}
STORE_DIR_NAME = "claude-sessions"


def cloud_drives():
    """このデバイスで見つかったクラウドドライブの同期フォルダ: [(種類, パス)]"""
    h = home_dir()
    found = []

    def add(kind, p):
        p = Path(p)
        if p.is_dir() and all(not same_path(str(p), str(q)) for _k, q in found):
            found.append((kind, p))
    for var in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        if os.environ.get(var):
            add("OneDrive", os.environ[var])
    cs = h / "Library" / "CloudStorage"  # macOS (File Provider)
    if cs.is_dir():
        for d in sorted(cs.iterdir()):
            n = d.name
            if n.startswith("OneDrive"):
                add("OneDrive", d)
            elif n.startswith("Dropbox"):
                add("Dropbox", d)
            elif n.startswith("GoogleDrive"):
                for sub in ("My Drive", "マイドライブ"):
                    add("Google Drive", d / sub)
            elif n.startswith("Box"):
                add("Box", d)
    add("iCloud Drive", h / "Library" / "Mobile Documents" / "com~apple~CloudDocs")
    add("iCloud Drive", h / "iCloudDrive")
    for kind, names in (("OneDrive", ["OneDrive"]), ("Dropbox", ["Dropbox"]), ("Box", ["Box"]),
                        ("Google Drive", ["Google Drive", "GoogleDrive", "My Drive"])):
        for n in names:
            add(kind, h / n)
    if is_windows():
        # Google ドライブ パソコン版は G: などのドライブとして見える
        for letter in "DEFGHIJKLMNOPQRSTUVWXYZ":
            for sub in ("My Drive", "マイドライブ"):
                p = Path(letter + ":\\") / sub
                try:
                    add("Google Drive", p)
                except OSError:
                    pass
    return found


def resolve_drive(name):
    kind = DRIVE_ALIASES[name.lower()]
    hits = [p for k, p in cloud_drives() if k == kind]
    if not hits:
        others = ", ".join("{} ({})".format(k, p) for k, p in cloud_drives()) or "なし"
        sys.exit("ccshare: このデバイスで {} の同期フォルダが見つかりませんでした。見つかったもの: {}\n"
                 "  同期フォルダの中のパスを直接指定してください (例: setup \"D:\\OneDrive\\{}\")。".format(
                     kind, others, STORE_DIR_NAME))
    if len(hits) > 1:
        print("{} が複数あるので {} を使います (他: {})。".format(kind, hits[0], ", ".join(map(str, hits[1:]))))
    return str(hits[0] / STORE_DIR_NAME)


def cmd_drives(args):
    drives = cloud_drives()
    if not drives:
        print("クラウドドライブの同期フォルダは見つかりませんでした。同期フォルダの中のパスを setup に直接指定できます。")
    for kind, p in drives:
        alias = next(a for a, k in DRIVE_ALIASES.items() if k == kind)
        print("{:<13} {}  (setup {} で {} を使う)".format(kind, p, alias, Path(p) / STORE_DIR_NAME))


def looks_like_remote(t):
    return bool(re.match(r"^[A-Za-z][\w+.-]*://", t) or re.match(r"^[^/\\\s]+@[^/\\\s]+:", t))


def cmd_setup(args):
    """初期設定をまとめて行う: 共有先の用意 -> init -> 1台目なら push / 2台目以降なら pull -> 自動同期オン。"""
    cfg = load_json(ccshare_dir() / "config.json", {}) or {}
    t = args.target
    if not t and cfg.get("store"):
        print("このデバイスは設定済みです (共有先: {})。共有先を変えるときは URL を指定してください。".format(
            run(["git", "config", "--get", "remote.origin.url"], cwd=cfg["store"], check=False).stdout.strip()
            or cfg["store"]))
    else:
        init = argparse.Namespace(store=None, backend="git", remote=None, device=args.device,
                                  ssh_key=args.ssh_key, ca_cert=args.ca_cert)
        if not t:
            init.remote = gh_repo(args.name or GH_DEFAULT_REPO)
        elif t.lower() in DRIVE_ALIASES:
            init.backend, init.store = "folder", resolve_drive(t)
        elif looks_like_remote(t):
            init.remote = t
        elif not Path(t).expanduser().exists() and re.fullmatch(r"[\w.-]+/[\w.-]+", t):
            init.remote = gh_repo(t)  # owner/repo
        else:
            init.backend, init.store = "folder", t
        cmd_init(init)
        cfg = load_config()
        try:
            store_fetch(cfg)
        except RuntimeError as e:
            # 暗号化した共有先で、このデバイスに鍵がまだない
            print(str(e))
            if not args.no_auto:
                cmd_auto(argparse.Namespace(state="on"))
            return
        sync = argparse.Namespace(project=None, all=False, no_settings=False, quiet_hook=False)
        projects = store_path(cfg) / "projects"
        if store_config_empty(cfg) and not (projects.is_dir() and any(projects.iterdir())):
            print("共有先は空なので、このデバイスの設定とセッションを送ります (1台目)。")
            cmd_push(argparse.Namespace(cmd="push", **vars(sync)))
        else:
            print("共有先にデータがあるので、取り込みます (2台目以降)。")
            cmd_pull(argparse.Namespace(cmd="pull", **vars(sync)))
    if not args.no_auto:
        cmd_auto(argparse.Namespace(state="on"))


def cmd_link(args):
    cfg = load_config()
    store_fetch(cfg)
    link_project(cfg, args.path or os.getcwd(), args.key)
    store_commit(cfg, "ccshare: link from {}".format(device_id(cfg)))


def sync_user_mcp(cfg, state, push):
    """全作業フォルダ共通 (user スコープ) の MCP サーバ。items add mcp で有効にしたときだけ。"""
    if not linked_items(cfg)["mcp"]:
        return []
    try:
        if push:
            n, conflicts = push_mcp(cfg, state)
            return [l.strip() for l in mcp_lines(n, [], conflicts, "全作業フォルダ共通", pushed=True)]
        return [l.strip() for l in mcp_lines(*pull_mcp(cfg, state), label="全作業フォルダ共通")]
    except RuntimeError as e:
        return [str(e)]


def cmd_push(args):
    cfg = load_config()
    store_fetch(cfg)
    state = load_state()
    st = store_path(cfg)
    if not args.no_settings:
        if store_config_empty(cfg) or state.get("settings_base") == config_hash(cfg):
            push_settings(cfg)
            state["settings_base"] = config_hash(cfg)
            print("設定を送信しました。")
        else:
            print("設定は送信しませんでした: 別のデバイスで更新されています。先に pull してください。")
        print("\n".join(sync_user_mcp(cfg, state, push=True)))
    for key, root in target_projects(cfg, args):
        link_project(cfg, root, key, quiet=True)
        print("\n".join(push_project(cfg, state, key, root)))
    save_state(state)
    store_commit(cfg, "ccshare: push from {} at {}".format(device_id(cfg), now()))


def cmd_pull(args):
    cfg = load_config()
    store_fetch(cfg)
    state = load_state()
    if not args.no_settings:
        pull_settings(cfg)
        state["settings_base"] = config_hash(cfg)
        print("\n".join(sync_user_mcp(cfg, state, push=False)))
    for key, root in target_projects(cfg, args):
        lines, _n = pull_project(cfg, state, key, root)
        print("\n".join(lines))
        report_verify(key, root, store_path(cfg))
    save_state(state)


def cmd_verify(args):
    cfg = load_config()
    store_fetch(cfg)
    ok = True
    for key, root in target_projects(cfg, args):
        print("[{}] {}".format(key, root))
        ok = report_verify(key, root, store_path(cfg), limit=200) and ok
    sys.exit(0 if ok else 1)


def cmd_list(args):
    cfg = load_config()
    store_fetch(cfg)
    for key, root in target_projects(cfg, args):
        st = store_path(cfg) / "projects" / safe_key(key) / "sessions"
        print("[{}] {}".format(key, root))
        rows = []
        for f in stored_sessions(st).values():
            text = read_stored(f)
            last = ""
            for line in reversed(text.splitlines()):
                m = re.search(r'"timestamp":"([^"]+)"', line)
                if m:
                    last = m.group(1)[:16].replace("T", " ")
                    break
            rows.append((last, f.stem, PathMapper(root).to_local(session_title(text))))
        for last, sid, title in sorted(rows, reverse=True)[: args.limit]:
            print("  {}  {}  {}".format(last, sid, title))
        print("  再開: claude --resume <ID>  (この作業フォルダのディレクトリで)")
        print("  デスクトップアプリで再開: /session-sync:open <ID>  (取り込み済みのもの)")


def dir_size(p):
    p = Path(p)
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) if p.is_dir() else 0


def human(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return "{:.0f} {}".format(n, unit) if unit == "B" else "{:.1f} {}".format(n, unit)
        n /= 1024.0


def session_last_time(f):
    text = read_stored(f)
    for line in reversed(text.splitlines()):
        m = re.search(r'"timestamp":"([^"]+)"', line)
        if m:
            try:
                return datetime.datetime.fromisoformat(m.group(1).replace("Z", "+00:00"))
            except ValueError:
                break
    f = f if f.exists() else part_files(f)[-1]
    return datetime.datetime.fromtimestamp(f.stat().st_mtime, datetime.timezone.utc)


def cmd_status(args):
    cfg = load_config()
    print("デバイス: {} ({})".format(cfg["device"], os_name()))
    print("ストア:   {} [{}]".format(cfg["store"], cfg.get("backend")))
    enc = store_encryption(cfg)
    print("暗号化:   {}".format(("オン (鍵の指紋 {}{})".format(enc.get("key_id"), "" if load_key() else ", このデバイスに鍵なし"))
                              if enc else "オフ"))
    if enc and not load_key():
        print("このデバイスに鍵がないため、共有先の中身は表示できません (/session-sync:encrypt import で取り込めます)。")
        return
    st = store_path(cfg)
    print("Claude:   {}".format(claude_dir()))
    print("秘密情報: {}".format({"mask": "伏せ字にして送る", "warn": "警告のみ", "block": "含むセッションは送らない"}[secret_mode(cfg)]))
    repo = repo_path(cfg)
    total = dir_size(repo)
    print("共有先の手元コピー: {} (うち git の履歴 {})".format(human(total), human(dir_size(repo / ".git"))))
    print("セッションと一緒に共有: " + ", ".join("{} {}".format(k, "オン" if v else "オフ") for k, v in linked_items(cfg).items()))
    projects, sessions = exclusions(cfg)
    for key, root in cfg.get("projects", {}).items():
        if key in projects:
            print("  {} -> {} (同期から除外)".format(key, root))
            continue
        sd = st / "projects" / safe_key(key) / "sessions"
        n = len(stored_sessions(sd))
        ex = len(sessions.get(key, ()))
        print("  {} -> {} (ローカル {} 件 / 共有先 {} 件, {}{})".format(
            key, root, len(local_sessions(root)), n, human(dir_size(sd)), ", 除外 {} 件".format(ex) if ex else ""))


ITEM_DESC = {"plans": "プランモードのプラン", "file-history": "編集前のスナップショット (チェックポイントの復元)",
             "mcp": "MCP サーバの設定 (秘密の値は送らない)"}


def set_item(cfg, opts, name, on):
    """共有項目をオン・オフする (opts は共有先の ccshare.json の中身。保存は呼び出し側)。
    オフにしたものは共有先から消す。戻り値: 表示用の文"""
    name = (name or "").strip().strip("/\\")
    if name in LINKED_ITEMS:
        opts["linked_items"] = dict(opts.get("linked_items", {}), **{name: bool(on)})
        if not on:
            remove_linked_data(cfg, name)
    else:
        if not name or name in NEVER_ITEMS or re.search(r"[/\\]|^\.\.?$", name):
            raise RuntimeError("{} は共有できません (~/.claude 直下のファイル名かフォルダ名を指定してください)".format(name))
        if name in CONFIG_ITEMS:
            if not on:
                raise RuntimeError("{} は既定の共有項目なので外せません。".format(name))
            return "{} は既定で共有しています。".format(name)
        extra = [i for i in opts.get("extra_items", []) if i != name]
        if on:
            extra.append(name)
        else:
            d = store_path(cfg) / "config" / name
            if d.exists():
                shutil.rmtree(d) if d.is_dir() else d.unlink()
        opts["extra_items"] = extra
    return "{} を{}".format(name, "共有します。" if on else "共有しないようにしました (共有先からも削除)。")


def cmd_items(args):
    """共有する設定項目の確認・追加・削除。ストアに保存されるので全デバイスで共通になる。"""
    cfg = load_config()
    store_fetch(cfg)
    opts = store_options(cfg)
    if args.action in ("add", "remove"):
        set_item(cfg, opts, args.name, args.action == "add")
        save_json(store_path(cfg) / "ccshare.json", opts)
        store_commit(cfg, "ccshare: items {} {} from {}".format(args.action, args.name, device_id(cfg)))
    extra = opts.get("extra_items", [])
    print("既定: " + ", ".join(CONFIG_ITEMS))
    print("追加: " + (", ".join(extra) or "(なし)"))
    rest = [i for i in OPTIONAL_ITEMS if i not in extra]
    if rest:
        print("追加できる例: " + ", ".join(rest))
    for name, on in linked_items(cfg).items():
        print("{}: {} ({})".format(name, "共有する" if on else "共有しない", ITEM_DESC[name]))


def remove_linked_data(cfg, name):
    """items remove で外した項目を共有先から消す (各デバイスの手元のものは消さない)。"""
    st = store_path(cfg)
    if name == "mcp":
        targets = [st / "mcp.json"] + list((st / "projects").glob("*/mcp.json"))
    else:
        targets = list((st / "projects").glob("*/" + name))
    for t in targets:
        if t.is_dir():
            shutil.rmtree(t)
        elif t.exists():
            t.unlink()


def resolve_project(cfg, target):
    """パスかキーから作業フォルダのキーとルートを求める。"""
    if target and not Path(target).expanduser().is_dir():
        if target in cfg.get("projects", {}) or (store_path(cfg) / "projects" / safe_key(target)).is_dir():
            return target, cfg.get("projects", {}).get(target)
        sys.exit("ccshare: 作業フォルダ {} が見つかりません (パスか、status に出るキーを指定してください)".format(target))
    path = Path(target).expanduser() if target else None
    key, root = find_project(cfg, path)
    if key:
        return key, root
    key = default_project_key(path)
    if not key:
        sys.exit("ccshare: git リポジトリの外です。作業フォルダのパスかキーを指定してください。")
    top = run(["git", "rev-parse", "--show-toplevel"], cwd=path or os.getcwd(), check=False).stdout.strip()
    return key, str(Path(top).resolve())


def resolve_session(cfg, key, root, target):
    """セッション ID (先頭の数文字でもよい) を求める。省略時はこの作業フォルダで最後に更新したセッション (今のセッション)。"""
    local = local_sessions(root) if root else {}
    if not target:
        if not local:
            sys.exit("ccshare: この作業フォルダのセッションが見つかりません。セッション ID を指定してください。")
        return max(local.items(), key=lambda kv: kv[1][0].stat().st_mtime)[0]
    ids = set(local) | set(stored_sessions(project_store(cfg, key) / "sessions"))
    if target in ids:
        return target
    hits = sorted(i for i in ids if i.startswith(target))
    if len(hits) == 1:
        return hits[0]
    if not hits:
        return target  # まだどこにも無い ID でも、先に除外しておける
    sys.exit("ccshare: {} に当てはまるセッションが複数あります: {}".format(target, ", ".join(hits[:10])))


def set_excluded(cfg, opts, key, sid=None, excluded=True, root=None):
    """作業フォルダ (sid なし) かセッションを同期から外す / 戻す (保存は呼び出し側)。外したものは共有先から消す。
    戻り値: 表示用の文"""
    ex = opts.setdefault("exclude", {})
    if sid is None:
        cur = set(ex.get("projects", []))
        ex["projects"] = sorted(cur | {key} if excluded else cur - {key})
        label = "作業フォルダ {}".format(key)
    else:
        cur = set(ex.get("sessions", {}).get(key, []))
        cur = cur | {sid} if excluded else cur - {sid}
        ex.setdefault("sessions", {})[key] = sorted(cur)
        if not cur:
            del ex["sessions"][key]
        title = ""
        if root:
            have = local_sessions(root)
            if sid in have:
                title = session_title(read_text(have[sid][0]))
        label = "セッション {}{}".format(sid, " ({})".format(title) if title else "")
    if not excluded:
        return "同期に戻しました: {}。次の push で送ります。".format(label)
    if sid is None:
        pd = project_store(cfg, key)
        gone = pd.is_dir()
        if gone:
            shutil.rmtree(pd)
    else:
        gone = purge_session(cfg, key, sid)
    return "同期から除外しました: {}。{}手元のデータはそのままです。".format(
        label, "共有先からは削除しました。" if gone else "")


def cmd_exclude(args):
    """作業フォルダ・セッションを同期から外す / 戻す。共有先に保存されるので全デバイスで共通。手元のセッションは消さない。"""
    cfg = load_config()
    store_fetch(cfg)
    if args.what:
        opts = store_options(cfg)
        key, root = resolve_project(cfg, args.target if args.what == "project" else args.project)
        sid = resolve_session(cfg, key, root, args.target) if args.what == "session" else None
        print(set_excluded(cfg, opts, key, sid, excluded=args.cmd == "exclude", root=root))
        save_json(store_path(cfg) / "ccshare.json", opts)
        store_commit(cfg, "ccshare: {} {} from {}".format(args.cmd, args.what, device_id(cfg)))
    projects, sessions = exclusions(cfg)
    print("除外している作業フォルダ: " + (", ".join(sorted(projects)) or "(なし)"))
    print("除外しているセッション:" + ("" if any(sessions.values()) else " (なし)"))
    for key, sids in sorted(sessions.items()):
        for sid in sorted(sids):
            print("  [{}] {}".format(key, sid))


def cmd_secrets(args):
    """セッションを送るときの秘密情報の扱い。共有先に保存されるので全デバイスで共通。"""
    cfg = load_config()
    store_fetch(cfg)
    if args.mode:
        opts = store_options(cfg)
        opts["secrets"] = args.mode
        save_json(store_path(cfg) / "ccshare.json", opts)
        store_commit(cfg, "ccshare: secrets {} from {}".format(args.mode, device_id(cfg)))
    mode = secret_mode(cfg)
    print("秘密情報の扱い: {} ({})".format(mode, {"mask": "見つけた値を [REDACTED:種類] に置き換えて送る",
                                            "warn": "そのまま送り、警告だけ出す",
                                            "block": "含むセッションは送らない"}[mode]))
    print("検出する種類: " + ", ".join(k for k, _ in SECRET_PATTERNS) + ", パスワード等の代入")


def cmd_slim(args):
    """共有先に送るコピーで削るもの。共有先に保存されるので全デバイスで共通。手元のセッションは書き換えない。"""
    cfg = load_config()
    store_fetch(cfg)
    if args.what:
        if args.state is None:
            sys.exit("ccshare: on か off を指定してください (例: slim images on)")
        opts = store_options(cfg)
        opts["slim"] = dict(opts.get("slim", {}), **{args.what: args.state == "on"})
        save_json(store_path(cfg) / "ccshare.json", opts)
        store_commit(cfg, "ccshare: slim {} {} from {}".format(args.what, args.state, device_id(cfg)))
    o = slim_options(cfg)
    onoff = lambda b: "オン" if b else "オフ"
    print("フックの出力を {} 文字に切り詰める (hooks): {}".format(HOOK_KEEP, onoff(o["hooks"])))
    print("画像を省く (images): {}".format(onoff(o["images"])))
    print("次の push から、変更したセッションも含めて送り直します。")


def cmd_prune(args):
    """共有先から古いセッションを外す (各デバイスの手元のセッションは消さない)。--squash で git の履歴も作り直して容量を減らす。"""
    cfg = load_config()
    store_fetch(cfg)
    st = store_path(cfg)
    if args.older_than is None and not args.squash:
        sys.exit("ccshare: --older-than <日数> か --squash を指定してください。")
    targets = []
    if args.older_than is not None:
        limit = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=args.older_than)
        for pd in sorted((st / "projects").glob("*")) if (st / "projects").is_dir() else []:
            for _sid, f in sorted(stored_sessions(pd / "sessions").items()):
                if session_last_time(f) < limit:
                    size = stored_size(f) + dir_size(f.with_suffix(""))
                    targets.append((pd, f, size))
    freed = sum(t[2] for t in targets)
    print("{} 日より前のセッション: {} 件 ({})".format(args.older_than, len(targets), human(freed))
          if args.older_than is not None else "古いセッションの整理はしません。")
    for pd, f, size in targets[:50]:
        print("  {}  {}  {}".format(pd.name, f.stem, human(size)))
    repo = repo_path(cfg)
    if args.squash:
        print("git の履歴を作り直します (現在 {})。他のデバイスは次の同期で自動的に合わせます。".format(
            human(dir_size(repo / ".git"))))
    if args.dry_run:
        print("(確認のみ。実行するには --dry-run を外してください)")
        return
    for pd, f, _size in targets:
        pruned = load_json(pd / "pruned.json", {})
        pruned[f.stem] = now()
        save_json(pd / "pruned.json", pruned)
        remove_stored(f)
        for d in (f.with_suffix(""), pd / "file-history" / f.stem):
            if d.is_dir():
                shutil.rmtree(d)
    store_commit(cfg, "ccshare: prune from {} at {}".format(device_id(cfg), now()))
    if args.squash and git_store(cfg):
        opts = store_options(cfg)
        opts["history_epoch"] = str(uuid.uuid4())
        save_json(st / "ccshare.json", opts)
        store_commit(cfg, "ccshare: new history epoch")
        squash_history(cfg, "ccshare: squashed history" if store_encryption(cfg)
                       else "ccshare: squashed history ({}, {})".format(device_id(cfg), now()))


def squash_history(cfg, message):
    """git の履歴を今の中身 1 つのコミットにまとめ、共有先へ強制 push する (元に戻せない)。"""
    repo = repo_path(cfg)
    new = run(["git", "commit-tree", "HEAD^{tree}", "-m", message], cwd=repo).stdout.strip()
    run(["git", "reset", "-q", "--hard", new], cwd=repo)
    if store_has_remote(repo):
        r = run(["git", "push", "-q", "--force", "-u", "origin", "HEAD"], cwd=repo, check=False)
        if r.returncode != 0:
            sys.exit("ccshare: 作り直した履歴の push に失敗しました (ブランチ保護で強制 push が禁止されていないか確認):\n"
                     + r.stderr.strip())
    run(["git", "reflog", "expire", "--expire=now", "--all"], cwd=repo, check=False)
    run(["git", "gc", "-q", "--prune=now"], cwd=repo, check=False)
    print("履歴を作り直しました。手元のコピー: {}".format(human(dir_size(repo))))


# ---------------------------------------------------------------- 選択式の切り替え (/session-sync:choose)

def quick_title(p):
    """セッションのタイトル (AI が付けた題名、無ければ最初の依頼)。全行を JSON として読まずに探す。"""
    title, prompt = None, None
    try:
        files = [p] if p.exists() else part_files(p)
        for f in files:
            with open(f, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if prompt is None and '"type":"user"' in line.replace(" ", "") and '"isMeta":true' not in line:
                        try:
                            c = json.loads(line).get("message", {}).get("content")
                            if isinstance(c, str) and not c.startswith("<"):
                                prompt = c
                        except ValueError:
                            pass
                    if '-title"' in line or '"summary"' in line:
                        try:
                            d = json.loads(line)
                            title = d.get("aiTitle") or d.get("customTitle") or d.get("summary") or title
                        except ValueError:
                            pass
    except OSError:
        pass
    return (title or prompt or "").strip().replace("\n", " ")[:80]


def tail_time(p):
    """セッションの最後の timestamp (ファイルの末尾だけ読む)。"""
    files = [p] if p.exists() else part_files(p)
    if not files:
        return ""
    try:
        with open(files[-1], "rb") as fh:
            fh.seek(0, 2)
            fh.seek(max(0, fh.tell() - 65536))
            tail = fh.read().decode("utf-8", "replace")
    except OSError:
        return ""
    for line in reversed(tail.splitlines()):
        i = line.find('"timestamp":"')
        if i >= 0:
            return line[i + 13:i + 29].replace("T", " ")
    return ""


def local_projects(cfg):
    """このデバイスで Claude Code を使ったフォルダを、作業フォルダごとにまとめる。
    {キー: {"key", "root", "count": セッションの数}}。フォルダが消えているものは除く。"""
    pdir = claude_dir() / "projects"
    out = {}
    seen = {}
    for d in sorted(pdir.iterdir()) if pdir.is_dir() else []:
        files = sorted(d.glob("*.jsonl"), key=lambda f: f.stat().st_mtime, reverse=True) if d.is_dir() else []
        cwd = next((c for c in (first_cwd(f) for f in files[:5]) if c), None)
        if not cwd or not Path(cwd).is_dir():
            continue
        key, root = find_project(cfg, cwd)
        if not key:
            top = run(["git", "rev-parse", "--show-toplevel"], cwd=cwd, check=False).stdout.strip()
            root = str(Path(top or cwd).resolve())
            if root not in seen:
                seen[root] = (git_remote_key(root) if top else None) or Path(root).name
            key = seen[root]
        e = out.setdefault(key, {"key": key, "root": root, "count": 0})
        e["count"] += len(files)
    return out


def pull_pick(cfg, key):
    """このデバイスで、選んだセッションだけを取り込む作業フォルダなら、そのセッション ID の集合。すべて取り込むなら None。"""
    pick = cfg.get("pull", {})
    return set(pick[key]) if key in pick else None


def project_devices(cfg, key):
    """各デバイスでのフォルダ: {デバイス名: {"path", "os"}} (push / link のたびに共有先の project.json に記録される)"""
    info = load_json(project_store(cfg, key) / "project.json", {})
    devs = info.get("devices", {}) if isinstance(info, dict) else {}
    return {d: v for d, v in devs.items() if isinstance(v, dict) and v.get("path")}


def home_relative(path, home=None):
    """別のデバイスのフォルダを、ホームからの相対パスの部品にする。ホームの外なら最後の名前だけ。
    例: C:\\Users\\me\\Git\\app -> [Git, app]、/Users/me/work/app -> [work, app]、/srv/app -> [app]"""
    split = lambda p: [x for x in re.split(r"[\\/]+", str(p)) if x]
    parts = split(path)
    if home:
        h = split(home)
        if len(parts) > len(h) and [x.lower() for x in parts[:len(h)]] == [x.lower() for x in h]:
            return parts[len(h):]
    for i, x in enumerate(parts[:-2]):
        if x.lower() in ("users", "home"):
            return parts[i + 2:]
    return parts[-1:]


def suggest_root(cfg, key):
    """まだリンクしていない作業フォルダを取り込むときの、このデバイスでのフォルダの候補。
    ほかのデバイスと同じホームからの相対位置を優先し、そこに同じ作業フォルダの git があればそれを選ぶ。"""
    cands = []
    for _dev, v in sorted(project_devices(cfg, key).items()):
        rel = home_relative(v["path"], v.get("home"))
        if rel:
            c = home_dir().joinpath(*rel)
            if c not in cands:
                cands.append(c)
    for c in cands:
        if c.is_dir() and git_remote_key(str(c)) == key:
            return str(c)
    for c in cands:
        if not c.exists() or (c.is_dir() and not find_project(cfg, c)[0]):
            return str(c)
    return str(home_dir() / (key.rstrip("/").split("/")[-1] or safe_key(key)))


def project_mode(opts, key, known):
    """全デバイス共通の共有のしかた: all (すべてのセッション) / some (選んだセッションだけ) / none (共有しない)。
    known: このデバイスでリンク済みか、共有先にあるか"""
    if key in opts.get("exclude", {}).get("projects", []):
        return "none"
    if key in opts.get("only", {}):
        return "some"
    return "all" if known else "none"


def project_list(cfg):
    """このデバイスの作業フォルダ (まだ共有していないものも)・共有先にある・除外している作業フォルダをまとめる。"""
    linked = cfg.get("projects", {})
    opts = store_options(cfg)
    excluded = exclusions(cfg)[0]
    local = local_projects(cfg)
    keys = dict.fromkeys(linked)
    pdir = store_path(cfg) / "projects"
    if pdir.is_dir():
        for d in sorted(pdir.iterdir()):
            info = load_json(d / "project.json", None)
            if isinstance(info, dict) and info.get("key"):
                keys.setdefault(info["key"])
    for k in sorted(excluded):
        keys.setdefault(k)
    for k in sorted(local):
        keys.setdefault(k)
    out = []
    for key in keys:
        sd = project_store(cfg, key) / "sessions"
        known = key in linked or project_store(cfg, key).is_dir()
        root = linked.get(key) or local.get(key, {}).get("root")
        devs = project_devices(cfg, key)
        out.append({"key": key, "root": root,
                    "linked": key in linked, "local": local.get(key, {}).get("count", 0),
                    "devices": {d: v["path"] for d, v in devs.items()},
                    "pull": None if key not in linked else ("selected" if key in cfg.get("pull", {}) else "all"),
                    "suggest": None if root or not devs else suggest_root(cfg, key),
                    "mode": project_mode(opts, key, known), "selected": len(opts.get("only", {}).get(key, [])),
                    "excluded": key in excluded, "shared": len(stored_sessions(sd)), "size": human(dir_size(sd)),
                    "excluded_sessions": len(excluded_sessions(cfg, key)),
                    "sections": sorted(set(stored_sections(cfg, key).values()))})
    # このデバイスにあるものを先に、共有しているものを先に
    out.sort(key=lambda p: (not p["root"], p["mode"] == "none"))
    return out


def project_root(cfg, key, roots=None):
    """作業フォルダのこのデバイスでのフォルダ (リンク済み → 画面から渡されたもの → このデバイスのセッションから探す)。"""
    root = cfg.get("projects", {}).get(key) or (roots or {}).get(key)
    if root and Path(root).is_dir():
        return root
    return local_projects(cfg).get(key, {}).get("root")


def session_list(cfg, key, root=None):
    root = root or project_root(cfg, key)
    local = local_sessions(root) if root else {}
    stored = stored_sessions(project_store(cfg, key) / "sessions")
    excluded = excluded_sessions(cfg, key)
    opts = store_options(cfg)
    mode = project_mode(opts, key, key in cfg.get("projects", {}) or project_store(cfg, key).is_dir())
    only = set(opts.get("only", {}).get(key, []))
    pick = pull_pick(cfg, key)
    names = stored_sections(cfg, key)
    rows = []
    for sid in set(local) | set(stored) | excluded | only:
        lp = local.get(sid, (None,))[0]
        sp = stored.get(sid)
        src = lp or sp
        on = (sid not in excluded) if mode == "all" else (sid in only or conflict_base(sid) in only) if mode == "some" else False
        rows.append({
            "id": sid,
            "title": quick_title(src) if src else "",
            "last": tail_time(src) if src else "",
            "local": lp is not None,
            "shared": sp is not None,
            "excluded": sid in excluded,
            "on": on,
            "pick": lp is not None or (pick is not None and sid in pick) or (pick is None and key in cfg.get("projects", {})),
            "size": human(lp.stat().st_size if lp else stored_size(sp)) if src else "",
            "section": (section_name(sid) if lp is not None else None) or names.get(sid),
        })
    rows.sort(key=lambda r: r["last"], reverse=True)
    linked = key in cfg.get("projects", {})
    return {"key": key, "root": root, "mode": mode, "sessions": rows,
            "pull": None if not linked else ("selected" if pick is not None else "all"),
            "devices": {d: v["path"] for d, v in project_devices(cfg, key).items()},
            "suggest": None if root else suggest_root(cfg, key)}


def desktop_dir():
    """Claude デスクトップアプリのデータのフォルダ (無ければ None)。"""
    d = os.environ.get("CCSHARE_DESKTOP_DIR")
    if d:
        return Path(d)
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA") or home_dir() / "AppData" / "Roaming")
    elif sys.platform == "darwin":
        base = home_dir() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or home_dir() / ".config")
    d = base / "Claude"
    return d if d.is_dir() else None


def desktop_sections():
    """デスクトップアプリの左の一覧の「セクション」を読む (読むだけで、書き換えない)。
    アプリの公開されていない保存形式 (claude_desktop_config.json の preferences."dframe-group-scopes" と
    claude-code-sessions/*/*/local_*.json) なので、読めなければ空を返す。
    戻り値: ([{"id", "name"}...], {Claude Code のセッション ID: セクションの id})"""
    d = desktop_dir()
    if not d:
        return [], {}
    try:
        prefs = json.loads((d / "claude_desktop_config.json").read_text(encoding="utf-8")).get("preferences") or {}
    except (OSError, ValueError, AttributeError):
        return [], {}
    scopes = prefs.get("dframe-group-scopes")
    if not isinstance(scopes, dict):
        return [], {}
    blocks = [scopes] if "groups" in scopes else [v for v in scopes.values() if isinstance(v, dict)]
    groups, assigned = [], {}
    for b in blocks:
        for g in b.get("groups") or []:
            if isinstance(g, dict) and g.get("id") and g.get("mode", "code") == "code" and all(x["id"] != g["id"] for x in groups):
                groups.append({"id": g["id"], "name": str(g.get("name") or g["id"])})
        for k, v in (b.get("assignments") or {}).items():
            if isinstance(k, str) and k.startswith("code:") and isinstance(v, str):
                assigned[k[5:]] = v
    if not assigned:
        return groups, {}
    # アプリのセッション ID (local_...) を Claude Code のセッション ID に直す
    out = {}
    for f in (d / "claude-code-sessions").glob("*/*/local_*.json"):
        try:
            info = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(info, dict):
            continue
        app_id = str(info.get("sessionId") or f.stem)
        gid = assigned.get(app_id) or assigned.get("local_" + app_id) or assigned.get(f.stem)
        cli = info.get("cliSessionId")
        if gid and isinstance(cli, str) and cli:
            out[cli] = gid
    return groups, out


_section_cache = None


def section_name(sid):
    """このデバイスのデスクトップアプリで、セッションが入っているセクションの名前 (無ければ None)。"""
    global _section_cache
    if _section_cache is None:
        groups, owner = desktop_sections()
        names = {g["id"]: g["name"] for g in groups}
        _section_cache = {k: names[v] for k, v in owner.items() if v in names}
    return _section_cache.get(sid) or _section_cache.get(conflict_base(sid) or "")


def section_list(cfg):
    """デスクトップアプリのセクションごとに、このデバイスのセッションをまとめる (設定画面の「セクションごと」の表示用)。
    {"found": セクションを読めたか, "sections": [{"id", "name", "sessions": [session_list の行 + "key"]}]}"""
    groups, owner = desktop_sections()
    if not groups:
        return {"found": False, "sections": []}
    rows = {g["id"]: [] for g in groups}
    for key, e in local_projects(cfg).items():
        ids = set(local_sessions(e["root"]))
        if not ids & set(owner):
            continue
        for r in session_list(cfg, key, e["root"])["sessions"]:
            gid = owner.get(r["id"])
            if gid in rows:
                rows[gid].append(dict(r, key=key))
    out = []
    for g in groups:
        ss = sorted(rows[g["id"]], key=lambda r: r["last"], reverse=True)
        out.append({"id": g["id"], "name": g["name"], "sessions": ss})
    return {"found": True, "sections": out}


def choices_state(cfg):
    opts = store_options(cfg)
    extra = opts.get("extra_items", [])
    items = [{"name": n, "on": on, "desc": ITEM_DESC[n]} for n, on in linked_items(cfg).items()]
    items += [{"name": n, "on": n in extra, "desc": "~/.claude/" + n} for n in dict.fromkeys(OPTIONAL_ITEMS + extra)]
    return {"device": cfg.get("device"), "always_shared": CONFIG_ITEMS, "items": items, "projects": project_list(cfg)}


def apply_changes(cfg, body):
    """{"items": {名前: bool},
        "projects": {キー: "all" (すべてのセッションを共有) / "none" (共有しない)。true/false は除外するかの旧形式},
        "sessions": [{"key", "id", "share": 共有するか}] ("excluded" も可),
        "roots": {キー: このデバイスでのフォルダ} (まだリンクしていない作業フォルダ用、省略可)}
    新しく共有を始めた作業フォルダ・セッションは、このデバイスからすぐに送る。"""
    store_fetch(cfg)
    opts = store_options(cfg)
    roots = body.get("roots") or {}
    # 途中で失敗して一部だけ反映されないよう、先に確かめる
    for name, on in (body.get("items") or {}).items():
        if on:
            set_item(cfg, json.loads(json.dumps(opts)), name, True)  # 名前の確認だけ (オンにするだけなら何も消さない)
        elif name in CONFIG_ITEMS:
            raise RuntimeError("{} は既定の共有項目なので外せません。".format(name))
    for s in body.get("sessions") or []:
        if not s.get("id") or not s.get("key"):
            raise RuntimeError("セッションの ID がありません: {}".format(s))
    msgs = []
    to_push = {}
    only = opts.setdefault("only", {})

    def known(key):
        return key in cfg.get("projects", {}) or project_store(cfg, key).is_dir()

    def start_sharing(key):
        """このデバイスのフォルダをリンクして、保存のあとで送る。"""
        root = project_root(cfg, key, roots)
        if not root:
            return
        if key not in cfg.get("projects", {}):
            link_project(cfg, root, key, quiet=True)
            msgs.append("このデバイスの {} をリンクしました。".format(root))
        to_push[key] = root

    def unexclude(key):
        cur = opts.get("exclude", {}).get("projects", [])
        if key in cur:
            msgs.append(set_excluded(cfg, opts, key, None, False))

    for name, on in (body.get("items") or {}).items():
        msgs.append(set_item(cfg, opts, name, bool(on)))
    for key, v in (body.get("projects") or {}).items():
        share = v == "all" if isinstance(v, str) else not v
        only.pop(key, None)
        if share:
            unexclude(key)
            start_sharing(key)
            msgs.append("作業フォルダ {} のすべてのセッションを共有します。".format(key))
        else:
            msgs.append(set_excluded(cfg, opts, key, None, True))
            to_push.pop(key, None)
    for s in body.get("sessions") or []:
        key = s["key"]
        share = bool(s["share"]) if "share" in s else not s.get("excluded")
        root = project_root(cfg, key, roots)
        sid = resolve_session(cfg, key, root, s["id"])
        mode = project_mode(opts, key, known(key))
        if mode == "all":
            msgs.append(set_excluded(cfg, opts, key, sid, not share, root=root))
            if share:
                start_sharing(key)
        elif share:
            if mode == "none":
                unexclude(key)
                only[key] = []
            only[key] = sorted(set(only[key]) | {sid})
            ex = opts.get("exclude", {}).get("sessions", {})
            if sid in ex.get(key, []):
                set_excluded(cfg, opts, key, sid, False)
            msgs.append("共有します: セッション {}".format(sid))
            start_sharing(key)
        elif mode == "some" and sid in only[key]:
            only[key] = sorted(set(only[key]) - {sid})
            purge_session(cfg, key, sid)
            msgs.append("共有をやめました: セッション {}。共有先からは削除しました。手元のデータはそのままです。".format(sid))
            if not only[key]:
                del only[key]
                msgs.append(set_excluded(cfg, opts, key, None, True))
                to_push.pop(key, None)
    if not only:
        del opts["only"]
    to_pull = {}
    for pr in body.get("pull") or []:
        key = pr["key"]
        root = cfg.get("projects", {}).get(key)
        new_link = not root
        if not root:
            want = pr.get("root") or suggest_root(cfg, key)
            path = Path(want).expanduser()
            if not path.is_absolute():
                raise RuntimeError("取り込み先のフォルダは絶対パスで指定してください: {}".format(want))
            other, _r = find_project(cfg, path)
            if other and other != key:
                raise RuntimeError("{} はすでに {} のフォルダとしてリンクしています。".format(path, other))
            if not path.exists():
                path.mkdir(parents=True)
                msgs.append("フォルダを作りました: {}".format(path))
            link_project(cfg, str(path), key, quiet=True)
            root = cfg["projects"][key]
            msgs.append("{} を {} に取り込みます。".format(key, root))
        # all: true = 新しいセッションもすべて取り込む / false = 選んだセッションだけ。省略時は、今回リンクしたなら選んだセッションだけ、
        # もともとリンクしていたなら今のまま
        pulls = cfg.setdefault("pull", {})
        mode = pr.get("all")
        if mode is None:
            mode = key not in pulls and not new_link
        if mode:
            pulls.pop(key, None)
        else:
            pulls[key] = sorted(set(pulls.get(key, [])) | set(pr.get("sessions") or []))
        if not pulls:
            cfg.pop("pull", None)
        save_config(cfg)
        to_pull[key] = root
    if to_pull:
        state = load_state()
        for key, root in to_pull.items():
            lines, _n = pull_project(cfg, state, key, root)
            msgs.extend(lines)
        save_state(state)
    if msgs:
        save_json(store_path(cfg) / "ccshare.json", opts)
        if to_push:
            state = load_state()
            for key, root in to_push.items():
                msgs.extend(push_project(cfg, state, key, root))
            save_state(state)
        store_commit(cfg, "ccshare: settings from {}".format(device_id(cfg)))
    return msgs


def cmd_choices(args):
    """今の共有の状態を JSON で出す (選択肢を作るため)。--project を付けるとその作業フォルダのセッションの一覧。"""
    cfg = load_config()
    store_fetch(cfg)
    if args.sections:
        out = section_list(cfg)
    elif args.project:
        key = args.project
        if key not in cfg.get("projects", {}) and not project_store(cfg, key).is_dir() and not project_root(cfg, key):
            key, _root = resolve_project(cfg, args.project)
        out = session_list(cfg, key)
        out["total"] = len(out["sessions"])
        out["sessions"] = out["sessions"][: args.limit]
    else:
        out = choices_state(cfg)
    print(json.dumps(out, ensure_ascii=False, indent=1))


def cmd_shared(args):
    """このセッションを共有しているか (設定画面の印用)。共有先には問い合わせず、手元のコピーだけを見るので速い。
    {"setup", "key", "linked", "root": このデバイスのフォルダ, "mode": all/some/none, "on": 共有するか, "stored": 共有先にあるか, "auto"}"""
    cfg = load_json(ccshare_dir() / "config.json", None)
    if not cfg:
        print(json.dumps({"setup": False}))
        return
    path = args.project or os.getcwd()
    key, root = find_project(cfg, path)
    linked = bool(root)
    if not key and Path(path).is_dir():
        key = default_project_key(path)
        if key:  # 帯から共有を始めるときにリンクするフォルダ (git の一番上)
            root = run(["git", "rev-parse", "--show-toplevel"], cwd=path, check=False).stdout.strip() or None
    out = {"setup": True, "key": key, "linked": linked, "root": root, "auto": bool(cfg.get("auto"))}
    if not key:
        out.update(mode="none", on=False, stored=False)
    else:
        opts = store_options(cfg)
        mode = project_mode(opts, key, linked or project_store(cfg, key).is_dir())
        sid = args.session or ""
        if mode == "all":
            on = sid not in opts.get("exclude", {}).get("sessions", {}).get(key, [])
        else:
            on = mode == "some" and sid in opts.get("only", {}).get(key, [])
        stored = bool(sid) and stored_exists(project_store(cfg, key) / "sessions" / (sid + ".jsonl"))
        out.update(mode=mode, on=on, stored=stored)
    print(json.dumps(out, ensure_ascii=False))


# ---------------------------------------------------------------- デスクトップアプリで開く
# 公式の `claude --desktop --resume <ID>` (Claude Code v2.1.285 以上、Claude のサブスクリプションでサインイン) を使う。
# デスクトップアプリのデータは書き換えない。--desktop は出力がリダイレクトされていると動かないので、
# macOS / Linux では疑似端末 (pty) を、Windows では見えないコンソールを付けて起動する。

def find_local_session(target):
    """このデバイスの ~/.claude/projects からセッションを探す: (ID, jsonl パス, cwd)。ID の先頭の数文字でもよい。"""
    pdir = claude_dir() / "projects"
    hits = {}
    if pdir.is_dir() and target:
        for d in pdir.iterdir():
            if not d.is_dir():
                continue
            for f in d.glob(glob_escape(target) + "*.jsonl"):
                prev = hits.get(f.stem)
                if not prev or f.stat().st_mtime > prev.stat().st_mtime:
                    hits[f.stem] = f
    if target in hits:
        f = hits[target]
    elif len(hits) == 1:
        f = next(iter(hits.values()))
    elif not hits:
        raise RuntimeError("セッション {} はこのデバイスにありません。先に取り込んでください (設定画面の「取り込み」か /session-sync:pull)。".format(target))
    else:
        raise RuntimeError("{} に当てはまるセッションが複数あります: {}".format(target, ", ".join(sorted(hits)[:10])))
    return f.stem, f, first_cwd(f)


def claude_command():
    """claude コマンドの場所。CCSHARE_CLAUDE で上書きできる (テスト用)。"""
    c = os.environ.get("CCSHARE_CLAUDE")
    if c:
        return [c]
    found = shutil.which("claude")
    if found:
        return [found]
    # PATH に無くても、この Claude Code (デスクトップアプリに入っているものを含む) が自分の場所を教えてくれる
    exe = os.environ.get("CLAUDE_CODE_EXECPATH")
    if exe and Path(exe).is_file() and Path(exe).name.lower().startswith("claude") and not exe.endswith(".js"):
        return [exe]
    home = home_dir()
    for p in ([home / ".local" / "bin" / "claude.exe", Path(os.environ.get("APPDATA", "")) / "npm" / "claude.cmd"] if is_windows()
              else [home / ".local" / "bin" / "claude", home / ".claude" / "local" / "claude",
                    Path("/opt/homebrew/bin/claude"), Path("/usr/local/bin/claude")]):
        if p.is_file():
            return [str(p)]
    return None


def desktop_env():
    # 親の Claude Code から受け継いだ印を外し、ターミナルで打ったのと同じ状態で起動する
    env = dict(os.environ)
    for k in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SSE_PORT"):
        env.pop(k, None)
    return env


def run_with_terminal(cmd, cwd, timeout):
    """端末を付けて実行する: (終了コード, 出力)。出力は macOS / Linux でだけ読める。"""
    if is_windows():
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 0  # SW_HIDE
        p = subprocess.Popen(cmd, cwd=cwd, env=desktop_env(), startupinfo=si,
                             creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0x10))
        try:
            return p.wait(timeout=timeout), ""
        except subprocess.TimeoutExpired:
            p.kill()
            return None, ""
    import pty
    import select
    import time
    master, slave = pty.openpty()
    try:
        p = subprocess.Popen(cmd, cwd=cwd, env=desktop_env(), stdin=slave, stdout=slave, stderr=slave,
                             close_fds=True, start_new_session=True)
    finally:
        os.close(slave)
    out = b""
    end = time.time() + timeout
    try:
        while time.time() < end:
            r, _, _ = select.select([master], [], [], 0.2)
            if r:
                try:
                    chunk = os.read(master, 65536)
                except OSError:
                    chunk = b""
                if chunk:
                    out += chunk
                    continue
                if p.poll() is not None:
                    break
            elif p.poll() is not None:
                break
        else:
            p.kill()
            p.wait()
            return None, out.decode("utf-8", "replace")
        return p.wait(), out.decode("utf-8", "replace")
    finally:
        os.close(master)


def plain_output(t):
    t = re.sub(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*(\x07|\x1b\\)", "", t)
    return "\n".join(l.strip() for l in t.replace("\r", "\n").splitlines() if l.strip())


def shell_quote(s):
    return "'" + s.replace("'", "''") + "'" if is_windows() else "'" + s.replace("'", "'\\''") + "'"


def cmd_open(args):
    """取り込んだセッションを Claude デスクトップアプリで開く (claude --desktop --resume <ID>)。"""
    cfg = load_json(ccshare_dir() / "config.json", None) or {}
    target = args.session
    if not target:
        # 省略時はこの作業フォルダで最後に更新したセッション
        key, root = find_project(cfg, os.getcwd()) if cfg else (None, None)
        local = local_sessions(root or os.getcwd())
        if not local:
            raise RuntimeError("この作業フォルダのセッションが見つかりません。セッション ID を指定してください (/session-sync:list で確かめられます)。")
        target = max(local.items(), key=lambda kv: kv[1][0].stat().st_mtime)[0]
    sid, path, cwd = find_local_session(target)
    title = quick_title(path)
    folder = cwd if cwd and Path(cwd).is_dir() else None
    manual = "{}claude --desktop --resume {}".format("cd {}{} ".format(shell_quote(folder), ";" if is_windows() else " &&") if folder else "", sid)
    if args.print_command:
        print(manual)
        return
    claude = claude_command()
    if not claude:
        raise RuntimeError("claude コマンドが見つかりません。Claude Code (コマンド版) を入れるか、"
                           "デスクトップアプリの入力欄で /resume と打ち、一覧から「{}」を選んでください。".format(title or sid))
    cmd = claude + ["--desktop", "--resume", sid]
    print("デスクトップアプリで開きます: {} ({})".format(title or "(題名なし)", sid[:8]))
    code, out = run_with_terminal(cmd, folder, args.timeout)
    out = plain_output(out)
    if code == 0:
        if out:
            print(out)
        print("デスクトップアプリに切り替えてください。開いたセッションは左の一覧にも残ります。")
        return
    lines = ["デスクトップアプリで開けませんでした" + ("" if code is None else " (終了コード {})".format(code)) + "。"]
    if code is None:
        lines.append("{} 秒たっても終わらなかったので止めました。".format(args.timeout))
    if out:
        lines.append(out)
    lines += ["次のことを確かめてください:",
              "- Claude Code が v2.1.285 以上で、Claude のサブスクリプション (Pro / Max など) でサインインしている",
              "- そのセッションが、ほかのターミナルやバックグラウンドで動いていない",
              "ターミナル (PowerShell など) で次を実行すると、理由が表示されます:" if is_windows() or not out else "手で開くには、ターミナルで次を実行してください:",
              "  " + manual,
              "または、デスクトップアプリの入力欄で /resume と打ち、一覧から選んでも再開できます。"]
    raise RuntimeError("\n".join(lines))


# ---------------------------------------------------------------- プラグインの更新
# 新しい版があるかを確かめ、公式の `claude plugin marketplace update` と `claude plugin update` で更新する。
# どちらも利用者が頼んだときだけ動く (確かめるのは軽い読み取りだけで、結果は ~/.ccshare/update-check.json に置く)。
# 更新した版は、Claude Code で /reload-plugins を実行するか、開き直すと使われる。

PLUGIN_NAME = "session-sync"
UPDATE_CHECK_HOURS = 12


def plugin_root():
    return Path(__file__).resolve().parent.parent


def version_tuple(v):
    return tuple(int(x) for x in re.findall(r"\d+", str(v or ""))[:3])


def same_path(a, b):
    try:
        return bool(a) and os.path.normcase(str(Path(a).resolve())) == os.path.normcase(str(Path(b).resolve()))
    except OSError:
        return False


def plugin_install():
    """installed_plugins.json から、このプラグインをどのマーケットプレイスから入れたかを探す。
    {"id", "marketplace", "scope", "version", "source": 元の場所の設定, "location", "rel"} か None"""
    pdir = claude_dir() / "plugins"
    installed = load_json(pdir / "installed_plugins.json", {}).get("plugins") or {}
    found = []
    for pid, entries in installed.items():
        name, _, mkt = pid.partition("@")
        if name != PLUGIN_NAME or not mkt:
            continue
        for e in entries if isinstance(entries, list) else [entries]:
            if isinstance(e, dict):
                found.append((pid, mkt, e))
    if not found:
        return None
    # このスクリプトが入っている場所のものを優先する (同じプラグインを複数のスコープに入れていることがある)
    pid, mkt, e = next((f for f in found if same_path(f[2].get("installPath"), plugin_root())), found[0])
    known = load_json(pdir / "known_marketplaces.json", {}).get(mkt) or {}
    rel = (e.get("entryDeclarations") or {}).get("relativeSource")
    if not rel:
        for p in (load_json(Path(known.get("installLocation") or "-") / ".claude-plugin" / "marketplace.json", {}).get("plugins") or []):
            if p.get("name") == PLUGIN_NAME and isinstance(p.get("source"), str):
                rel = p["source"]
    rel = "/".join(x for x in str(rel or "./plugins/" + PLUGIN_NAME).replace("\\", "/").split("/") if x not in ("", "."))
    return {"id": pid, "marketplace": mkt, "scope": e.get("scope") or "user", "version": e.get("version"),
            "source": known.get("source") or {}, "location": known.get("installLocation"), "rel": rel}


def http_text(url, timeout=15):
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": "session-sync", "Cache-Control": "no-cache"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8")


def latest_version(inst):
    """マーケットプレイスの元の場所にある、いちばん新しい版の番号。確かめられなければ RuntimeError。"""
    src = inst["source"]
    kind = src.get("source")
    rel = inst["rel"] + "/.claude-plugin/plugin.json"
    repo = src.get("repo") if kind == "github" else None
    if kind in ("git", "url") and not repo:
        m = re.match(r"(?:https://|git@|ssh://git@)github\.com[:/]([^/]+/[^/]+?)(?:\.git)?/?$", src.get("url") or "")
        repo = m.group(1) if m else None
    errors = []
    if kind == "directory":
        v = load_json(Path(src.get("path") or "-") / rel, {}).get("version")
        if v:
            return v
        errors.append("{} を読めません".format(Path(src.get("path") or "-") / rel))
    if repo:
        try:
            return json.loads(http_text("https://raw.githubusercontent.com/{}/{}/{}".format(repo, src.get("ref") or "HEAD", rel)))["version"]
        except Exception as e:  # noqa: オフラインなど。git でも試す
            errors.append("GitHub: {}".format(getattr(e, "reason", None) or e))
    loc = inst.get("location")
    if loc and (Path(loc) / ".git").exists() and shutil.which("git"):
        # 手元にあるマーケットプレイスの複製で、元の場所の最新を取ってきて読む (作業ツリーは変えない)
        ref = src.get("ref") or "HEAD"
        f = subprocess.run(["git", "-C", loc, "fetch", "--quiet", "--depth", "1", "origin", ref],
                           capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
        if f.returncode == 0:
            r = subprocess.run(["git", "-C", loc, "show", "FETCH_HEAD:" + rel], capture_output=True, text=True, timeout=30)
            if r.returncode == 0:
                try:
                    return json.loads(r.stdout)["version"]
                except (ValueError, KeyError):
                    pass
        errors.append("git: " + ((f.stderr or "").strip().splitlines() or ["取得できません"])[-1])
    if not errors:
        errors.append("取得元 ({}) から読めません".format(src.get("url") or src.get("path") or kind or "不明"))
    raise RuntimeError("新しい版を確かめられませんでした (オフラインかもしれません): " + " / ".join(errors))


def update_info(force=False):
    """{"current", "latest", "update", "installed", "marketplace", "plugin", "claude", "checked_at", "error"?}"""
    current = load_json(plugin_root() / ".claude-plugin" / "plugin.json", {}).get("version")
    inst = plugin_install()
    claude = claude_command()
    out = {"current": current, "latest": None, "update": False, "installed": bool(inst),
           "claude": bool(claude), "marketplace": inst and inst["marketplace"], "plugin": inst and inst["id"],
           "legacy": [i["id"] for i in legacy_installs(stub=False)]}
    if not inst:
        out["error"] = "マーケットプレイスから入れたプラグインではないので、ここでは更新できません。"
        return out
    if inst.get("version") and version_tuple(inst["version"]) > version_tuple(current):
        out["installed_version"] = inst["version"]  # 更新済みで、まだ /reload-plugins していない
    cache_file = ccshare_dir() / "update-check.json"
    cache = load_json(cache_file, {})
    fresh = (cache.get("marketplace") == inst["marketplace"] and cache.get("latest")
             and datetime.datetime.now().timestamp() - float(cache.get("at") or 0) < UPDATE_CHECK_HOURS * 3600)
    if fresh and not force:
        latest = cache["latest"]
    else:
        try:
            latest = latest_version(inst)
        except Exception as e:  # noqa
            out["error"] = str(e)
            return out
        try:
            ccshare_dir().mkdir(parents=True, exist_ok=True)
            with open(cache_file, "w", encoding="utf-8") as f:
                json.dump({"marketplace": inst["marketplace"], "latest": latest, "at": datetime.datetime.now().timestamp()}, f)
        except OSError:
            pass
    out.update(latest=latest, checked_at=now(),
               update=version_tuple(latest) > version_tuple(out.get("installed_version") or current))
    return out


def manual_update_lines(inst_id, mkt):
    return ["ターミナル (Windows は PowerShell) で次の 2 行を実行し、Claude Code で /reload-plugins と打つか、アプリを開き直してください:",
            "  claude plugin marketplace update {}".format(mkt),
            "  claude plugin update {}".format(inst_id)]


def run_claude(claude, args, timeout=300, cwd=None):
    """claude を実行して (終了コード, 最後の JSON 行 か None, 出力)。画面は出さない。"""
    kw = {}
    if is_windows():
        kw["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
    try:
        r = subprocess.run(claude + args, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           env=desktop_env(), stdin=subprocess.DEVNULL, timeout=timeout, cwd=cwd or None, **kw)
    except subprocess.TimeoutExpired:
        return None, None, "{} 秒たっても終わりませんでした。".format(timeout)
    except OSError as e:
        return None, None, str(e)
    result = None
    for line in reversed((r.stdout or "").splitlines()):
        if line.strip().startswith("{"):
            try:
                result = json.loads(line)
                break
            except ValueError:
                pass
    return r.returncode, result, plain_output((r.stdout or "") + "\n" + (r.stderr or ""))


def cmd_update(args):
    """新しい版を確かめる (--check) / 公式の claude plugin コマンドで更新する。"""
    info = update_info(force=args.force or not args.check)
    if args.check:
        if args.json:
            print(json.dumps(info, ensure_ascii=False))
            return
        print("session-sync v{}".format(info["current"]))
        if info.get("legacy"):
            print(legacy_notice())
        if info.get("error"):
            print(info["error"])
        elif info.get("installed_version") and not info["update"]:
            print("v{} に更新済みです。/reload-plugins と打つか、開き直すと使われます。".format(info["installed_version"]))
        elif info["update"]:
            print("新しい版 v{} があります。/session-sync:update で更新できます。".format(info["latest"]))
        else:
            print("最新です。")
        return
    inst = plugin_install()
    if not inst:
        raise RuntimeError(info.get("error"))
    if info.get("error"):
        raise RuntimeError(info["error"])
    if not info["update"]:
        msg = ("v{} に更新済みです。/reload-plugins と打つか、開き直すと使われます。".format(info["installed_version"])
               if info.get("installed_version") else "最新です (v{})。".format(info["current"]))
        print(json.dumps({"updated": False, "version": info.get("installed_version") or info["current"], "message": msg}, ensure_ascii=False)
              if args.json else msg)
        return
    claude = claude_command()
    if not claude:
        raise RuntimeError("\n".join(
            ["claude コマンドが見つからないので、ここからは更新できません。"]
            + manual_update_lines(inst["id"], inst["marketplace"])
            + ["claude コマンドが無いときは、先に Claude Code (コマンド版) を入れてください: https://code.claude.com/docs/en/setup"]))
    code, res, out = run_claude(claude, ["plugin", "marketplace", "update", inst["marketplace"], "--json"])
    if code != 0 or (res and res.get("outcome") not in (None, "ok")):
        raise RuntimeError("\n".join(["マーケットプレイスを更新できませんでした。", (res or {}).get("message") or out]
                                     + manual_update_lines(inst["id"], inst["marketplace"])))
    code, res, out = run_claude(claude, ["plugin", "update", inst["id"], "--scope", inst["scope"], "--json"])
    if code != 0 or not res or res.get("outcome") != "ok":
        raise RuntimeError("\n".join(["更新できませんでした。", (res or {}).get("message") or out]
                                     + manual_update_lines(inst["id"], inst["marketplace"])))
    new = res.get("newVersion") or info["latest"]
    old = res.get("oldVersion") or info["current"]
    msg = "v{} から v{} に更新しました。/reload-plugins と打つか、開き直すと使われます。".format(old, new)
    if res.get("updateOutcome") not in (None, "updated"):
        msg = res.get("message") or msg
    if args.json:
        print(json.dumps({"updated": True, "old": old, "new": new, "message": msg}, ensure_ascii=False))
    else:
        print(msg)


# ---------------------------------------------------------------- 旧名 (session-share) からの移行
# 0.18.0 で session-share から session-sync に名前を変えた。データ (~/.ccshare) はそのまま使う。
# マーケットプレイスには移行用の小さな session-share (0.18.0 以降) を残してあり、それが session-sync を入れて自分を外す。
# 0.17.0 以前の session-share が残っていると自動同期が二重に動くので、見つけたら知らせて、外せるようにする。

LEGACY_NAME = "session-share"
RENAMED_VERSION = (0, 18, 0)


def legacy_installs(stub=None):
    """installed_plugins.json にある旧名のプラグイン。stub=False なら自動同期を持つ古い版 (0.17.0 以前) だけ"""
    installed = load_json(claude_dir() / "plugins" / "installed_plugins.json", {}).get("plugins") or {}
    out = []
    for pid, entries in installed.items():
        name, _, mkt = pid.partition("@")
        if name != LEGACY_NAME:
            continue
        for e in entries if isinstance(entries, list) else [entries]:
            if not isinstance(e, dict):
                continue
            old = version_tuple(e.get("version")) < RENAMED_VERSION
            if stub is False and not old:
                continue
            out.append({"id": pid, "marketplace": mkt, "scope": e.get("scope") or "user", "version": e.get("version"),
                        "project": e.get("projectPath"), "old": old})
    return out


def legacy_notice():
    old = legacy_installs(stub=False)
    if not old:
        return None
    return ("session-sync: 旧名の session-share (v{}) も入っているため、自動同期が二重に動きます。"
            "設定画面の「古い session-share を外す」か /session-sync:update で外してください。").format(old[0]["version"])


def remove_legacy(claude):
    """旧名のプラグインをすべて外す。[(id, ok, message)]"""
    done = []
    for inst in legacy_installs():
        args = ["plugin", "uninstall", inst["id"], "--scope", inst["scope"], "--json"]
        code, res, out = run_claude(claude, args, timeout=120, cwd=inst["project"] if inst["scope"] != "user" else None)
        ok = code == 0 and (not res or res.get("outcome") in (None, "ok"))
        done.append((inst["id"], ok, (res or {}).get("message") or out))
    return done


def cmd_migrate(args):
    """旧名 (session-share) のプラグインを外す。データと設定はそのまま。"""
    if not legacy_installs():
        msg = "旧名の session-share は入っていません。"
        print(json.dumps({"removed": [], "message": msg}, ensure_ascii=False) if args.json else msg)
        return
    claude = claude_command()
    if not claude:
        raise RuntimeError("claude コマンドが見つからないので、ここからは外せません。ターミナル (Windows は PowerShell) で次を実行してください:\n"
                           + "\n".join("  claude plugin uninstall {} --scope {}".format(i["id"], i["scope"]) for i in legacy_installs()))
    done = remove_legacy(claude)
    failed = [d for d in done if not d[1]]
    if failed:
        raise RuntimeError("\n".join(["旧名の session-share を外せませんでした。"] + ["{}: {}".format(d[0], d[2]) for d in failed]
                                     + ["ターミナルで次を実行してください:"]
                                     + ["  claude plugin uninstall {} --scope {}".format(i["id"], i["scope"]) for i in legacy_installs()]))
    msg = "旧名の session-share を外しました。/reload-plugins と打つか、開き直すと反映されます。"
    print(json.dumps({"removed": [d[0] for d in done], "message": msg}, ensure_ascii=False) if args.json else msg)


def self_command():
    """このスクリプトを手で実行するときのコマンド (案内用)。"""
    return '{} "{}"'.format("py -3" if is_windows() else "python3", Path(__file__).resolve())


def encryption_status(cfg):
    enc = store_encryption(cfg) if cfg else None
    raw = load_key()
    lib = bool(crypto_lib())
    out = {"on": bool(enc), "key_id": enc.get("key_id") if enc else None, "has_key": raw is not None,
           "key_matches": None, "library": lib, "setup": bool(cfg), "backend": cfg.get("backend") if cfg else None}
    if raw is not None and lib:
        mine = EncKeys(raw).key_id
        out["my_key_id"] = mine
        if enc:
            out["key_matches"] = mine == enc.get("key_id")
    return out


ENC_SCOPE = """暗号化するもの: セッションの本文・題名、作業フォルダのキー (リポジトリの URL) とパス、セクション名、
  メモリ、プラン、スナップショット、MCP の設定、共有する設定 (config/)、共有の設定 (除外・選択など)、ファイルの名前
暗号化しないもの: 暗号化していること・鍵の指紋・履歴の世代 (ccshare.json)、ファイルの数とおおよその大きさ、
  更新した日時 (git のコミット日時、またはクラウドドライブの更新日時)、git のコミットの作者 (各デバイスの git の設定)"""


def print_key_guide(new_key):
    print("")
    print("鍵: {} (このデバイスだけに保存しています。共有先には置いていません)".format(key_path()))
    if sys.stdout.isatty():
        print("  " + format_key(load_key()))
    else:
        print("  鍵の文字列は、ここには表示しません。設定画面 (/session-sync-settings) の「暗号化」タブか、")
        print("  ご自身のターミナルで次を実行すると表示できます:")
        print("    {} encrypt key".format(self_command()))
    print("ほかのデバイスでは、プラグインを 0.17.0 以降に更新してから、この鍵を取り込んでください")
    print("  (設定画面の「暗号化」タブ、または ターミナルで `{} encrypt import`)。".format(self_command()))
    if new_key:
        print("鍵をなくすと、共有先のデータはだれにも (あなたにも) 読めなくなります。パスワード管理アプリなどに控えてください。")


def cmd_encrypt(args):
    a = args.action or "status"
    cfg = load_json(ccshare_dir() / "config.json", None)
    if a == "install":
        sys.exit(0 if install_crypto() else 1)
    if a == "status":
        st = encryption_status(cfg)
        if args.json:
            print(json.dumps(st, ensure_ascii=False))
            return
        print("暗号化: {}".format("オン" if st["on"] else "オフ"))
        if st["on"]:
            print("  共有先の鍵の指紋: {}".format(st["key_id"]))
        print("  このデバイスの鍵: {}".format(
            "なし" if not st["has_key"] else
            "あり (指紋 {})".format(st.get("my_key_id")) + ("" if st["key_matches"] is not False else " ※共有先の鍵と違います")
            if st["library"] else "あり"))
        if not st["library"]:
            print("  " + install_hint().replace("\n", "\n  "))
        print(ENC_SCOPE)
        return
    if a == "key":
        raw = load_key()
        if raw is None:
            sys.exit("ccshare: このデバイスには鍵がありません。")
        if args.file:
            p = Path(args.file).expanduser()
            write_text(p, format_key(raw) + "\n")
            if not is_windows():
                os.chmod(p, 0o600)
            print("鍵を {} に書き出しました。渡し終えたら消してください。".format(p))
        elif sys.stdout.isatty() or args.show:
            print(format_key(raw))
        else:
            print_key_guide(False)
        return
    if a == "import":
        if args.file and args.file != "-":
            text = read_text(Path(args.file).expanduser())
        elif args.file == "-" or not sys.stdin.isatty():
            text = sys.stdin.read()
        else:
            import getpass
            text = getpass.getpass("鍵 (ccsk1-...): ")
        try:
            raw = parse_key(text)
        except ValueError as e:
            sys.exit("ccshare: {}".format(e))
        if not crypto_lib() and not install_crypto():
            sys.exit(1)
        kid = EncKeys(raw).key_id
        enc = store_encryption(cfg) if cfg else None
        if enc and enc.get("key_id") != kid:
            sys.exit("ccshare: この鍵 (指紋 {}) は、共有先の暗号化に使った鍵 (指紋 {}) と違います。".format(kid, enc.get("key_id")))
        save_key(raw)
        print("鍵を保存しました (指紋 {}): {}".format(kid, key_path()))
        if cfg:
            try:
                store_fetch(cfg)
            except (RuntimeError, SystemExit) as e:
                print(str(e))
                return
            if store_encryption(cfg):
                print("共有先を復号できました。/session-sync:pull (または設定画面の「取り込み」) で取り込めます。")
        return
    if not cfg:
        sys.exit("ccshare: 未初期化です。先に初期設定 (/session-sync:setup) を行ってください。")
    if not crypto_lib() and not install_crypto():
        sys.exit(1)
    if a == "on":
        encrypt_on(cfg, args)
    elif a == "off":
        encrypt_off(cfg)


PLAIN_DATA = ("config", "projects", "ccshare.json", "mcp.json")


def encrypt_on(cfg, args):
    store_fetch(cfg)
    repo = repo_path(cfg)
    if store_encryption(cfg):
        print("共有先はすでに暗号化しています (鍵の指紋 {})。".format(store_encryption(cfg).get("key_id")))
        if args.squash:
            squash_after_encrypt(cfg)
        return
    raw = load_key()
    new_key = raw is None
    if new_key:
        raw = os.urandom(32)
        save_key(raw)
    keys = EncKeys(raw)
    # いまの平文を、このデバイスの平文のコピーへ移す
    pd = plain_dir()
    if pd.exists():
        shutil.rmtree(str(pd))
    try:
        plain_index_path().unlink()
    except OSError:
        pass
    pd.mkdir(parents=True)
    for n in PLAIN_DATA:
        src = repo / n
        if src.is_dir():
            shutil.copytree(str(src), str(pd / n))
            shutil.rmtree(str(src))
        elif src.is_file():
            shutil.copy2(str(src), str(pd / n))
            src.unlink()
    outer = {"encryption": {"format": ENC_FORMAT, "cipher": "AES-256-GCM", "key_id": keys.key_id, "since": now()},
             "note": BLOCKER_TEXT.strip()}
    epoch = load_json(pd / "ccshare.json", {}).get("history_epoch")
    if epoch:
        outer["history_epoch"] = epoch
    save_json(repo / "ccshare.json", outer)
    _enc_cache.clear()
    store_commit(cfg, "ccshare: encrypt")
    n = len(enc_files(cfg))
    print("共有先を暗号化しました (ファイル {} 個, 鍵の指紋 {})。".format(n, keys.key_id))
    print(ENC_SCOPE)
    print_key_guide(new_key)
    if args.squash:
        squash_after_encrypt(cfg)
    elif git_store(cfg):
        print("")
        print("注意: git の過去の履歴には、暗号化する前の平文が残っています。消すには履歴を作り直してください")
        print("  (/session-sync:encrypt on --squash。元に戻せません。ほかのデバイスは次の同期で自動的に合わせます)。")
    else:
        print("")
        print("注意: クラウドドライブのごみ箱や版の履歴に、暗号化する前のファイルが残っていることがあります。"
              "必要ならドライブ側で削除してください。")


def squash_after_encrypt(cfg):
    if not git_store(cfg):
        print("クラウドドライブの共有先には git の履歴がないので、作り直すものはありません。")
        return
    opts = load_json(plain_dir() / "ccshare.json", {})
    opts["history_epoch"] = str(uuid.uuid4())
    save_json(plain_dir() / "ccshare.json", opts)
    store_commit(cfg, "ccshare: new history epoch")
    squash_history(cfg, "ccshare: squashed history")
    print("暗号化する前の平文の履歴を、共有先から外しました。GitHub などでは、参照されなくなった古いコミットが"
          "しばらくサーバに残ることがあります。完全に消すには、リポジトリを作り直してください。")


def encrypt_off(cfg):
    store_fetch(cfg)
    repo = repo_path(cfg)
    if not store_encryption(cfg):
        print("共有先は暗号化していません。")
        return
    pd = plain_dir()
    for n in (ENC_DIR,) + ENC_BLOCKERS + ("ccshare.json",):
        p = repo / n
        if p.is_dir():
            shutil.rmtree(str(p))
        elif p.exists():
            p.unlink()
    for n in PLAIN_DATA:
        src = pd / n
        if src.is_dir():
            shutil.copytree(str(src), str(repo / n))
        elif src.is_file():
            shutil.copy2(str(src), str(repo / n))
    shutil.rmtree(str(pd), ignore_errors=True)
    try:
        plain_index_path().unlink()
    except OSError:
        pass
    _enc_cache.clear()
    store_commit(cfg, "ccshare: decrypt")
    print("暗号化をやめ、共有先を平文に戻しました。鍵 ({}) はこのデバイスに残しています。".format(key_path()))


def cmd_apply(args):
    """選んだ変更をまとめて反映する。JSON は引数か標準入力 (-) で渡す:
    {"items": {名前: 共有するか}, "projects": {キー: 除外するか}, "sessions": [{"key", "id", "excluded"}]}"""
    cfg = load_config()
    text = sys.stdin.read() if args.changes in (None, "-") else args.changes
    try:
        body = json.loads(text or "{}")
    except ValueError as e:
        sys.exit("ccshare: JSON を読めませんでした: {}".format(e))
    msgs = apply_changes(cfg, body)
    print("\n".join(msgs) if msgs else "変更はありません。")


def cmd_auto(args):
    """このデバイスで、起動時 pull / 終了時 push を自動で行うか (プラグインのフックが参照する)。"""
    cfg = load_config()
    if args.state:
        cfg["auto"] = args.state == "on"
        save_config(cfg)
    print("自動同期: {}".format("オン" if cfg.get("auto") else "オフ"))
    if cfg.get("auto"):
        print("リンク済みの作業フォルダで Claude Code を開くと pull、終了すると push します。")


def cmd_hook(args):
    """プラグインのフックから呼ばれる。失敗しても Claude Code を止めないよう、常に終了コード 0。"""
    try:
        data = json.loads(sys.stdin.read() or "{}")
    except (ValueError, OSError):
        data = {}
    if args.event == "start":
        try:
            note = legacy_notice()
        except Exception:  # noqa: 知らせられなくても同期は続ける
            note = None
        if note:
            print(note)
    cfg = load_json(ccshare_dir() / "config.json", None)
    if not cfg or not cfg.get("auto"):
        return
    cwd = data.get("cwd") or os.getcwd()
    out = sys.stdout
    sys.stdout = sys.stderr  # 詳細は stderr へ。stdout は Claude への短い要約だけ
    try:
        key, root = auto_link(cfg, cwd)
        if not key:
            return
        store_fetch(cfg)
        state = load_state()
        if args.event == "start":
            pull_settings(cfg)
            state["settings_base"] = config_hash(cfg)
            print("\n".join(sync_user_mcp(cfg, state, push=False)))
            lines, n = pull_project(cfg, state, key, root, skip={data.get("session_id")})
            save_state(state)
            print("\n".join(lines))
            if n:
                out.write("session-sync: 他のデバイスのセッション・メモリを {} 件取り込みました (/session-sync:list で一覧)。\n".format(n))
        else:
            print("\n".join(sync_user_mcp(cfg, state, push=True) + push_project(cfg, state, key, root)))
            save_state(state)
            store_commit(cfg, "ccshare: auto push from {} at {}".format(device_id(cfg), now()))
    except BaseException as e:  # noqa
        print("ccshare: {}".format(e), file=sys.stderr)
    finally:
        sys.stdout = out


def main():
    ap = argparse.ArgumentParser(prog="ccshare", description="Claude Code セッション共有")
    sp = ap.add_subparsers(dest="cmd", required=True)
    a = sp.add_parser("setup", help="初期設定をまとめて行う (共有先の用意・取り込みまたは送信・自動同期)")
    a.add_argument("target", nargs="?", help="git リモート URL / owner/repo / onedrive・dropbox・gdrive・icloud・box / "
                   "フォルダ (省略時は gh で private リポジトリを用意)")
    a.add_argument("--name", help="gh で用意するリポジトリ名 (既定: claude-sessions)")
    a.add_argument("--device", help="デバイス名 (既定: ホスト名-OS)")
    a.add_argument("--ssh-key", help="共有先への SSH 接続に使う秘密鍵 (このデバイスだけの設定)")
    a.add_argument("--ca-cert", help="自己署名の HTTPS サーバ用の CA 証明書 (このデバイスだけの設定)")
    a.add_argument("--no-auto", action="store_true", help="自動同期をオンにしない")
    a.set_defaults(fn=cmd_setup)
    sp.add_parser("drives", help="このデバイスのクラウドドライブの同期フォルダを探す").set_defaults(fn=cmd_drives)
    a = sp.add_parser("init", help="ストアを設定")
    a.add_argument("--store", help="共有先の手元コピーの場所 (既定: ~/.ccshare/store)")
    a.add_argument("--backend", choices=["git", "folder"], default="git")
    a.add_argument("--remote", help="git リモート URL (GitHub 等の private リポジトリ、自前の git サーバ: git@host:path / ssh://host:port/path / https://...)")
    a.add_argument("--device", help="デバイス名 (既定: ホスト名-OS)")
    a.add_argument("--ssh-key", help="共有先への SSH 接続に使う秘密鍵 (このデバイスだけの設定)")
    a.add_argument("--ca-cert", help="自己署名の HTTPS サーバ用の CA 証明書 (このデバイスだけの設定)")
    a.set_defaults(fn=cmd_init)
    a = sp.add_parser("link", help="作業フォルダを登録")
    a.add_argument("path", nargs="?")
    a.add_argument("--key", help="デバイス間で共通の作業フォルダ名 (既定: git remote)")
    a.set_defaults(fn=cmd_link)
    for name, fn in (("push", cmd_push), ("pull", cmd_pull), ("verify", cmd_verify), ("list", cmd_list)):
        a = sp.add_parser(name)
        a.add_argument("--project", help="対象作業フォルダ (既定: カレント)")
        a.add_argument("--all", action="store_true", help="リンク済みの全作業フォルダ")
        if name in ("push", "pull"):
            a.add_argument("--no-settings", action="store_true", help="設定は同期しない")
            a.add_argument("--quiet-hook", action="store_true", help=argparse.SUPPRESS)
        if name == "list":
            a.add_argument("--limit", type=int, default=20)
        a.set_defaults(fn=fn)
    sp.add_parser("status").set_defaults(fn=cmd_status)
    a = sp.add_parser("items", help="共有する設定項目の確認・追加・削除")
    a.add_argument("action", nargs="?", choices=["list", "add", "remove"], default="list")
    a.add_argument("name", nargs="?", help="~/.claude 直下の名前 (例: rules) か plans / file-history / mcp")
    a.set_defaults(fn=cmd_items)
    for name in ("exclude", "include"):
        a = sp.add_parser(name, help="作業フォルダ・セッションを同期から外す" if name == "exclude" else "除外を取り消す")
        a.add_argument("what", nargs="?", choices=["project", "session"])
        a.add_argument("target", nargs="?", help="project: パスかキー (既定: カレント) / session: セッション ID か先頭の数文字 "
                       "(既定: この作業フォルダで最後に更新したセッション = 今のセッション)")
        a.add_argument("--project", help="session のときの対象作業フォルダ (既定: カレント)")
        a.set_defaults(fn=cmd_exclude)
    a = sp.add_parser("secrets", help="秘密情報の扱い (mask / warn / block)")
    a.add_argument("mode", nargs="?", choices=["mask", "warn", "block"])
    a.set_defaults(fn=cmd_secrets)
    a = sp.add_parser("slim", help="共有先に送るコピーで削るもの (フックの出力・画像)")
    a.add_argument("what", nargs="?", choices=["hooks", "images"])
    a.add_argument("state", nargs="?", choices=["on", "off"])
    a.set_defaults(fn=cmd_slim)
    a = sp.add_parser("prune", help="共有先から古いセッションを外す / 履歴を作り直して容量を減らす")
    a.add_argument("--older-than", type=int, metavar="日数")
    a.add_argument("--squash", action="store_true", help="git の履歴を1つにまとめて容量を減らす")
    a.add_argument("--dry-run", action="store_true", help="対象を表示するだけ")
    a.set_defaults(fn=cmd_prune)
    a = sp.add_parser("choices", help="共有の状態を JSON で出す (/session-sync:choose 用)")
    a.add_argument("--project", help="この作業フォルダ (キーかパス) のセッションを一覧する")
    a.add_argument("--limit", type=int, default=40, help="セッションをいくつまで出すか (新しい順)")
    a.add_argument("--sections", action="store_true", help="デスクトップアプリのセクションごとに、このデバイスのセッションをまとめる")
    a.set_defaults(fn=cmd_choices)
    a = sp.add_parser("shared", help="このセッションを共有しているかを JSON で出す (設定画面の印用)")
    a.add_argument("--session", help="セッション ID")
    a.add_argument("--project", help="作業フォルダ (既定: カレント)")
    a.set_defaults(fn=cmd_shared)
    a = sp.add_parser("apply", help="選んだ変更をまとめて反映する (/session-sync:choose 用)")
    a.add_argument("changes", nargs="?", help='JSON。省略か - で標準入力')
    a.set_defaults(fn=cmd_apply)
    a = sp.add_parser("open", help="取り込んだセッションを Claude デスクトップアプリで開く (claude --desktop --resume)")
    a.add_argument("session", nargs="?", help="セッション ID か先頭の数文字 (既定: この作業フォルダで最後に更新したセッション)")
    a.add_argument("--print-command", action="store_true", help="開かずに、手で実行するコマンドを表示する")
    a.add_argument("--timeout", type=int, default=90, help=argparse.SUPPRESS)
    a.set_defaults(fn=cmd_open)
    a = sp.add_parser("update", help="プラグインの新しい版を確かめる / 更新する (claude plugin update)")
    a.add_argument("--check", action="store_true", help="確かめるだけ (12 時間以内に確かめていれば、その結果を使う)")
    a.add_argument("--force", action="store_true", help="前の結果を使わずに確かめ直す")
    a.add_argument("--json", action="store_true", help="結果を JSON で出す (設定画面用)")
    a.set_defaults(fn=cmd_update)
    a = sp.add_parser("migrate", help="旧名 (session-share) のプラグインを外す (データと設定はそのまま)")
    a.add_argument("--json", action="store_true", help="結果を JSON で出す (設定画面用)")
    a.set_defaults(fn=cmd_migrate)


    a = sp.add_parser("encrypt", help="共有先の暗号化 (status / on / off / key / import / install)")
    a.add_argument("action", nargs="?", choices=["status", "on", "off", "key", "import", "install"])
    a.add_argument("--squash", action="store_true", help="on: 暗号化する前の平文が残る git の履歴を作り直す (元に戻せない)")
    a.add_argument("--file", help="key: 鍵を書き出すファイル / import: 鍵を読むファイル (- で標準入力)")
    a.add_argument("--show", action="store_true", help=argparse.SUPPRESS)
    a.add_argument("--json", action="store_true", help=argparse.SUPPRESS)
    a.set_defaults(fn=cmd_encrypt)
    a = sp.add_parser("auto", help="起動時 pull / 終了時 push の自動化 (このデバイス)")
    a.add_argument("state", nargs="?", choices=["on", "off"])
    a.set_defaults(fn=cmd_auto)
    a = sp.add_parser("hook", help=argparse.SUPPRESS)
    a.add_argument("event", choices=["start", "end"])
    a.set_defaults(fn=cmd_hook)
    args = ap.parse_args()
    if args.cmd == "hook":
        try:
            args.fn(args)
        finally:
            sys.exit(0)
    if getattr(args, "quiet_hook", False):
        # フックからの実行: 失敗しても Claude Code の起動・終了を止めない。出力は stderr へ
        try:
            sys.stdout = sys.stderr
            args.fn(args)
        except BaseException as e:  # noqa
            print("ccshare: {}".format(e), file=sys.stderr)
        sys.exit(0)
    try:
        args.fn(args)
    except RuntimeError as e:
        sys.exit("ccshare: {}".format(e))


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    main()
