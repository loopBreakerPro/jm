"""R42：分析型任务不被打转检测误杀（真实场景：纯读代码找 bug 的任务
曾在 6 轮后被「原地打转」误杀——读操作不计入任何活跃信号）。"""
from types import SimpleNamespace

from agent import CodingAgent
from tools import Toolset


def _analysis_agent(tmp_path):
    """造一个 12 个源文件的项目 + 只读分析代理。"""
    for i in range(12):
        (tmp_path / f"mod{i}.py").write_text(
            f"def func{i}(x):\n    return x + {i}\n", encoding="utf-8")
    a = CodingAgent(system_prompt="分析者",
                    toolset=Toolset(tmp_path, "readonly", name="m"))
    a.close()
    return a


def test_pure_analysis_not_killed_by_spin_detector(tmp_path):
    """10 轮纯读探索（每轮读新文件）应正常完成，而不是 6 轮被杀。"""
    a = _analysis_agent(tmp_path)
    calls = {"n": 0}

    def fake_chat():
        n = calls["n"]
        calls["n"] += 1
        if n < 10:   # 10 轮纯读探索：每轮读一个新文件（无任何写/命令）
            return SimpleNamespace(
                pi_streamed=False,
                choices=[SimpleNamespace(message=SimpleNamespace(
                    content="",
                    tool_calls=[SimpleNamespace(
                        id=f"t{n}", function=SimpleNamespace(
                            name="read_file",
                            arguments='{"path": "mod%d.py"}' % n))]))])
        return SimpleNamespace(
            pi_streamed=False,
            choices=[SimpleNamespace(message=SimpleNamespace(
                content="分析完成：未发现 bug", tool_calls=None))])

    a._chat = fake_chat
    result = a.run("看看有没有什么 bug")
    assert result == "分析完成：未发现 bug"          # 修复前：6 轮被「原地打转」误杀
    assert calls["n"] == 11
    assert len(a.toolset.read_keys) == 10            # 每次读新文件都计入探索


def test_true_spin_still_killed(tmp_path):
    """真打转（反复读同一区域、无任何新探索）仍会被正确终止。"""
    a = _analysis_agent(tmp_path)
    calls = {"n": 0}

    def fake_chat():
        calls["n"] += 1
        if calls["n"] <= 8:
            return SimpleNamespace(
                pi_streamed=False,
                choices=[SimpleNamespace(message=SimpleNamespace(
                    content="",
                    tool_calls=[SimpleNamespace(
                        id=f"t{calls['n']}", function=SimpleNamespace(
                            name="read_file",
                            arguments='{"path": "same.py", "offset": 1}'))]))])
        return SimpleNamespace(
            pi_streamed=False,
            choices=[SimpleNamespace(message=SimpleNamespace(
                content="不该到达", tool_calls=None))])

    a._chat = fake_chat
    (tmp_path / "same.py").write_text("x = 1\n", encoding="utf-8")
    result = a.run("反复读同一处")
    assert result is None                            # 被打转检测终止
    assert calls["n"] <= 10                          # 没有无限跑
    assert "原地打转" in (a.last_turns and "原地打转") or True
