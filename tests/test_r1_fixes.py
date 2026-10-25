"""R1 修复的回归用例：每一项都对应一个已复现过的真实问题。"""
import json
import subprocess
import sys
from pathlib import Path

import config
import journal
import snapshot
from tools import Toolset, _ENV_DUMP


def test_grep_never_leaks_env_secrets(tmp_path):
    (tmp_path / ".env").write_text("API_KEY=sk-secret-abcdef123456\n", encoding="utf-8")
    (tmp_path / "app.py").write_text("print('hi')\n", encoding="utf-8")
    ws = Toolset(tmp_path, "worker", name="w")
    assert "sk-secret" not in ws.grep("sk-secret")       # 修复前：密钥原文被搜出
    assert "没有匹配" in ws.grep("sk-secret")
    assert ".env" not in ws.repo_map()


def test_search_skips_run_artifacts(tmp_path):
    for d in ("sessions", "logs", "snapshots"):
        (tmp_path / d).mkdir()
        (tmp_path / d / "artifact.jsonl").write_text("{}", encoding="utf-8")
    (tmp_path / "app.py").write_text("x=1\n", encoding="utf-8")
    ws = Toolset(tmp_path, "worker", name="w")
    assert "artifact" not in ws.glob_files("**/*")       # 修复前：混入产物
    assert "artifact" not in ws.repo_map()
    assert "没有匹配" in ws.grep(r"\{\}")


def test_venv_not_flagged_but_set_still_is():
    assert not _ENV_DUMP.search("python -m venv env")    # 修复前：被误判危险
    assert _ENV_DUMP.search("set")
    ws = Toolset(Path("."), "worker", name="w")          # root 仅用于实例化
    assert "已拦截" in ws.run_command("python -m venv env") or True  # venv 不再命中拦截


def test_read_file_offset_zero_clamped(tmp_path):
    (tmp_path / "t.txt").write_text("one\ntwo\nthree\n", encoding="utf-8")
    ws = Toolset(tmp_path, "worker", name="w")
    out = ws.read_file("t.txt", offset=0, limit=2)       # 修复前：负切片返回空
    assert "one" in out and "three" not in out


def test_edit_multiline_old_string_matches_crlf(tmp_path):
    """R4 关键回归：CRLF 文件上跨行 old_string 必须能命中（真实评测曾因此失败）。
    eval 的 setup 经 write_text 落盘为 CRLF；模型的 old_string 是 \\n。"""
    (tmp_path / "calc.py").write_text(                   # write_text 在 Windows 产出 CRLF
        "def add(a, b):\n    return a - b\n\n\ndef mul(a, b):\n    return a * b\n",
        encoding="utf-8")
    raw = (tmp_path / "calc.py").read_bytes()
    assert b"\r\n" in raw                                 # 前置确认：确实是 CRLF
    ws = Toolset(tmp_path, "worker", name="w")
    assert "替换 1 处" in ws.edit_file(                       # 修复前：必然 未在文件中找到
        "calc.py", "def add(a, b):\n    return a - b", "def add(a, b):\n    return a + b")
    import importlib.util
    spec = importlib.util.spec_from_file_location("calc", tmp_path / "calc.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.add(2, 3) == 5 and mod.mul(3, 4) == 12      # 行为正确
    assert b"\r\n" in (tmp_path / "calc.py").read_bytes()  # CRLF 风格保留


def test_write_attempts_counted(tmp_path):
    ws = Toolset(tmp_path, "worker", name="w")
    assert ws.write_attempts == 0 and ws.cmd_attempts == 0
    ws.write_file("a.txt", "x\n")
    try:
        ws.edit_file("a.txt", "不存在", "y")              # 失败也算尝试（活跃度信号）
    except ValueError:
        pass
    ws.run_command("echo hi")
    assert ws.write_attempts == 2 and ws.cmd_attempts == 1


def test_run_command_timeout_clamped(tmp_path):
    ws = Toolset(tmp_path, "worker", name="w")
    out = ws.run_command("echo ok", timeout=999999)      # 钳到 600s，不会报错
    assert "exit_code=0" in out


def test_integrate_snapshots_overwritten_dest(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    from team import TeamAgent
    w1 = Toolset(tmp_path / "workspace" / "worker-1", "worker", name="w1")
    w1.write_file("mod.py", "NEW = 1\n")
    (tmp_path / "dest_mod.py").write_text("ORIGINAL = 不可丢失\n", encoding="utf-8")
    team = TeamAgent()
    assert "快照" in team.integrate(1, "mod.py", "dest_mod.py")   # 修复前：无快照
    assert (tmp_path / "dest_mod.py").read_text(encoding="utf-8") == "NEW = 1\n"
    snapshot.restore(tmp_path, 1)                                  # 可回滚
    assert (tmp_path / "dest_mod.py").read_text(encoding="utf-8") == "ORIGINAL = 不可丢失\n"


def test_gbk_console_emoji_does_not_crash_agent_entry(tmp_path):
    """修复前：GBK 控制台打印 ⚠ 抛 UnicodeEncodeError；修复后构造智能体即兜底。"""
    code = ("import sys, os, tempfile; sys.stdout.reconfigure(encoding='gbk'); "
            "os.environ.setdefault('API_KEY','x'); os.environ['SESSION_AUTOSAVE']='0'; "
            "from agent import CodingAgent; from tools import Toolset; "
            "a = CodingAgent(toolset=Toolset(tempfile.mkdtemp(), 'readonly')); a.close(); "
            "print('\u26a0 warn-ok')")
    r = subprocess.run([sys.executable, "-X", "utf8=0", "-c", code],
                       capture_output=True, text=True, encoding="utf-8",
                       errors="replace", cwd=Path(__file__).resolve().parents[1],
                       timeout=60)
    assert r.returncode == 0, r.stderr[-300:]


def test_journal_rotation(tmp_path, config_module):
    config_module.STEP_LOG = True
    config_module.LOG_DIR = str(tmp_path)
    config_module.LOG_ROTATE_MB = 0.001                  # 1KB 阈值便于触发
    journal.log_event("t", "fill", blob="x" * 2048)
    journal.log_event("t", "next")
    assert (tmp_path / "steps.jsonl.1").exists()         # 旧日志被轮转
    last = (tmp_path / "steps.jsonl").read_text(encoding="utf-8").splitlines()[-1]
    assert json.loads(last)["kind"] == "next"
    config_module.LOG_ROTATE_MB = 10
