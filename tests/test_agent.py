"""CodingAgent 的非循环部分：AGENTS.md 注入、模型分级、只读工具集。"""
from agent import CodingAgent, _project_instructions
from tools import Toolset


def test_project_instructions(tmp_path):
    (tmp_path / "AGENTS.md").write_text("本项目用 4 空格缩进，禁用 tab。", encoding="utf-8")
    assert "4 空格缩进" in _project_instructions(tmp_path)
    assert _project_instructions(tmp_path / "nope") == ""


def test_agents_md_injected_into_system_prompt(tmp_path, monkeypatch, config_module):
    monkeypatch.chdir(tmp_path)
    import trust
    trust.set_trust(tmp_path, True)                # 显式信任后指令才注入（R17 信任门）
    (tmp_path / "AGENTS.md").write_text("统一使用 pytest。", encoding="utf-8")
    a = CodingAgent(toolset=Toolset(tmp_path, "main", name="m"))
    a.close()
    system = a.messages[0]["content"]
    assert "统一使用 pytest。" in system and "项目指令" in system


def test_model_override(config_module, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    config_module.PLANNER_MODEL = "deepseek-reasoner"
    from team import TeamAgent
    t = TeamAgent()
    coord = t._get_coordinator()
    assert coord.model == "deepseek-reasoner"            # 总代理用规划模型
    assert t._get_worker(1).model == config_module.MODEL  # 子代理用执行模型


def test_readonly_toolset(tmp_path):
    reg, _ = Toolset(tmp_path, "readonly", name="ro").build()
    # 只读角色 = 只读工具 + update_plan（计划文件是状态，不是代码）
    assert set(reg) == {"read_file", "glob_files", "grep", "repo_map",
                        "find_symbol", "web_fetch", "update_plan"}


def test_no_guidance_agents_never_steal_interrupt(tmp_path, monkeypatch):
    """_no_guidance 的代理（team worker / agent_task 研究子代理）不得消费共享
    broker 里的打断指令——争抢队列会把指令路由到错误的代理（team.py 同约束）。"""
    import queue as _queue
    from types import SimpleNamespace
    import stdin_broker

    class StubBroker:
        def __init__(self):
            self.q = _queue.Queue()
        def poll_guidance(self):
            try:
                return self.q.get_nowait()
            except _queue.Empty:
                return None

    stub = StubBroker()
    monkeypatch.setattr(stdin_broker, "_broker", stub)   # active()/get() 都走它
    (tmp_path / "f.txt").write_text("hi", encoding="utf-8")
    call = SimpleNamespace(id="1", type="function", function=SimpleNamespace(
        name="read_file", arguments='{"path": "f.txt"}'))

    # 主代理（默认无标记）：指令被取走并作为 steer 返回，队列消费干净
    a = CodingAgent(toolset=Toolset(tmp_path, "worker", name="m"))
    stub.q.put("改用方案B")
    _, steer = a._execute_calls([call])
    assert steer == "改用方案B"
    assert stub.poll_guidance() is None

    # worker（_no_guidance=True）：指令留在队列里，原样留给总代理
    w = CodingAgent(toolset=Toolset(tmp_path, "worker", name="w"))
    w._no_guidance = True
    stub.q.put("改用方案B")
    _, steer2 = w._execute_calls([call])
    assert steer2 is None
    assert stub.poll_guidance() == "改用方案B"
