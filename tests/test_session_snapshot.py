"""会话持久化与编辑快照。"""
import json

import pytest

import session
import snapshot
from agent import CodingAgent
from compact import validate_structure


def test_session_roundtrip_and_fork(config_module, tmp_path):
    config_module.SESSION_AUTOSAVE = True
    config_module.SESSION_DIR = str(tmp_path)
    a = CodingAgent(name="t1")
    a.messages.append({"role": "user", "content": "hi"})
    a._persist(a.messages[-1])
    b = CodingAgent.resume(a.session_file)
    assert b.messages == a.messages
    assert b.session_file != a.session_file            # 分叉，原文件不可变
    first = json.loads(b.session_file.read_text(encoding="utf-8").splitlines()[0])
    assert first["forked_from"] == str(a.session_file)
    config_module.SESSION_AUTOSAVE = False


def test_session_version_and_corrupt(config_module, tmp_path):
    config_module.SESSION_DIR = str(tmp_path)
    bad = tmp_path / "bad.jsonl"
    bad.write_text(json.dumps({"v": 99, "type": "meta", "name": "x"}) + "\n",
                   encoding="utf-8")
    with pytest.raises(ValueError, match="版本不兼容"):
        session.load_session(bad)
    bad.write_text('{"v": 1, "type": "meta", "name": "x"}\nnot-json\n'
                   '{"type": "msg", "msg": {"role": "user", "content": "hi"}}\n',
                   encoding="utf-8")
    with pytest.raises(ValueError, match="合法 JSON"):
        session.load_session(bad)


def test_snapshot_undo(tmp_path, monkeypatch, config_module):
    monkeypatch.setattr("tools._confirm", lambda prompt: True)   # main 角色 diff 确认
    from tools import Toolset
    ws = Toolset(tmp_path, "main", name="m")
    ws.write_file("a.txt", "v1\n")
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "v1\n"
    ws.read_file("a.txt")
    ws.edit_file("a.txt", "v1", "v2")
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "v2\n"
    lines = snapshot.restore(tmp_path, 1)              # 撤销那次 edit
    assert any("已还原" in l for l in lines)
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "v1\n"
    lines = snapshot.restore(tmp_path, 1)              # 撤销新建
    assert any("已删除" in l for l in lines)
    assert not (tmp_path / "a.txt").exists()
    assert snapshot.restore(tmp_path, 1) == ["没有可撤销的快照"]


def test_snapshot_preserves_bytes(tmp_path, monkeypatch):
    """快照保存原始字节：CRLF/BOM 的文件撤销后原样恢复。"""
    monkeypatch.setattr("tools._confirm", lambda prompt: True)   # main 角色 diff 确认
    raw = b"\xef\xbb\xbf" + "x=1\r\n".encode()
    (tmp_path / "s.txt").write_bytes(raw)
    from tools import Toolset
    ws = Toolset(tmp_path, "main", name="m")
    ws.read_file("s.txt")
    ws.edit_file("s.txt", "x=1", "x=2")
    snapshot.restore(tmp_path, 1)
    assert (tmp_path / "s.txt").read_bytes() == raw
