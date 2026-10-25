"""MCP 客户端与智能体集成（用本地假服务器，无网络）。"""
import json
import sys
from pathlib import Path

import mcp
from mcp import McpClient

SERVER = str(Path(__file__).parent / "mcp_fake_server.py")


def test_mcp_client_roundtrip():
    c = McpClient("fake", [sys.executable, "-u", SERVER])
    try:
        tools = c.list_tools()
        assert {t["name"] for t in tools} == {"echo", "add"}
        assert c.call("echo", {"text": "你好"}) == "你好"
        assert c.call("add", {"a": 2, "b": 3}) == "5"
    finally:
        c.close()


def test_agent_registers_mcp_tools(config_module, tmp_path, monkeypatch):
    (tmp_path / "mcp.json").write_text(json.dumps(
        {"servers": {"fake": {"command": [sys.executable, "-u", SERVER]}}}),
        encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    config_module.MCP_ENABLE = True
    config_module.MCP_CONFIG = str(tmp_path / "mcp.json")
    from agent import CodingAgent
    a = CodingAgent(name="mcp-test")
    try:
        assert "mcp__fake__echo" in a.registry and "mcp__fake__add" in a.registry
        _, _, fn = a.registry["mcp__fake__add"]
        assert fn(a=10, b=32) == "42"                     # 走注册的闭包调用
    finally:
        a.close()
        config_module.MCP_ENABLE = False


def test_mcp_child_env_sanitized():
    """修复前：MCP 服务器子进程能取回 API_KEY（已取证 sk-MCP-LEAK-999）。"""
    import os
    os.environ["API_KEY"] = "sk-MCP-LEAK-TEST"
    probe = str(Path(__file__).parent / "mcp_env_probe_server.py")
    c = McpClient("envprobe", [sys.executable, "-u", probe])
    try:
        assert c.call("probe", {}) == "None"              # 子进程里变量已不存在
    finally:
        c.close()
