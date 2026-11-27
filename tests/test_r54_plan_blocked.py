"""R54：计划 blocked 状态——把「卡住了」变成交给人的信号。

修复前只有 pending/in_progress/completed 三态：步骤卡住只能反复 in_progress，
烧完 PLAN_ENFORCE_NUDGES 后门禁放手，模型要么空转要么谎报 completed。
现在：blocked 必须带 reason；引擎下一轮开始前立即停止（不再花 API 钱），
打印「需要人工介入」，并把阻塞原因写进交接笔记。
"""
import config
import plan as PLAN
import pytest
import trust
from agent import CodingAgent
from tools import Toolset


def test_blocked_requires_reason(tmp_path):
    with pytest.raises(PLAN.PlanError, match="reason"):
        PLAN.update(tmp_path, [{"step": "调用外部 API", "status": "blocked"}])
    p = PLAN.update(tmp_path, [{"step": "调用外部 API", "status": "blocked",
                                "reason": "缺少 X_API_KEY"}])
    s = p["steps"][0]
    assert s["status"] == "blocked" and s["reason"] == "缺少 X_API_KEY"
    assert PLAN.has_blocked(p) and PLAN.blocked_steps(p)[0]["id"] == 1


def test_blocked_render_and_contract(tmp_path):
    PLAN.update(tmp_path, [{"step": "查文档", "status": "completed"},
                           {"step": "登录后台", "status": "blocked",
                            "reason": "需要管理员账号"}], goal="g")
    text = PLAN.render(PLAN.load(tmp_path))
    assert "⛔" in text and "需要管理员账号" in text
    contract = PLAN.contract_text(tmp_path)
    assert "blocked" in contract and "人工介入" in contract


def test_midrun_block_stops_without_extra_call(tmp_path, monkeypatch, config_module, capsys):
    """任务进行中标记 blocked：下一轮开始前立即停，不再花第二次 API 调用。"""
    import json
    from types import SimpleNamespace

    monkeypatch.chdir(tmp_path)
    config_module.SESSION_AUTOSAVE = False
    trust.set_trust(tmp_path, True)
    PLAN.update(tmp_path, [{"step": "写 a.py", "status": "in_progress"},
                           {"step": "部署", "status": "pending"}], goal="demo")
    a = CodingAgent(toolset=Toolset(tmp_path, "main", name="m"))
    a.close()
    a.attach_plan()
    calls = {"n": 0}
    tool_call = SimpleNamespace(
        id="t1",
        function=SimpleNamespace(name="update_plan", arguments=json.dumps({
            "steps": [{"step": "写 a.py", "status": "completed"},
                      {"step": "部署", "status": "blocked",
                       "reason": "需要生产环境密钥"}]})))
    blocked = SimpleNamespace(
        pi_streamed=True, usage=None,
        choices=[SimpleNamespace(
            message=SimpleNamespace(content="", tool_calls=[tool_call]))])

    def chat():
        calls["n"] += 1
        return blocked
    a._chat = chat
    out = a.run("按计划执行", max_turns=5)
    assert out is None and calls["n"] == 1          # 标记阻塞后没有第二次调用
    printed = capsys.readouterr().out
    assert "需要人工介入" in printed and "生产环境密钥" in printed
    assert PLAN.blocked_steps(PLAN.load(tmp_path))[0]["reason"] == "需要生产环境密钥"
    # 阻塞原因必须落到交接笔记，否则下一次会话不知道为什么停
    handoff_text = (tmp_path / ".jm" / "handoff.md").read_text(encoding="utf-8")
    assert "计划阻塞" in handoff_text and "生产环境密钥" in handoff_text


def test_new_user_message_gets_one_turn_to_unblock(tmp_path, monkeypatch, config_module,
                                                    capsys):
    """人工修好外部问题后能继续：新的用户指令必须放行一轮，让模型解除阻塞。

    否则门禁在第一轮就停，模型永远没机会调用 update_plan——计划死锁。"""
    from types import SimpleNamespace

    monkeypatch.chdir(tmp_path)
    config_module.SESSION_AUTOSAVE = False
    trust.set_trust(tmp_path, True)
    PLAN.update(tmp_path, [{"step": "部署", "status": "blocked",
                            "reason": "需要生产环境密钥"}], goal="demo")
    a = CodingAgent(toolset=Toolset(tmp_path, "main", name="m"))
    a.close()
    a.attach_plan()
    calls = {"n": 0}

    def chat():
        calls["n"] += 1
        return SimpleNamespace(pi_streamed=True, usage=None, choices=[SimpleNamespace(
            message=SimpleNamespace(content="密钥已配置，继续执行", tool_calls=None))])
    a._chat = chat
    out = a.run("密钥配好了，继续", max_turns=3)
    assert out == "密钥已配置，继续执行" and calls["n"] == 1
    assert "仍处于阻塞状态" in capsys.readouterr().out


def test_finish_gate_does_not_nudge_blocked(tmp_path, monkeypatch, config_module):
    """模型标记 blocked 后想收尾：不再强推，允许它报告情况。"""
    monkeypatch.chdir(tmp_path)
    config_module.SESSION_AUTOSAVE = False
    trust.set_trust(tmp_path, True)
    PLAN.update(tmp_path, [{"step": "部署", "status": "blocked",
                            "reason": "需要审批"}])
    a = CodingAgent(toolset=Toolset(tmp_path, "main", name="m"))
    a.close()
    a.attach_plan()
    assert a._plan_gate_on_finish() is False
    assert a._plan_nudges == 0


def test_update_plan_tool_reports_blocked(tmp_path, capsys):
    ws = Toolset(tmp_path, "readonly", name="plan")
    out = ws.update_plan([{"step": "迁移数据库", "status": "blocked",
                           "reason": "需要 DBA 审核"}])
    assert "已标记阻塞" in out and "DBA 审核" in out
    printed = capsys.readouterr().out
    assert config.PLAN_SENTINEL in printed


def test_get_plan_exposes_blocked(tmp_path):
    from app import Api
    Api.__init__  # 桥接方法存在性由 UI 测试覆盖；这里只验证数据面
    PLAN.update(tmp_path, [{"step": "部署", "status": "blocked", "reason": "缺权限"}])
    api = Api()
    api.workdir = tmp_path
    r = api.get_plan()
    assert r["blocked"] is True
    assert r["blocked_steps"][0]["reason"] == "缺权限"
    assert "需要人工介入" in r["text"] or "阻塞" in r["text"]


def test_plan_card_dismissible():
    """计划卡片可关闭且不再弹回：签名含 updated+进度，内容变化才会重新显示。"""
    import app as A
    assert "dismissedPlanSig" in A.HTML
    assert "planSig" in A.HTML
    assert "plan-close" in A.HTML
    # 关闭条件：引擎停止 / 已全部完成 / 同一版本已关闭
    assert "!isRunning || r.complete || planSig(r) === dismissedPlanSig" in A.HTML


def test_model_quick_switch_menu():
    """点模型名弹快速切换菜单（列出提供商 + 换当前厂商模型），不再强制进设置弹窗。"""
    import app as A
    # CSP 硬化后内联 onclick 已改为 data-act 事件委托
    assert 'data-act="toggleModelMenu"' in A.HTML and "onclick=" not in A.HTML
    assert 'id="modelMenu"' in A.HTML
    assert "pickActiveProviderModel" in A.HTML          # 拉取 /models 直接换模型
    assert "set_active_provider" in A.HTML              # 一键切换提供商
    assert "管理提供商（增删改）" in A.HTML              # 设置入口保留在菜单底部
