"""R53：计划模式（对齐 Codex Plan Mode 的结构化契约）。

关键设计（与 Codex 的差异均有意为之）：
  · 计划用 JSON（.jm/plan.json）而非 <proposed_plan> 标签——工具通道可校验；
  · update_plan 每次提交**完整列表**，状态 pending/in_progress/completed；
  · 计划文件受保护：只有 update_plan 能写；
  · 执行模式有"完成闸门"：未完成时强推（有界 PLAN_ENFORCE_NUDGES）；
  · 批准后落盘 approved（原子），保留/清空上下文都复用已有会话机制。
"""
import json
from pathlib import Path
from types import SimpleNamespace

import config
import plan as PLAN
import pytest
import trust
from agent import CodingAgent
from tools import Toolset


def test_normalize_and_validate(tmp_path):
    p = PLAN.update(tmp_path, [{"step": "a", "status": "in_progress"},
                               {"step": "b"}], goal="目标")
    assert [s["status"] for s in p["steps"]] == ["in_progress", "pending"]
    assert p["steps"][1]["id"] == 2 and p["goal"] == "目标"
    with pytest.raises(PLAN.PlanError, match="最多一个"):
        PLAN.update(tmp_path, [{"step": "a", "status": "in_progress"},
                               {"step": "b", "status": "in_progress"}])
    with pytest.raises(PLAN.PlanError, match="非空"):
        PLAN.update(tmp_path, [])
    with pytest.raises(PLAN.PlanError, match="状态非法"):
        PLAN.update(tmp_path, [{"step": "a", "status": "done"}])


def test_update_plan_tool_emits_event_and_protects_file(tmp_path, capsys):
    ws = Toolset(tmp_path, "readonly", name="plan")
    assert "update_plan" in ws.build()[0]          # 计划模式可用
    out = ws.update_plan([{"step": "写 a.py", "status": "pending"}], goal="g")
    assert "☐" in out and "写 a.py" in out
    printed = capsys.readouterr().out
    assert config.PLAN_SENTINEL in printed         # 界面事件
    assert (tmp_path / ".jm" / "plan.json").exists()
    # 计划文件受保护：write_file / edit_file 不得改
    main = Toolset(tmp_path, "main", name="m")
    assert "受保护路径" in main.write_file(".jm/plan.json", "{}")


def test_approve_is_persisted(tmp_path):
    PLAN.update(tmp_path, [{"step": "a"}])
    assert PLAN.load(tmp_path)["approved"] is False
    PLAN.approve(tmp_path)
    assert PLAN.load(tmp_path)["approved"] is True


def _agent(tmp_path):
    trust.set_trust(tmp_path, True)
    a = CodingAgent(toolset=Toolset(tmp_path, "main", name="m"))
    a.close()
    return a


def test_plan_contract_injected_and_gate_enforces(tmp_path, monkeypatch, config_module):
    """未完成计划 → 模型想收工被强推，且次数有界；注入契约到系统提示。"""
    monkeypatch.chdir(tmp_path)
    config_module.SESSION_AUTOSAVE = False
    config_module.PLAN_ENFORCE_NUDGES = 2
    PLAN.update(tmp_path, [{"step": "写 a.py", "status": "pending"}], goal="demo")
    a = _agent(tmp_path)
    assert a.attach_plan() is True
    assert "已批准的执行计划" in a.messages[0]["content"]
    calls = {"n": 0}

    def chat():                               # 每次都想直接收工
        calls["n"] += 1
        return SimpleNamespace(pi_streamed=True, choices=[SimpleNamespace(
            message=SimpleNamespace(content="我完成了", tool_calls=None))])
    a._chat = chat
    out = a.run("按计划执行", max_turns=10)
    assert calls["n"] == 3                    # 1 次正常 + 2 次强推
    assert out == "我完成了"
    nudges = [m for m in a.messages if "系统检查" in str(m.get("content"))]
    assert len(nudges) == 2                   # 有界，不会死循环


def test_gate_releases_when_plan_complete(tmp_path, monkeypatch, config_module):
    monkeypatch.chdir(tmp_path)
    config_module.SESSION_AUTOSAVE = False
    PLAN.update(tmp_path, [{"step": "a", "status": "completed"}], goal="g")
    a = _agent(tmp_path)
    a.attach_plan()
    calls = {"n": 0}

    def chat():
        calls["n"] += 1
        return SimpleNamespace(pi_streamed=True, choices=[SimpleNamespace(
            message=SimpleNamespace(content="完成", tool_calls=None))])
    a._chat = chat
    assert a.run("x") == "完成" and calls["n"] == 1


def test_plan_mode_has_no_write_tools(tmp_path):
    """计划阶段物理上无法改代码（只有只读工具 + update_plan）。"""
    reg = Toolset(tmp_path, "readonly", name="plan").build()[0]
    for forbidden in ("write_file", "edit_file", "run_command"):
        assert forbidden not in reg


def test_compound_state_in_plan_status_reminder(tmp_path, monkeypatch, config_module):
    """计划状态提醒包含当前步骤（帮模型不跑偏）。"""
    monkeypatch.chdir(tmp_path)
    config_module.SESSION_AUTOSAVE = False
    PLAN.update(tmp_path, [{"step": "第一步", "status": "completed"},
                           {"step": "第二步", "status": "in_progress"}], goal="g")
    a = _agent(tmp_path)
    a.attach_plan()
    a._plan_gate_before_turn()
    joined = "\n".join(str(m.get("content")) for m in a.messages)
    assert "进度 1/2" in joined and "第二步" in joined


def test_status_and_think_events_wired():
    """活动指示器：引擎发 thinking/idle，界面解析 STATUS/THINK 并渲染。"""
    import app as A
    src = open(A.__file__, encoding="utf-8").read()
    assert "@@PI-STATUS@@" in A.HTML and "@@PI-THINK@@" in A.HTML
    assert "activityStart" in A.HTML and "showThink" in A.HTML
    # 哨兵切片必须用常量长度（曾因硬编码 12 vs 11 导致工具事件解析失败）
    assert "l.slice(ti + TOOL.length)" in A.HTML
    assert "l.slice(ti + 12)" not in A.HTML


def test_engine_emits_thinking_and_idle(tmp_path, monkeypatch, config_module, capsys):
    """每次调用模型前发 thinking；任务终止时发 idle（否则界面永远转）。"""
    monkeypatch.chdir(tmp_path)
    config_module.SESSION_AUTOSAVE = False
    trust.set_trust(tmp_path, True)
    a = CodingAgent(toolset=Toolset(tmp_path, "main", name="m"))
    a.close()
    a._stdout_is_tty = lambda: False
    from types import SimpleNamespace
    config_module.STREAM = False          # 走非流式路径，仍经过 _chat（thinking 在此发出）
    resp = SimpleNamespace(usage=None, choices=[SimpleNamespace(
        message=SimpleNamespace(content="完成", tool_calls=None))])
    a.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
        create=lambda **kw: resp)))
    a.run("x", max_turns=2)
    out = capsys.readouterr().out
    assert config.STATUS_SENTINEL + '{"state": "thinking"}' in out or "thinking" in out
    assert '"idle"' in out
def test_load_rejects_corrupted_plan(tmp_path):
    """手改/半写的 plan.json（steps 缺 status/id 或 steps 是字符串）必须按
    不存在处理——此前 load() 放行，render 直接取 s['status'] 让
    --execute-plan 启动即 traceback。"""
    import plan as _plan
    d = tmp_path / ".jm"
    d.mkdir()
    (d / "plan.json").write_text('{"version":1,"steps":[{"step":"x"}]}',
                                 encoding="utf-8")
    loaded = _plan.load(tmp_path)
    assert loaded and loaded["steps"][0]["status"] == "pending"
    text = _plan.render(loaded)                     # 修复前 KeyError 'status'
    assert "x" in text
    (d / "plan.json").write_text('{"version":1,"steps":"broken"}', encoding="utf-8")
    assert _plan.load(tmp_path) is None             # 整份拒绝
