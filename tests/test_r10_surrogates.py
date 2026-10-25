"""R10：未配对代理字符（lone surrogate，码位 0xDC80/0xDC81）导致持久化崩溃的根治。
修复前证据：UnicodeEncodeError: surrogates not allowed，线上两次触发。
注意：坏字符必须用 chr() 构造——源码里写反斜杠u转义会在传输层被展开成真字符。"""
import json
from pathlib import Path

import journal
import session
from redact import strip_surrogates

BAD = "回答" + chr(0xDC80) + "内容" + chr(0xDC81) + "结尾"   # 模拟模型输出的 lone surrogate


def test_strip_surrogates_recursive():
    assert strip_surrogates(BAD) == "回答内容结尾"
    assert strip_surrogates({"a": [BAD, 1], "b": {"c": BAD}}) == \
           {"a": ["回答内容结尾", 1], "b": {"c": "回答内容结尾"}}
    assert strip_surrogates(123) == 123 and strip_surrogates(None) is None


def test_session_append_survives_surrogates(tmp_path, config_module):
    """修复前：append_event 写入含 lone surrogate 的消息抛 UnicodeEncodeError。"""
    config_module.SESSION_DIR = str(tmp_path)
    fp = tmp_path / "s.jsonl"
    session.append_event(fp, {"type": "msg",
                              "msg": {"role": "assistant", "content": BAD}})
    line = fp.read_text(encoding="utf-8")            # 读取不再崩
    assert "回答内容结尾" in json.loads(line)["msg"]["content"]


def test_journal_survives_surrogates(tmp_path, config_module):
    config_module.STEP_LOG = True
    config_module.LOG_DIR = str(tmp_path)
    journal.log_event("t", "tool", args=BAD, n=1)
    rec = json.loads((tmp_path / "steps.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert rec["args"] == "回答内容结尾"


def test_assistant_dict_sanitizes_at_source():
    from types import SimpleNamespace
    from agent import CodingAgent
    msg = SimpleNamespace(content=BAD, tool_calls=None)
    d = CodingAgent._assistant_to_dict(msg)
    assert d["content"] == "回答内容结尾"


def test_team_state_survives_surrogates(tmp_path, monkeypatch, config_module):
    monkeypatch.chdir(tmp_path)
    config_module.SESSION_AUTOSAVE = True
    config_module.SESSION_DIR = str(tmp_path / "sessions")
    from team import TeamAgent
    team = TeamAgent()
    team._get_coordinator().messages.append({"role": "assistant", "content": BAD})
    team._save_state()                                 # 修复前此处崩溃
    raw = (tmp_path / "sessions" / "team-state.json").read_text(encoding="utf-8")
    assert "回答内容结尾" in json.loads(raw)["coordinator"][-1]["content"]
    config_module.SESSION_AUTOSAVE = False
