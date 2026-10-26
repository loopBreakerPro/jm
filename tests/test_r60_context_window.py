"""R60：压缩水位修复。

事故：每次新任务都把实测 prompt_tokens 清零，首轮退回固定 24k 字符水位；
在 128k token 窗口下，4.3 万字符的正常历史（约 2 万 token）被提前压缩。
修复：实测值跨任务保留（+ 其后新增消息估算）；无实测时用 token 估算对窗口。
"""
import os
from types import SimpleNamespace

import config
import trust
from agent import CodingAgent
from compact import estimate_tokens
from tools import Toolset


def _agent(tmp_path, monkeypatch, config_module):
    monkeypatch.chdir(tmp_path)
    config_module.SESSION_AUTOSAVE = False
    trust.set_trust(tmp_path, True)
    a = CodingAgent(toolset=Toolset(tmp_path, "main", name="m"))
    a.close()
    return a


def test_context_tokens_combines_measurement_and_tail():
    a = CodingAgent.__new__(CodingAgent)
    a.messages = [{"role": "user", "content": "x"}]
    a._last_prompt_at = 0
    assert a._context_tokens(None) is None
    assert a._context_tokens(50000) >= 50000
    a._last_prompt_at = 1
    a.messages.append({"role": "user", "content": "中文说明" * 500})
    now = a._context_tokens(50000)
    assert now >= 50000 + estimate_tokens(a.messages[1:])


def test_measured_tokens_survive_between_tasks(tmp_path, monkeypatch, config_module):
    """第二个任务首轮必须带上上一个任务的实测值，而不是 None。"""
    import agent as A
    seen = []

    def fake_compact(messages, name="agent", measured_tokens=None,
                     growth=None, force=False):
        seen.append(measured_tokens)
        return messages, None

    monkeypatch.setattr(A, "maybe_compact", fake_compact)
    a = _agent(tmp_path, monkeypatch, config_module)

    def chat():
        return SimpleNamespace(
            pi_streamed=True,
            usage=SimpleNamespace(prompt_tokens=40000, completion_tokens=10),
            choices=[SimpleNamespace(
                message=SimpleNamespace(content="完成", tool_calls=None))])

    a._chat = chat
    assert a.run("第一个任务") == "完成"
    assert a._last_prompt_tokens == 40000
    assert a.run("第二个任务") == "完成"
    # seen[0] 是第一个任务首轮（无历史实测）；seen[1] 是第二个任务首轮
    assert seen[0] is None
    assert seen[1] is not None and seen[1] >= 40000
