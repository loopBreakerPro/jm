"""R20：多会话共存（同一项目下多个引擎并行、互不干扰）与会话级权限模式。"""
import json
import subprocess
import sys
from collections import deque
import time
from pathlib import Path

import config
from agent import CodingAgent
from types import SimpleNamespace
import hooks
from app import AgentProcess


def test_two_sessions_coexist_independent(tmp_path):
    """两个引擎会话同时运行：各自独立收发，切换/停止互不影响（核心需求）。
    用确定性 stub 引擎——真实模型延迟不应影响单元测试（真实链路由评测覆盖）。"""
    script = Path(__file__).resolve().parents[1] / "tests" / "echo_stub.py"

    s1 = AgentProcess("agent", tmp_path)
    s1._argv = lambda: [sys.executable, "-u", str(script)]
    s2 = AgentProcess("agent", tmp_path)
    s2._argv = lambda: [sys.executable, "-u", str(script)]
    assert s1.start() and s2.start()
    deadline = time.time() + 20
    while time.time() < deadline and not (s1.running() and s2.running()):
        time.sleep(0.1)
    assert s1.running() and s2.running()
    s1.send("task-aaa"); s2.send("task-bbb")
    out1, out2 = "", ""
    deadline = time.time() + 20
    while time.time() < deadline and not ("GOT:task-aaa" in out1 and "GOT:task-bbb" in out2):
        out1 += "\n".join(s1.drain())
        out2 += "\n".join(s2.drain())
        time.sleep(0.1)
    assert "GOT:task-aaa" in out1 and "GOT:task-bbb" in out2  # 各自拿到各自的回答（哨兵 JSON 单行）
    s1.stop()
    assert not s1.running() and s2.running()        # 停止一个不影响另一个
    s2.send("task-ccc")
    out2b = ""
    deadline = time.time() + 15
    while time.time() < deadline and "GOT:task-ccc" not in out2b:
        out2b += "\n".join(s2.drain()); time.sleep(0.1)
    assert "GOT:task-ccc" in out2b
    s2.stop()


def test_resume_exec_plan_upgrades_toolset(tmp_path, monkeypatch, config_module):
    """--execute-plan 恢复计划阶段会话必须升级为主代理：计划阶段 meta 是
    plan/readonly，原样恢复会让"批准后保留上下文执行"拿到只读工具集，
    整条主路径（web/桌面 approve_plan 默认 keep）端到端不可用。
    不带 --execute-plan 的恢复保持只读（不静默升级）。"""
    import session as _session
    monkeypatch.chdir(tmp_path)
    config_module.SESSION_DIR = str(tmp_path / "sessions")
    config_module.LOG_DIR = "logs"
    p = _session.new_session_path("plan-phase")
    _session.write_meta(p, "main", forked_from=None, role="readonly", mode="plan")
    a = CodingAgent.resume(p, upgrade_exec=True)
    assert a.toolset.role == "main"
    reg, _ = a.toolset.build()
    assert {"write_file", "edit_file", "run_command"} <= set(reg)
    a.close()
    b = CodingAgent.resume(p)
    assert b.toolset.role == "readonly"
    b.close()


def test_peek_multi_consumer_cursor(tmp_path):
    """peek 非消费读：两个标签页各持游标独立取行互不瓜分（drain 的全局游标
    先到先得，第二个标签页只能看到一半输出）。环形覆盖后返回缓冲内最早
    可给内容 + 真实总数，缺口由调用方据 after+len(out)<total 判定。"""
    ap = AgentProcess("agent", tmp_path)
    for i in range(5):
        with ap.lock:
            ap.lines.append(f"line-{i}")
            ap.total += 1
    out_a, total_a = ap.peek(0)
    assert out_a == [f"line-{i}" for i in range(5)] and total_a == 5
    assert ap.peek(0)[0] == out_a                # 非消费：重复读结果一致
    out_b, total_b = ap.peek(3)                  # 第二个消费者从自己的游标读
    assert out_b == ["line-3", "line-4"] and total_b == 5
    with ap.lock:
        ap.lines.append("line-5")
        ap.total += 1
    assert ap.peek(5) == (["line-5"], 6)         # 各自续读新行
    assert ap.peek(99) == ([], 6)                # 游标超前 → 空
    ap.lines = deque(ap.lines, maxlen=3)         # 模拟环形覆盖：只剩 3 行
    out_gap, total_gap = ap.peek(0)
    assert total_gap == 6 and len(out_gap) == 3  # 缓冲整体返回，不越界不空转


def test_titles_from_first_task(tmp_path):
    s = AgentProcess("agent", tmp_path)
    s.send.__self__  # 触及属性即可
    assert s.title == "新会话"
    # 标题在 send 时更新（引擎未启动也记录）
    p = s.proc
    s.title = "新会话"
    from app import AgentProcess as AP
    ap = AP("agent", tmp_path)
    ap.proc = None
    ap.send("帮我修复登录 bug")
    assert ap.title == "帮我修复登录 bug"


def test_argv_includes_mode_flags(tmp_path):
    s = AgentProcess("agent", tmp_path, approval="yolo", readonly=True)
    argv = " ".join(s._argv())
    assert "--read-only" in argv and "--approval-mode yolo" in argv
    s2 = AgentProcess("agent", tmp_path)
    argv2 = " ".join(s2._argv())
    assert "--read-only" not in argv2 and "--approval-mode" not in argv2


def test_yolo_auto_approves_dangerous(tmp_path, config_module, monkeypatch):
    """完全权限：危险命令自动批准执行，不再弹确认。"""
    monkeypatch.setattr(config, "APPROVAL_MODE", "yolo")
    ws = Toolset if False else None
    from tools import Toolset
    ws = Toolset(tmp_path, "main", name="m")
    out = ws.run_command("echo yolo-ok")            # 危险清单外的命令直接执行
    assert "exit_code=0" in out
    # 危险清单内（main 角色本应 input 确认）——yolo 下不再阻塞：
    # 用一个非交互可验证的路径：_confirm 直接返回 True
    from tools import _confirm
    assert _confirm("任何提示") is True
    monkeypatch.setattr(config, "APPROVAL_MODE", "ask")
    import builtins
    monkeypatch.setattr(builtins, "input", lambda *a, **k: "n")
    assert _confirm("任何提示") is False


def test_yolo_not_inherited_by_workers(tmp_path, monkeypatch, config_module):
    """完全权限不继承给子代理：ask 规则对子代理仍是拒绝。"""
    monkeypatch.setattr(config, "APPROVAL_MODE", "yolo")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(config, "PI_DIR", tmp_path)
    (tmp_path / "permissions.json").write_text(json.dumps({"ask": [r"^read_file"]}),
                                               encoding="utf-8")
    config_module.PERMISSIONS_ENABLE = True
    from agent import CodingAgent
    from tools import Toolset
    a = CodingAgent(system_prompt="w", toolset=Toolset(tmp_path, "worker", name="w"))
    a.close()
    call = SimpleNamespace(function=SimpleNamespace(
        name="read_file", arguments=json.dumps({"path": "x"})))
    out = a._execute(call)
    assert "子代理等同拒绝" in out                   # yolo 不改变子代理的 ask 语义


def test_readonly_session_has_no_write_tools(tmp_path, config_module):
    from agent import CodingAgent
    from tools import Toolset
    ws = Toolset(tmp_path, "readonly", name="ro")
    a = CodingAgent(system_prompt="r", toolset=ws)
    a.close()
    reg = a.registry
    assert "write_file" not in reg and "edit_file" not in reg and "run_command" not in reg


def test_api_multi_session_pool(tmp_path, monkeypatch, config_module):
    """Api 会话池：新建/切换/列出/关闭，互不干扰。"""
    import app as A
    monkeypatch.chdir(tmp_path)
    api = A.Api()
    api.workdir = tmp_path
    k1 = api.create_session("agent", "ask")
    k2 = api.create_session("agent", "yolo")
    assert api.active == k2 and len(api.list_active()) == 2
    assert api.switch_session(k1)["ok"] is True and api.active == k1
    # 各自元数据独立
    meta = api.meta
    assert meta[k1]["approval"] == "ask" and meta[k2]["approval"] == "yolo"
    # 关闭一个不影响另一个
    api.close_session(k1)
    assert k1 not in api.sessions and api.active is None and api.sessions[k2] is None  # 关闭的是活动会话 → active 置空
    api.close_session(k2)


def test_switch_project_clears_sessions(tmp_path, monkeypatch, config_module):
    monkeypatch.chdir(tmp_path)
    import app as A
    api = A.Api()
    api.workdir = tmp_path
    api.create_session("agent", "ask")
    other = tmp_path / "other"; other.mkdir()
    api.select_project(str(other))
    assert api.sessions == {} and api.active is None
