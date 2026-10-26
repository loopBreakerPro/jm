"""R61：停止后自动恢复 + 界面反馈。

事故：点停止后直接发消息，GUI 在同一槽位重启了**没有 --resume** 的新引擎，
上下文清零；同时界面把"已发送，等待模型"一直挂着，没有任何进度/无输出提示。
"""
import json
from types import SimpleNamespace

import openai
import pytest

import app as A
import config
import sandbox
import session as S
import stdin_broker
import trust
from agent import CodingAgent
from app import AgentProcess
from tools import Toolset


def test_note_line_captures_session_file(tmp_path):
    ap = AgentProcess("agent", tmp_path)
    ap._note_line("编程智能体已启动（模型: deepseek-flash），输入任务开始")
    assert ap.session_file is None
    ap._note_line("本会话记录: sessions/session-20261026-004932-367d48.jsonl")
    assert ap.session_file == "sessions/session-20261026-004932-367d48.jsonl"


def test_restart_auto_resumes_previous_session(tmp_path, monkeypatch):
    calls = {}

    class FakeProc:
        def __init__(self, argv, **kwargs):
            calls["argv"] = list(argv)
            self.stdout = iter(())
            self.stdin = None
            self.pid = 1

        def poll(self):
            return 0

    monkeypatch.setattr(A.subprocess, "Popen", FakeProc)
    (tmp_path / "sessions").mkdir()
    (tmp_path / "sessions" / "s.jsonl").write_text("", encoding="utf-8")
    ap = AgentProcess("agent", tmp_path)
    ap.session_file = "sessions/s.jsonl"
    ap._ever_started = True                 # 模拟“停止后重启”
    ap.start()
    argv = calls["argv"]
    assert "--resume" in argv
    assert argv[argv.index("--resume") + 1] == "sessions/s.jsonl"


def test_team_mode_also_auto_resumes(tmp_path, monkeypatch):
    """团队模式现在也支持自动 resume（引擎打印 state 文件路径）。"""
    calls = {}

    class FakeProc:
        def __init__(self, argv, **kwargs):
            calls["argv"] = list(argv)
            self.stdout = iter(())
            self.stdin = None
            self.pid = 1

        def poll(self):
            return 0

    monkeypatch.setattr(A.subprocess, "Popen", FakeProc)
    (tmp_path / "sessions").mkdir()
    (tmp_path / "sessions" / "team-state.json").write_text("{}", encoding="utf-8")
    ap = AgentProcess("team", tmp_path)
    ap.session_file = "sessions/team-state.json"
    ap._ever_started = True
    ap.start()
    assert "--resume" in calls["argv"]


def test_first_start_does_not_resume(tmp_path, monkeypatch):
    calls = {}

    class FakeProc:
        def __init__(self, argv, **kwargs):
            calls["argv"] = list(argv)
            self.stdout = iter(())
            self.stdin = None
            self.pid = 1

        def poll(self):
            return 0

    monkeypatch.setattr(A.subprocess, "Popen", FakeProc)
    AgentProcess("agent", tmp_path).start()
    assert "--resume" not in calls["argv"]


def test_sandbox_passes_engine_args_after_script(tmp_path):
    cmd = sandbox.build_run_command(tmp_path, engine_args=["--resume", "sessions/s.jsonl"])
    assert cmd[-2:] == ["--resume", "sessions/s.jsonl"]


def test_load_session_drops_incomplete_tool_tail(tmp_path):
    f = tmp_path / "s.jsonl"
    S.write_meta(f, "a")
    S.append_event(f, {"type": "msg", "msg": {"role": "user", "content": "x"}})
    S.append_event(f, {"type": "msg", "msg": {
        "role": "assistant", "content": "",
        "tool_calls": [{"id": "c1", "type": "function",
                        "function": {"name": "read_file", "arguments": "{}"}}]}})
    _, msgs = S.load_session(f)
    assert [m["role"] for m in msgs] == ["user"]      # 未完成工具组被丢弃

    S.append_event(f, {"type": "msg",
                       "msg": {"role": "tool", "tool_call_id": "c1", "content": "ok"}})
    _, msgs = S.load_session(f)
    assert [m["role"] for m in msgs] == ["user", "assistant", "tool"]


def test_partial_multi_tool_tail_is_dropped(tmp_path):
    f = tmp_path / "s.jsonl"
    S.write_meta(f, "a")
    S.append_event(f, {"type": "msg", "msg": {"role": "user", "content": "x"}})
    S.append_event(f, {"type": "msg", "msg": {
        "role": "assistant", "content": "",
        "tool_calls": [{"id": "c1", "type": "function",
                        "function": {"name": "read_file", "arguments": "{}"}},
                       {"id": "c2", "type": "function",
                        "function": {"name": "grep", "arguments": "{}"}}]}})
    S.append_event(f, {"type": "msg",
                       "msg": {"role": "tool", "tool_call_id": "c1", "content": "ok"}})
    _, msgs = S.load_session(f)
    assert [m["role"] for m in msgs] == ["user"]


def test_guidance_strips_task_sentinel(tmp_path, monkeypatch, config_module):
    """运行中追加的消息走 GUI 任务协议：注入前必须剥掉哨兵和 JSON。"""
    monkeypatch.chdir(tmp_path)
    config_module.SESSION_AUTOSAVE = False
    trust.set_trust(tmp_path, True)
    a = CodingAgent(toolset=Toolset(tmp_path, "main", name="m"))
    a.close()

    class FakeBroker:
        def __init__(self):
            self.sent = False

        def drain_guidance(self):
            if self.sent:
                return []
            self.sent = True
            return [config.TASK_SENTINEL
                    + json.dumps({"task": "是卡住了吗", "images": []})]

    monkeypatch.setattr(stdin_broker, "active", lambda: True)
    monkeypatch.setattr(stdin_broker, "get", lambda: FakeBroker())
    a._chat = lambda: SimpleNamespace(
        pi_streamed=True, usage=None,
        choices=[SimpleNamespace(message=SimpleNamespace(content="收到", tool_calls=None))])
    a.run("任务")
    joined = "\n".join(str(m.get("content")) for m in a.messages)
    assert "是卡住了吗" in joined
    assert "@@PI-TASK@@" not in joined


def test_guidance_arriving_at_finish_extends_run(tmp_path, monkeypatch, config_module):
    """模型已给出最终回答时，收尾前到的追加指令不能被留到下一个任务。"""
    monkeypatch.chdir(tmp_path)
    config_module.SESSION_AUTOSAVE = False
    trust.set_trust(tmp_path, True)
    a = CodingAgent(toolset=Toolset(tmp_path, "main", name="m"))
    a.close()
    calls = {"chat": 0, "drain": 0}

    class FakeBroker:
        def drain_guidance(self):
            calls["drain"] += 1
            if calls["drain"] == 2:            # 第一轮收尾时到达
                return [config.TASK_SENTINEL
                        + json.dumps({"task": "补充要求", "images": []})]
            return []

    monkeypatch.setattr(stdin_broker, "active", lambda: True)
    monkeypatch.setattr(stdin_broker, "get", lambda: FakeBroker())

    def chat():
        calls["chat"] += 1
        return SimpleNamespace(
            pi_streamed=True, usage=None,
            choices=[SimpleNamespace(
                message=SimpleNamespace(content=f"答案{calls['chat']}", tool_calls=None))])

    a._chat = chat
    out = a.run("任务", max_turns=5)
    assert calls["chat"] == 2                  # 追加指令触发了一轮补充
    assert out == "答案2"
    joined = "\n".join(str(m.get("content")) for m in a.messages)
    assert "补充要求" in joined


def test_api_client_has_timeout(tmp_path, monkeypatch, config_module):
    """半开连接不能无限挂起：客户端必须带超时，重试由引擎自己控制。"""
    import agent as A_mod
    captured = {}

    class FakeOpenAI:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    monkeypatch.setattr(A_mod, "OpenAI", FakeOpenAI)
    monkeypatch.chdir(tmp_path)
    config_module.SESSION_AUTOSAVE = False
    trust.set_trust(tmp_path, True)
    a = CodingAgent(toolset=Toolset(tmp_path, "main", name="m"))
    assert captured["timeout"] == config_module.API_TIMEOUT
    assert captured["max_retries"] == 0
    a.close()


def test_chat_stops_after_two_timeouts(tmp_path, monkeypatch, config_module):
    """半开连接：超时最多重试两次，不能 5 × 120s 拖十分钟。"""
    monkeypatch.chdir(tmp_path)
    config_module.SESSION_AUTOSAVE = False
    config_module.STREAM = False
    config_module.API_RETRIES = 5
    trust.set_trust(tmp_path, True)
    a = CodingAgent(toolset=Toolset(tmp_path, "main", name="m"))
    calls = {"n": 0}

    def create(**kwargs):
        calls["n"] += 1
        raise openai.APITimeoutError(request=SimpleNamespace())

    a.client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    monkeypatch.setattr("agent.time.sleep", lambda s: None)
    with pytest.raises(openai.APITimeoutError):
        a._chat()
    assert calls["n"] == 2
    a.close()


def test_feedback_ui_wired():
    html = A.HTML
    assert "activityStart(label, reset)" in html
    assert "无输出" in html                 # 90s 无输出 watchdog
    assert "[发送失败]" in html              # 发送失败不再静默
    assert "[已加入当前任务]" in html        # 运行中追加指令的即时反馈
    assert "handleLine: " in html            # 单行渲染异常不再吞掉整批
    assert "界面轮询失败" in html
    assert "启动中…" in html
    assert "本轮完成" in html                # 完成分隔线 + 状态栏
    assert "有新输出，点击查看" in html       # 用户不在底部时的提示
