"""R29：切换会话保留可见历史 + 载入转写 + 进度点数据。"""
import json
import sys
from pathlib import Path

import config
import session as S
from app import Api, AgentProcess


def _mk_session(tmp_path, name, user_text, assistant_reply):
    S.TASK_SENTINEL_S = None
    f = tmp_path / "sessions" / f"session-{name}.jsonl"
    f.parent.mkdir(parents=True, exist_ok=True)
    S.append_event(f, {"v": 1, "type": "meta", "name": name, "model": "m"})
    S.append_event(f, {"type": "msg", "msg": {"role": "user", "content": user_text}})
    S.append_event(f, {"type": "msg", "msg": {"role": "assistant", "content": assistant_reply}})
    return f


def test_switch_returns_history(tmp_path, monkeypatch):
    """切换会话返回该会话的累计可见历史（而不是空面板）。"""
    monkeypatch.chdir(tmp_path)
    import app as A
    api = A.Api()
    api.workdir = tmp_path
    k1 = api.create_session("agent", "ask")
    ap = AgentProcess("agent", tmp_path)
    ap.lines.append("任务> ")
    ap.lines.append("[agent] 第一轮回答")
    api.sessions[k1] = ap
    api.switch_session(k1)
    k2 = api.create_session("agent", "ask")          # 切到新会话
    assert api.active == k2
    r = api.switch_session(k1)                        # 切回
    assert r["ok"] and any("第一轮回答" in l for l in r["lines"])
    assert ap.cursor == ap.total   # 渲染后游标同步（游标按累计行数计，环形覆盖后仍正确）


def test_load_session_housekeeping_hidden(tmp_path):
    """载入/恢复会话的引擎家务行（fork 提示、会话路径、启动横幅）不进 GUI 聊天流；
    会话路径仍要被 _note_line 捕获（重启自动续跑依赖它）。"""
    from types import SimpleNamespace
    ap = AgentProcess("agent", tmp_path)
    ap.proc = SimpleNamespace(stdout=iter([
        "已恢复会话（fork 自 X），继续对话。",
        "本会话记录: sessions/session-a.jsonl",
        "编程智能体已启动（模型: m），输入任务开始，exit 退出。",
        "",
        "[助手] 你好",
    ]))
    ap._pump()
    assert ap.session_file == "sessions/session-a.jsonl"
    assert list(ap.lines) == ["[助手] 你好", "(引擎已退出)"]


def test_busy_driven_by_status_events(tmp_path):
    """发送/停止按钮的数据源：thinking→忙（停止），idle→空闲（进程存活也能直接发）。
    修复前按钮只看进程是否存活——引擎跑完一轮回到交互循环等输入时，
    用户只能"点停止再发送"。"""
    from types import SimpleNamespace
    ap = AgentProcess("agent", tmp_path)
    seen = {}

    def gen():
        import config as _config
        yield _config.STATUS_SENTINEL + '{"state": "thinking"}'
        seen["during"] = ap.busy
        yield _config.STATUS_SENTINEL + '{"state": "idle"}'
        seen["after"] = ap.busy
        yield "[助手] 完成"

    ap.proc = SimpleNamespace(stdout=gen())
    ap._pump()
    assert seen["during"] is True                 # thinking → 忙（按钮变停止）
    assert seen["after"] is False                 # idle → 不忙（可直接发下一条）
    assert ap.busy is False
    assert "完成" in "\n".join(ap.lines)          # 非 STATUS 行照常进聊天流


def test_poll_includes_busy(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    import app as A
    api = A.Api()
    api.workdir = tmp_path
    k = api.create_session("agent", "ask")
    api.sessions[k] = AgentProcess("agent", tmp_path)
    r = api.poll()
    assert r["busy"] is False and r["running"] is False
    # JS 侧接线：按钮/状态用 busy 驱动
    assert "engineBusy = !!r.busy" in A.HTML
    assert "const stop = awaiting || busy" in A.HTML


def test_load_session_transcript_full(tmp_path, monkeypatch):
    """转写包含助手全文与工具结果（修复前只有碎片，看不到回复内容）。"""
    monkeypatch.chdir(tmp_path)
    import app as A
    api = A.Api()
    api.workdir = tmp_path
    f = tmp_path / "sessions" / "full.jsonl"
    f.parent.mkdir(parents=True, exist_ok=True)
    S.append_event(f, {"v": 1, "type": "meta", "name": "m", "model": "x"})
    S.append_event(f, {"type": "msg", "msg": {"role": "user", "content": "修复登录页"}})
    S.append_event(f, {"type": "msg", "msg": {"role": "assistant", "content":
                   "我先看项目结构。"}})
    S.append_event(f, {"type": "msg", "msg": {"role": "assistant", "content": "",
                   "tool_calls": [{"id": "t1", "type": "function",
                                   "function": {"name": "run_command",
                                                "arguments": json.dumps({"cmd": "dir"})}}]}})
    S.append_event(f, {"type": "msg", "msg": {"role": "tool", "tool_call_id": "t1",
                   "content": "exit_code=0\nREADME.md"}})
    S.append_event(f, {"type": "msg", "msg": {"role": "assistant", "content":
                   "## 完成情况\n登录页已修复，测试全部通过。"}})
    r = api.load_session(str(f))
    lines = r["lines"]
    assert any("[用户] 修复登录页" in l for l in lines)
    assert any("[助手] 我先看项目结构" in l for l in lines)
    assert any("[调用] run_command" in l for l in lines)
    assert any("└ [run_command]" in l for l in lines)              # 工具结果（修复前缺失）
    assert any("README.md" in l for l in lines)
    assert any("登录页已修复，测试全部通过" in l for l in lines)  # 最终回答全文（修复前缺失）


def test_transcript_multimodal_placeholder(tmp_path):
    from app import Api
    f = tmp_path / "sessions" / "mm.jsonl"
    f.parent.mkdir(parents=True)
    S.append_event(f, {"v": 1, "type": "meta", "name": "m", "model": "x"})
    S.append_event(f, {"type": "msg", "msg": {"role": "user", "content": [
        {"type": "text", "text": "看这张图"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,xxx"}}]}})
    lines = Api._transcript_from_file(f)
    assert any("[图片×1]" in l for l in lines)          # 图片占位而非 base64
    assert any("看这张图" in l for l in lines)
