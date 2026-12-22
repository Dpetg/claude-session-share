"""デスクトップアプリで開くときの起動のしかたのテスト (Windows / macOS / Linux): python tests/test_open.py

claude --desktop は出力がリダイレクトされていると動かないので、ccshare は端末を付けて起動する
(Windows は見えないコンソール、macOS / Linux は疑似端末)。偽の claude で、端末が付いているか・作業フォルダ・
親の Claude Code の印が外れているかを確かめる。"""
import os, sys, pathlib, tempfile, json
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "plugins/session-share/scripts"))
import ccshare

d = pathlib.Path(tempfile.mkdtemp())
log = d / "log.json"
fake = d / "fake_claude.py"
fake.write_text(
    "import json, os, sys\n"
    "json.dump({'tty': sys.stdout.isatty(), 'cwd': os.getcwd(), 'argv': sys.argv[1:], 'cc': os.environ.get('CLAUDECODE')},"
    " open(sys.argv[1], 'w'))\n"
    "print('Opening session in Claude Desktop')\n"
    "sys.exit(0 if sys.stdout.isatty() else 1)\n", encoding="utf-8")
work = d / "作業 フォルダ"
work.mkdir()
os.environ["CLAUDECODE"] = "1"
code, out = ccshare.run_with_terminal([sys.executable, str(fake), str(log), "--desktop", "--resume", "abc"], str(work), 60)
got = json.loads(log.read_text(encoding="utf-8"))
assert code == 0, (code, out, got)
assert got["tty"], got
assert os.path.samefile(got["cwd"], work), got
assert got["argv"][1:] == ["--desktop", "--resume", "abc"], got
assert got["cc"] is None, got
if not ccshare.is_windows():
    assert "Opening session" in ccshare.plain_output(out), out

# 終わらない claude は止める
hang = d / "hang.py"
hang.write_text("import time; time.sleep(60)\n", encoding="utf-8")
code, _ = ccshare.run_with_terminal([sys.executable, str(hang)], None, 2)
assert code is None, code
print("open (launch): OK")
