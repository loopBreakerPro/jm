"""R69：对话回退（rewind）——回退对话不删消息，旁支留 JSONL 可重放。

对齐 Claude Code 的 Restore conversation：只回对话、不动文件；被撤销的消息
在 append-only JSONL 里永久保留，resume 重放时通过 rewind 标记跳过旁支。
"""
from pathlib import Path

import config
import session
from agent import CodingAgent
from tools import Toolset


def _agent(tmp_path):
    config.CMD_MEM_LIMIT_MB = 0
    return CodingAgent(toolset=Toolset(tmp_path, "main", name="t"), name="t")


def test_session_rewind_replay_skips_branch(tmp_path):
    fp = tmp_path / "s.jsonl"
    session.write_meta(fp, "agent")
    for m in [{"role": "system", "content": "s"},
              {"role": "user", "content": "任务1"},
              {"role": "assistant", "content": "做任务1"},
              {"role": "user", "content": "任务2"},
              {"role": "assistant", "content": "做任务2（跑偏）"}]:
        session.append_event(fp, {"type": "msg", "msg": m})
    session.append_event(fp, {"type": "rewind", "drop_from": 3})
    session.append_event(fp, {"type": "msg", "msg": {"role": "user", "content": "任务2重试"}})
    session.append_event(fp, {"type": "msg", "msg": {"role": "assistant", "content": "做任务2正确"}})

    meta, msgs = session.load_session(fp)
    contents = [m.get("content") for m in msgs]
    assert "做任务2（跑偏）" not in contents       # 旁支被跳过
    assert "任务2重试" in contents and "做任务2正确" in contents
    assert contents[-1] == "做任务2正确"


def test_session_rewind_replay_multiple_rewinds(tmp_path):
    """连续两次回退，重放时索引仍自洽。"""
    fp = tmp_path / "s.jsonl"
    session.write_meta(fp, "agent")
    for m in [{"role": "system", "content": "s"},
              {"role": "user", "content": "任务1"},
              {"role": "assistant", "content": "做任务1"},
              {"role": "user", "content": "任务2"},
              {"role": "assistant", "content": "做任务2"}]:
        session.append_event(fp, {"type": "msg", "msg": m})
    session.append_event(fp, {"type": "rewind", "drop_from": 3})
    session.append_event(fp, {"type": "msg", "msg": {"role": "user", "content": "任务2' "}})
    session.append_event(fp, {"type": "rewind", "drop_from": 3})   # 又回退到任务2'
    session.append_event(fp, {"type": "msg", "msg": {"role": "user", "content": "任务2''"}})

    meta, msgs = session.load_session(fp)
    assert [m.get("content") for m in msgs] == ["s", "任务1", "做任务1", "任务2''"]


def test_agent_rewind_truncates(tmp_path):
    a = _agent(tmp_path)
    a.messages = [{"role": "system", "content": "s"},
                  {"role": "user", "content": "任务1"},
                  {"role": "assistant", "content": "做任务1"},
                  {"role": "user", "content": "任务2"},
                  {"role": "assistant", "content": "做任务2"}]
    out = a.rewind(1)
    assert "回退" in out
    assert len(a.messages) == 3
    assert a.messages[-1]["content"] == "做任务1"


def test_agent_rewind_skips_reminders(tmp_path):
    """系统提醒是 user 消息但不是任务，回退不应把它当任务点。"""
    a = _agent(tmp_path)
    a.messages = [{"role": "system", "content": "s"},
                  {"role": "user", "content": "任务1"},
                  {"role": "assistant", "content": "做任务1"},
                  {"role": "user", "content": "（系统提醒，非新的用户指令）请自查"},
                  {"role": "user", "content": "任务2"},
                  {"role": "assistant", "content": "做任务2"}]
    a.rewind(1)
    assert len(a.messages) == 4
    assert a.messages[-1]["content"].startswith("（系统提醒")


def test_agent_rewind_multiple(tmp_path):
    a = _agent(tmp_path)
    a.messages = [{"role": "system", "content": "s"},
                  {"role": "user", "content": "任务1"},
                  {"role": "assistant", "content": "做任务1"},
                  {"role": "user", "content": "任务2"},
                  {"role": "assistant", "content": "做任务2"}]
    a.rewind(2)
    assert len(a.messages) == 1


def test_agent_rewind_insufficient(tmp_path):
    a = _agent(tmp_path)
    a.messages = [{"role": "system", "content": "s"},
                  {"role": "user", "content": "任务1"}]
    out = a.rewind(3)
    assert "没有足够" in out
    assert len(a.messages) == 2


def test_session_rewind_missing_drop_from_is_ignored(tmp_path):
    """rewind 事件缺 drop_from（数据损坏/未来格式变化）不得清空整个对话。"""
    fp = tmp_path / "s.jsonl"
    session.write_meta(fp, "agent")
    for m in [{"role": "system", "content": "s"},
              {"role": "user", "content": "任务1"},
              {"role": "assistant", "content": "做任务1"}]:
        session.append_event(fp, {"type": "msg", "msg": m})
    session.append_event(fp, {"type": "rewind"})          # 缺 drop_from
    session.append_event(fp, {"type": "msg", "msg": {"role": "user", "content": "任务2"}})

    _, msgs = session.load_session(fp)
    assert len(msgs) == 4                                  # 全部保留，未误删


def test_session_rewind_invalid_drop_from_is_ignored(tmp_path):
    """rewind 事件 drop_from 越界/非 int 时不删消息（宁可不回退，不误删）。"""
    fp = tmp_path / "s.jsonl"
    session.write_meta(fp, "agent")
    for m in [{"role": "system", "content": "s"},
              {"role": "user", "content": "任务1"},
              {"role": "assistant", "content": "做任务1"}]:
        session.append_event(fp, {"type": "msg", "msg": m})
    session.append_event(fp, {"type": "rewind", "drop_from": 99})   # 越界
    session.append_event(fp, {"type": "rewind", "drop_from": "x"})  # 非 int

    _, msgs = session.load_session(fp)
    assert len(msgs) == 3                                  # 全部保留


def test_agent_rewind_skips_system_checks_and_guidance(tmp_path):
    """「（系统检查）」和「追加指令」是 user 消息但不是任务，回退不应把它们当
    任务点（否则回退点错位、回退得比预期少）。"""
    a = _agent(tmp_path)
    a.messages = [{"role": "system", "content": "s"},
                  {"role": "user", "content": "任务1"},
                  {"role": "assistant", "content": "做任务1"},
                  {"role": "user", "content": "（系统检查）当前有 1 次文件改动尚未验证"},
                  {"role": "user", "content": "（用户在执行过程中的追加指令，针对当前任务：请调整）"},
                  {"role": "user", "content": "任务2"},
                  {"role": "assistant", "content": "做任务2"}]
    a._task_text = "任务2的原文"
    out = a.rewind(1)
    assert "回退" in out
    # 回退 1 个任务（任务2）：系统检查 + 追加指令不算任务点，共剩 5 条
    assert len(a.messages) == 5
    assert a.messages[-1]["content"].startswith("（用户在执行过程中的追加指令")
    # 回退后「当前任务目标」刷新为回退后的最后一条真正任务（任务1），而非旧任务2
    assert a._task_text == "任务1"


def test_agent_rewind_skips_plan_status(tmp_path):
    """「（计划状态）」是计划模式每轮顶部注入的 user 消息，不是任务，
    回退不应把它当任务点（回归：此前 _SYS_MSG_PREFIXES 漏了该前缀）。"""
    a = _agent(tmp_path)
    a.messages = [{"role": "system", "content": "s"},
                  {"role": "user", "content": "任务1"},
                  {"role": "assistant", "content": "做任务1"},
                  {"role": "user", "content": "（计划状态）进度 1/3，当前步骤: 实现"},
                  {"role": "user", "content": "任务2"},
                  {"role": "assistant", "content": "做任务2"}]
    a.rewind(1)
    assert len(a.messages) == 4
    assert a.messages[-1]["content"].startswith("（计划状态")
