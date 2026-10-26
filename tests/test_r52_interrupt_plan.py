"""R52：中止路径交接、计划模式、运行中追加指令（stdin 分发器）。

取证背景：一次被反复打断的全栈改写在 23 万字符、40 轮上限后中止，
框架既没留交接笔记，也把用户的中途指令排队成了新任务（任务栈失控）。
"""
import io
import json
import time
from pathlib import Path
from types import SimpleNamespace

import config
import handoff
import stdin_broker as SB
import trust
from agent import CodingAgent
from tools import Toolset


# ===== ① 中止路径：写交接笔记 + 打印续跑摘要 =====

def test_abort_writes_handoff_and_summary(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    config.SESSION_AUTOSAVE = False
    trust.set_trust(tmp_path, True)
    monkeypatch.setattr("tools._confirm", lambda prompt: True)   # main 角色 diff 确认
    a = CodingAgent(toolset=Toolset(tmp_path, "main", name="m"))
    a.close()
    a.toolset.write_file("x.py", "V = 1\n")
    a.toolset._note_refusal("用户拒绝了危险命令: rd /s /q")
    n = {"i": 0}

    def chat():            # 第一轮写文件（产生改动），之后永远要求继续 → 逼到轮数上限
        n["i"] += 1
        if n["i"] == 1:
            call = SimpleNamespace(id="w1", function=SimpleNamespace(
                name="write_file", arguments='{"path": "new.py", "content": "A = 1"}'))
        else:
            call = SimpleNamespace(id=f"t{n['i']}", function=SimpleNamespace(
                name="read_file", arguments='{"path": "x.py"}'))
        return SimpleNamespace(pi_streamed=True, choices=[SimpleNamespace(
            message=SimpleNamespace(content="", tool_calls=[call]))])
    a._chat = chat
    a._print_tool_call = lambda *args: None       # 静音
    a.run("给 x.py 加注释", max_turns=2)
    out = capsys.readouterr().out
    assert "中止摘要" in out and "给 x.py 加注释" in out
    assert "--undo" in out
    p = handoff.path_for(tmp_path)
    assert p.exists()                              # 修复前：中止不写笔记
    text = p.read_text(encoding="utf-8")
    assert "加注释" in text and "x.py" in text


# ===== ③ 计划模式 =====

def test_plan_mode_is_readonly_and_saves_plan(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "calc.py").write_text("def add(a,b):\n    return a-b\n", encoding="utf-8")
    import agent as AG
    monkeypatch.setattr("sys.argv", ["agent.py", "--plan", "给 calc.py 修复并出计划"])
    # 拦截真实模型：模拟返回一份计划
    orig = AG.CodingAgent.run

    def fake_run(self, task, max_turns=None, images=None):
        assert "计划模式" in self.messages[0]["content"]
        assert "write_file" not in self.registry        # 只读工具集
        return "## 计划\n1. 修 return\n2. 加测试"
    monkeypatch.setattr(AG.CodingAgent, "run", fake_run)
    AG.main()
    p = tmp_path / ".jm" / "plan.md"
    assert p.exists() and "修 return" in p.read_text(encoding="utf-8")
    assert (tmp_path / "calc.py").read_text(encoding="utf-8").endswith("return a-b\n")


# ===== ② stdin 分发器 =====

def test_broker_dispatches_task_approval_guidance():
    b = SB.Broker(io.StringIO("任务一\ny\n请顺便加日志\n"))
    time.sleep(0.3)
    assert b.next_task("") == "任务一"
    assert b.ask("") is True                       # y 交给审批
    assert b.drain_guidance() == ["请顺便加日志"]   # 非答案 → 追加指令
    assert b.next_task("") is None                 # EOF


def test_broker_guidance_not_taken_as_approval():
    """审批等待时先到的非 y/n 行不能当答案（否则会误批准）。"""
    b = SB.Broker(io.StringIO("先别改测试\nn\n"))
    time.sleep(0.3)
    assert b.ask("") is False                      # 取到的是 n
    assert b.drain_guidance() == ["先别改测试"]


def test_confirm_uses_broker_when_active(monkeypatch):
    import tools
    b = SB.Broker(io.StringIO("y\n"))
    time.sleep(0.2)
    monkeypatch.setattr(SB, "_broker", b)
    assert tools._confirm("确认？") is True         # 走 broker，不读 input()


def test_running_task_receives_guidance(tmp_path, monkeypatch):
    """运行中追加的指令注入当前对话，并带"不要重开任务"标记。"""
    monkeypatch.chdir(tmp_path)
    config.SESSION_AUTOSAVE = False
    trust.set_trust(tmp_path, True)
    a = CodingAgent(toolset=Toolset(tmp_path, "main", name="m"))
    a.close()
    b = SB.Broker(io.StringIO("不要修改任何文件\n"))
    time.sleep(0.2)
    monkeypatch.setattr(SB, "_broker", b)
    a._print_tool_call = lambda *args: None
    calls = {"i": 0}

    def chat():
        calls["i"] += 1
        if calls["i"] == 1:     # 第一轮调工具（给 guidance 注入留出轮次）
            return SimpleNamespace(pi_streamed=True, choices=[SimpleNamespace(
                message=SimpleNamespace(content="", tool_calls=[SimpleNamespace(
                    id="t1", function=SimpleNamespace(
                        name="read_file", arguments='{"path": "a.txt"}'))]))])
        return SimpleNamespace(pi_streamed=True, choices=[SimpleNamespace(
            message=SimpleNamespace(content="好的，遵守补充要求", tool_calls=None))])
    (tmp_path / "a.txt").write_text("x\n", encoding="utf-8")
    a._chat = chat
    a.run("分析项目")
    joined = "\n".join(str(m.get("content")) for m in a.messages)
    assert "不要修改任何文件" in joined
    assert "不要重开任务" in joined
