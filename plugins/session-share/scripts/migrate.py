#!/usr/bin/env python3
"""session-share → session-sync の移行。

session-share は 0.18.0 で session-sync に名前が変わった。マーケットプレイスに残したこの小さな session-share は、
入れた場所 (マーケットプレイスとスコープ) と同じところに session-sync を入れ、自分 (session-share) を外す。
共有の設定・暗号化の鍵・選択・自動同期の設定は ~/.ccshare にあり、session-sync がそのまま使う。
この session-share は自動同期をしないので、移行の途中で同期が二重に動くことはない。

  migrate.py          移行して結果を表示する
  migrate.py --json   結果を JSON で出す (設定画面用)
  migrate.py --hook   SessionStart フックから。結果を利用者向けのお知らせ (systemMessage) で出す。常に終了コード 0
"""
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

OLD = "session-share"
NEW = "session-sync"


def is_windows():
    return os.name == "nt"


def home_dir():
    return Path(os.environ.get("CCSHARE_HOME_OVERRIDE") or Path.home())


def claude_dir():
    d = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(d) if d else home_dir() / ".claude"


def ccshare_dir():
    d = os.environ.get("CCSHARE_DIR")
    return Path(d) if d else home_dir() / ".ccshare"


def load_json(p, default):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def claude_command():
    c = os.environ.get("CCSHARE_CLAUDE")
    if c:
        return [c]
    found = shutil.which("claude")
    if found:
        return [found]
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


def plain(t):
    t = re.sub(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*(\x07|\x1b\\)", "", t or "")
    return "\n".join(l.strip() for l in t.replace("\r", "\n").splitlines() if l.strip())


def run_claude(claude, args, cwd=None, timeout=300):
    """(成功したか, メッセージ)。親の Claude Code の印を外し、ターミナルで打ったのと同じ状態で実行する"""
    env = dict(os.environ)
    for k in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SSE_PORT"):
        env.pop(k, None)
    kw = {"creationflags": 0x08000000} if is_windows() else {}  # CREATE_NO_WINDOW
    try:
        r = subprocess.run(claude + args + ["--json"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                           env=env, stdin=subprocess.DEVNULL, timeout=timeout, cwd=cwd or None, **kw)
    except subprocess.TimeoutExpired:
        return False, "{} 秒たっても終わりませんでした。".format(timeout)
    except OSError as e:
        return False, str(e)
    res = None
    for line in reversed((r.stdout or "").splitlines()):
        if line.strip().startswith("{"):
            try:
                res = json.loads(line)
                break
            except ValueError:
                pass
    ok = r.returncode == 0 and (res is None or res.get("outcome") in (None, "ok"))
    return ok, (res or {}).get("message") or plain((r.stdout or "") + "\n" + (r.stderr or ""))


def installs():
    """installed_plugins.json の (名前, マーケットプレイス, スコープ, プロジェクトのフォルダ)"""
    data = load_json(claude_dir() / "plugins" / "installed_plugins.json", {}).get("plugins") or {}
    out = []
    for pid, entries in data.items():
        name, _, mkt = pid.partition("@")
        for e in entries if isinstance(entries, list) else [entries]:
            if isinstance(e, dict) and mkt:
                out.append((name, mkt, e.get("scope") or "user", e.get("projectPath")))
    return out


def manual(todo):
    lines = []
    for mkt, scope, _ in todo:
        lines.append("  claude plugin marketplace update {}".format(mkt))
        lines.append("  claude plugin install {}@{} --scope {}".format(NEW, mkt, scope))
        lines.append("  claude plugin uninstall {}@{} --scope {}".format(OLD, mkt, scope))
    return lines


def migrate():
    """{"ok", "done": [...], "message", "manual"?: [...]}"""
    todo = [(mkt, scope, proj) for name, mkt, scope, proj in installs() if name == OLD]
    if not todo:
        return {"ok": True, "done": [], "message": "session-sync に切り替え済みです。"}
    claude = claude_command()
    if not claude:
        return {"ok": False, "done": [], "manual": manual(todo),
                "message": "claude コマンドが見つからないので、自動では切り替えられません。"}
    have = {(name, mkt, scope) for name, mkt, scope, _ in installs()}
    done, errors = [], []
    for mkt, scope, proj in todo:
        cwd = proj if scope != "user" and proj and Path(proj).is_dir() else None
        if (NEW, mkt, scope) not in have:
            ok, msg = run_claude(claude, ["plugin", "install", "{}@{}".format(NEW, mkt), "--scope", scope], cwd)
            if not ok:
                # マーケットプレイスの一覧が古い (session-sync がまだ無い) ときは、更新してからもう一度
                run_claude(claude, ["plugin", "marketplace", "update", mkt], cwd)
                ok, msg = run_claude(claude, ["plugin", "install", "{}@{}".format(NEW, mkt), "--scope", scope], cwd)
            if not ok:
                errors.append("{}@{} を入れられませんでした: {}".format(NEW, mkt, msg))
                continue  # 入れられなかったときは、session-share を残す (外すと何も無くなる)
        ok, msg = run_claude(claude, ["plugin", "uninstall", "{}@{}".format(OLD, mkt), "--scope", scope], cwd)
        if not ok:
            errors.append("{}@{} を外せませんでした: {}".format(OLD, mkt, msg))
            continue
        done.append("{}@{} ({})".format(NEW, mkt, scope))
    if errors:
        return {"ok": False, "done": done, "manual": manual(todo), "message": "\n".join(errors)}
    return {"ok": True, "done": done,
            "message": "session-share は session-sync に名前が変わったため、session-sync に切り替えました。"
                       "共有の設定・暗号化の鍵・セッションはそのまま使えます。"}


def locked_migrate():
    """フックと設定画面が同時に動いても、移行は一度だけ行う"""
    d = ccshare_dir()
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError:
        return migrate()
    lock = d / "rename.lock"
    deadline = time.time() + 240
    while True:
        try:
            fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.close(fd)
            break
        except FileExistsError:
            try:
                if time.time() - lock.stat().st_mtime > 600:
                    lock.unlink()
                    continue
            except OSError:
                pass
            if time.time() > deadline:
                return migrate()
            time.sleep(1)
        except OSError:
            return migrate()
    try:
        return migrate()
    finally:
        try:
            lock.unlink()
        except OSError:
            pass


def text(res):
    lines = [res["message"]]
    if res.get("ok") and res.get("done"):
        lines.append("/reload-plugins と打つか、Claude Code (アプリ) を開き直すと session-sync が使われます。"
                     "これからのコマンドは /session-sync:… 、設定画面は /session-sync-settings です。")
    if res.get("manual"):
        lines.append("ターミナル (Windows は PowerShell) で次を実行してから、開き直してください:")
        lines += res["manual"]
    return "\n".join(lines)


def main():
    args = sys.argv[1:]
    if "--hook" in args:
        try:
            sys.stdin.read()
        except OSError:
            pass
        try:
            res = locked_migrate()
        except Exception as e:  # noqa: フックは Claude Code を止めない
            res = {"ok": False, "message": "session-sync への切り替えに失敗しました: {}".format(e), "manual": []}
        if res.get("done") or not res.get("ok"):
            print(json.dumps({"systemMessage": text(res)}, ensure_ascii=False))
        return 0
    res = locked_migrate()
    print(json.dumps(res, ensure_ascii=False) if "--json" in args else text(res))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
