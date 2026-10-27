"""R66：验证闭环（verify + 收尾闸门）、后台任务、研究子代理、git 状态注入。"""
import subprocess
import time
from types import SimpleNamespace

import pytest

import config
from agent import CodingAgent, _git_note
from tools import Toolset


def _ts(tmp_path, role="main"):
    config.CMD_MEM_LIMIT_MB = 0
    return Toolset(tmp_path, role, name="t")


def _pytest_repo(tmp_path):
    """带 pytest 框架特征与一个能通过的最小测试。"""
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_ok.py").write_text(
        "def test_ok():\n    assert True\n", encoding="utf-8")


# ===== ① verify：受影响测试映射 + 验证点 =====

def test_verify_maps_affected_tests(tmp_path, monkeypatch):
    (tmp_path / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_calc.py").write_text(
        "import calc\n\ndef test_add():\n    assert calc.add(1, 2) == 3\n", encoding="utf-8")
    (tmp_path / "tests" / "test_other.py").write_text(
        "def test_other():\n    assert True\n", encoding="utf-8")
    ts = _ts(tmp_path)
    ts.changed_paths.add("calc.py")
    out = ts.verify()
    assert "test_calc.py" in out and "test_other.py" not in out   # 只跑受影响的
    assert "passed" in out
    st = ts.ensure_verify_state()
    assert st["framework"] == "pytest"
    assert st["verified_at"] == ts.file_changes                   # 验证点已推进


def test_verify_full_suite_when_no_mapping(tmp_path):
    _pytest_repo(tmp_path)
    ts = _ts(tmp_path)
    ts.changed_paths.add("mystery.py")            # 没有测试引用它
    out = ts.verify()
    assert "[verify]" in out and "-m pytest -q" in out  # 退回全量
    assert "passed" in out


def test_verify_no_framework(tmp_path):
    out = _ts(tmp_path).verify()
    assert "未检测到测试框架" in out


def test_run_command_test_pass_advances_verify_point(tmp_path):
    _pytest_repo(tmp_path)
    ts = _ts(tmp_path)
    ts.run_command('python -m pytest "tests/test_ok.py" -q')      # 模型手动跑测试
    st = ts.ensure_verify_state()
    assert st["verified_at"] == ts.file_changes


# ===== ② 收尾闸门：未验证的编辑被打回（有界） =====

def test_verify_gate_nudges_then_allows(tmp_path, monkeypatch):
    _pytest_repo(tmp_path)
    trust = pytest.importorskip("trust")
    trust.set_trust(tmp_path, True)
    a = CodingAgent(toolset=Toolset(tmp_path, "main", name="m"))
    a.close()
    a._print_tool_call = lambda *args, **kw: None
    ts = a.toolset
    ts.file_changes = 2                            # 模拟已编辑 2 个文件
    n = {"i": 0}

    def chat():
        n["i"] += 1
        if n["i"] == 1:                            # 想直接收工 → 被闸门打回
            return SimpleNamespace(pi_streamed=False, choices=[SimpleNamespace(
                message=SimpleNamespace(content="完成", tool_calls=None))])
        if n["i"] == 2:                            # 调 verify → 测试通过 → 验证点推进
            return SimpleNamespace(pi_streamed=True, choices=[SimpleNamespace(
                message=SimpleNamespace(content="", tool_calls=[SimpleNamespace(
                    id="v1", function=SimpleNamespace(
                        name="verify", arguments="{}"))]))])
        return SimpleNamespace(pi_streamed=False, choices=[SimpleNamespace(  # 收工
            message=SimpleNamespace(content="全部完成", tool_calls=None))])

    a._chat = chat
    result = a.run("改点东西")
    assert result == "全部完成"
    assert n["i"] == 3
    assert any("尚未通过测试验证" in (m.get("content") or "")
               for m in a.messages if m.get("role") == "user")
    st = ts.ensure_verify_state()
    assert st["verified_at"] == 2                  # verify 成功推进了验证点


# ===== ③ 后台任务 =====

def test_background_task_lifecycle(tmp_path):
    ts = _ts(tmp_path)
    (tmp_path / "bg.py").write_text(
        "import time\nprint('ready', flush=True)\n"
        "print('work', flush=True)\ntime.sleep(30)\n", encoding="utf-8")
    out = ts.run_command("python bg.py", background=True)
    assert "[后台任务 t1]" in out and "task_output" in out
    deadline = time.time() + 10
    text = ""
    while time.time() < deadline:                  # 轮询直到输出出现
        text = ts.task_output("t1")
        if "work" in text:
            break
        time.sleep(0.2)
    assert "work" in text and "运行中" in text
    assert "已终止" in ts.task_output("t1", stop=True)
    assert "已退出" in ts.task_output("t1")
    assert "没有后台任务 t9" in ts.task_output("t9")


def test_close_services_kills_background(tmp_path):
    ts = _ts(tmp_path)
    (tmp_path / "sleepy.py").write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
    ts.run_command("python sleepy.py", background=True)
    proc = ts._bg_tasks["t1"]["proc"]
    ts.close_services()
    assert ts._bg_tasks == {}                      # 注册表已清空
    deadline = time.time() + 8
    while proc.poll() is None and time.time() < deadline:
        time.sleep(0.2)
    assert proc.poll() is not None                 # 进程树已被终止


# ===== ④ 研究子代理 =====

def test_agent_task_registry_and_guard(tmp_path):
    assert "agent_task" in _ts(tmp_path, "main").build()[0]
    assert "agent_task" not in _ts(tmp_path, "worker").build()[0]
    assert "agent_task" not in _ts(tmp_path, "readonly").build()[0]
    assert "verify" in _ts(tmp_path, "worker").build()[0]
    assert "verify" not in _ts(tmp_path, "readonly").build()[0]


def test_agent_task_spawns_readonly_subagent(tmp_path, monkeypatch):
    ts = _ts(tmp_path, "main")
    captured = {}

    class FakeAgent:
        def __init__(self, system_prompt=None, toolset=None, name=None, model=None):
            captured["toolset"], captured["model"] = toolset, model

        def run(self, task, max_turns=None, images=None):
            captured["task"], captured["max_turns"] = task, max_turns
            captured["last_turns"] = 3
            self.last_turns = 3
            return "结论：调研完成"

        def close(self):
            captured["closed"] = True

    monkeypatch.setattr("agent.CodingAgent", FakeAgent)
    out = ts.agent_task("理清 tools.py 的结构", max_turns=5)
    assert "结论：调研完成" in out
    assert captured["toolset"].role == "readonly"
    assert captured["closed"] is True
    assert captured["max_turns"] == 5
    ts2 = _ts(tmp_path, "worker")
    assert "只有主代理" in ts2.agent_task("x")


# ===== ⑤ git 状态注入 =====

def test_git_note_returns_status(tmp_path):
    def git(*a):
        subprocess.run(["git"] + list(a), cwd=str(tmp_path),
                       capture_output=True, check=True)
    git("init", "-q")
    git("config", "user.email", "t@t")
    git("config", "user.name", "t")
    (tmp_path / "a.txt").write_text("x", encoding="utf-8")
    git("add", ".")
    git("commit", "-qm", "init commit")
    (tmp_path / "b.txt").write_text("new", encoding="utf-8")     # 未提交改动
    note = _git_note(tmp_path)
    assert "git 快照" in note
    assert "b.txt" in note
    assert "init commit" in note
    assert "git status" in note                                  # 复核提示


def test_git_note_non_repo(tmp_path):
    assert _git_note(tmp_path) == ""


def test_agent_system_prompt_contains_git_note(tmp_path, monkeypatch):
    _pytest_repo(tmp_path)
    trust = pytest.importorskip("trust")
    trust.set_trust(tmp_path, True)

    def git(*a):
        subprocess.run(["git"] + list(a), cwd=str(tmp_path),
                       capture_output=True, check=True)
    git("init", "-q")
    git("config", "user.email", "t@t")
    git("config", "user.name", "t")
    git("add", ".")
    git("commit", "-qm", "base")
    a = CodingAgent(toolset=Toolset(tmp_path, "main", name="m"))
    a.close()
    assert "当前工作区（git 快照" in a.messages[0]["content"]
    # 刷新后仍保留（组装点唯一）
    a._refresh_system_prompt()
    assert "当前工作区（git 快照" in a.messages[0]["content"]
