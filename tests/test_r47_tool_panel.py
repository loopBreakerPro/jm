"""R47：工具调用长参数的可折叠展示（不再硬截断丢失内容）。"""
import json

import config
from agent import CodingAgent
from tools import Toolset


def test_tool_call_event_contains_full_args(tmp_path):
    """管道模式（GUI）：工具调用以结构化事件行输出，含完整参数与字符数。"""
    a = CodingAgent(system_prompt="t", toolset=Toolset(tmp_path, "readonly", name="m"))
    a.close()
    a._stdout_is_tty = lambda: False
    long_content = "x" * 900
    captured = []

    def fake_print(s="", end="\n", flush=False):
        captured.append(s)

    import builtins
    orig = builtins.print
    builtins.print = fake_print
    try:
        a._print_tool_call("write_file", {"path": "a.py", "content": long_content})
    finally:
        builtins.print = orig
    line = captured[0]
    assert line.startswith(config.TOOL_SENTINEL)
    ev = json.loads(line[len(config.TOOL_SENTINEL):])
    assert ev["tool"] == "write_file"
    assert len(ev["full"]) > 500              # 完整内容（此前硬截断到 120）
    assert ev["chars"] > 500
    assert ev["preview"].endswith("...")      # 摘要仍是一行
    assert len(ev["preview"]) <= 120


def test_tool_call_tty_stays_compact(tmp_path):
    """终端模式：仍是紧凑单行（不打协议行、不刷屏）。"""
    a = CodingAgent(system_prompt="t", toolset=Toolset(tmp_path, "readonly", name="m"))
    a.close()
    a._stdout_is_tty = lambda: True
    captured = []
    import builtins
    orig = builtins.print
    builtins.print = lambda s="", **k: captured.append(s)
    try:
        a._print_tool_call("edit_file", {"path": "a.py", "old_string": "y" * 500})
    finally:
        builtins.print = orig
    assert config.TOOL_SENTINEL not in captured[0]
    assert len(captured[0]) < 200


def test_tool_call_args_are_redacted(tmp_path):
    """折叠面板展示的完整参数同样经脱敏（密钥不进界面）。"""
    a = CodingAgent(system_prompt="t", toolset=Toolset(tmp_path, "readonly", name="m"))
    a.close()
    a._stdout_is_tty = lambda: False
    captured = []
    import builtins
    orig = builtins.print
    builtins.print = lambda s="", **k: captured.append(s)
    try:
        a._print_tool_call("run_command", {"cmd": "echo sk-abcdef1234567890"})
    finally:
        builtins.print = orig
    ev = json.loads(captured[0][len(config.TOOL_SENTINEL):])
    assert "sk-abcdef1234567890" not in ev["full"]
    assert "sk-***" in ev["full"]


def test_ui_renders_tool_events_as_details():
    """界面用 <details> 折叠渲染工具事件（而非直接打文本）。"""
    import app as A
    assert "@@PI-TOOL@@" in A.HTML
    assert "createElement('details')" in A.HTML
    assert ".toolcall[open] summary::before" in A.HTML
