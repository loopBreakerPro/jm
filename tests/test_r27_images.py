"""R27：图像输入——run() 多模态 content、图像消毒（格式/大小/数量上限）。
设计参照：OpenAI 兼容多模态消息（content 数组 + image_url），Codex 的附件-回合模式。"""
import json
from types import SimpleNamespace

import config
import pytest
from agent import CodingAgent
from tools import Toolset

GOOD = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUg=="


def _agent(tmp_path):
    a = CodingAgent(system_prompt="t", toolset=Toolset(tmp_path, "readonly", name="m"))
    a.close()
    return a


def test_run_no_images_keeps_string_content(tmp_path):
    a = _agent(tmp_path)
    captured = {}
    def fake_chat():
        captured["msg"] = [m for m in a.messages if m["role"] == "user"][-1]
        raise RuntimeError("stop")
    a._chat = fake_chat
    a.run("纯文本任务")
    assert captured["msg"]["content"] == "纯文本任务"      # 字符串形态（兼容）


def test_run_with_images_builds_multimodal_content(tmp_path):
    a = _agent(tmp_path)
    captured = {}
    def fake_chat():
        captured["msg"] = [m for m in a.messages if m["role"] == "user"][-1]
        raise RuntimeError("stop")
    a._chat = fake_chat
    a.run("看这张图", images=[GOOD])
    content = captured["msg"]["content"]
    assert isinstance(content, list) and len(content) == 2
    assert content[0] == {"type": "text", "text": "看这张图"}
    assert content[1]["type"] == "image_url"
    assert content[1]["image_url"]["url"] == GOOD


def test_oversize_image_dropped_with_note(tmp_path, config_module):
    config_module.MAX_IMAGE_MB = 0.0001                  # 阈值压到极小
    a = _agent(tmp_path)
    captured = {}
    def fake_chat():
        captured["msg"] = [m for m in a.messages if m["role"] == "user"][-1]
        raise RuntimeError("stop")
    a._chat = fake_chat
    big = "data:image/png;base64," + "A" * 500
    a.run("看图", images=[big])
    content = captured["msg"]["content"]
    assert isinstance(content, str)                      # 全部被丢 → 保持字符串形态
    assert content.startswith("看图") and "超过" in content and "已忽略" in content


def test_bad_format_and_count_limits(tmp_path, config_module):
    config_module.MAX_IMAGES = 2
    a = _agent(tmp_path)
    bad = "data:text/plain;base64,SGVsbG8="
    imgs = [bad, GOOD, GOOD, "data:image/jpeg;base64,QQ=="]   # 坏格式放首位
    kept, notes = a._sanitize_images(imgs)
    assert len(kept) == 2 and all(u == GOOD for u in kept)    # 上限 2 张
    assert any("格式不支持" in n for n in notes)               # 坏格式被点名
    assert any("最多" in n for n in notes)


def test_user_message_with_image_persists(tmp_path, monkeypatch, config_module):
    """含图消息完整落盘（会话文件可能较大，属预期）。"""
    config_module.SESSION_AUTOSAVE = True
    config_module.SESSION_DIR = str(tmp_path / "sessions")
    import session as S
    from agent import CodingAgent
    a = CodingAgent(system_prompt="t", toolset=Toolset(tmp_path, "readonly", name="m"))
    a.close()
    a.messages.append({"role": "user", "content": [
        {"type": "text", "text": "看图"}, {"type": "image_url", "image_url": {"url": GOOD}}]})
    a._persist(a.messages[-1])
    meta, msgs = S.load_session(a.session_file)
    assert msgs[-1]["content"][1]["image_url"]["url"] == GOOD
    config_module.SESSION_AUTOSAVE = False
