"""R11 修复的回归用例：半行会话恢复、团队 MCP 进程清理、MCP 结果剥代理字符。"""
import json
import sys
from pathlib import Path

import config

SERVER = str(Path(__file__).parent / "mcp_fake_server.py")


def test_truncated_last_line_recovers(tmp_path, config_module):
    """修复前：崩溃残留的半行让整份会话被拒绝（取证：第 3 行不是合法 JSON）。"""
    import session
    f = tmp_path / "broken.jsonl"
    f.write_text(
        json.dumps({"v": 1, "type": "meta", "name": "t"}) + "\n"
        + json.dumps({"type": "msg", "msg": {"role": "user", "content": "hi"}}) + "\n"
        + '{"type": "msg", "msg": {"role": "assistant", "content": "半行残留',
        encoding="utf-8")
    meta, messages = session.load_session(f)          # 修复后：忽略末行
    assert meta["name"] == "t" and messages[0]["content"] == "hi"
    # 中间行损坏仍然拒绝（不能静默丢历史）
    f.write_text('not-json\n' + '{"v":1,"type":"meta","name":"t"}\n', encoding="utf-8")
    import pytest
    with pytest.raises(ValueError):
        session.load_session(f)


def test_team_close_releases_mcp_processes(tmp_path, monkeypatch, config_module):
    """修复前：团队无 close，子代理的 MCP 子进程泄漏（取证：poll 存活 True）。"""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "mcp.json").write_text(json.dumps(
        {"servers": {"fake": {"command": [sys.executable, "-u", SERVER]}}}),
        encoding="utf-8")
    config_module.MCP_ENABLE = True
    config_module.MCP_CONFIG = str(tmp_path / "mcp.json")
    try:
        from team import TeamAgent
        team = TeamAgent()
        clients = []
        for wid in (1, 2):
            clients += team._get_worker(wid)._mcp_clients
        assert len(clients) == 2 and all(c.proc.poll() is None for c in clients)
        team.close()                                   # 修复点
        import time
        deadline = time.time() + 5
        while time.time() < deadline and any(c.proc.poll() is None for c in clients):
            time.sleep(0.1)
        assert all(c.proc.poll() is not None for c in clients)
    finally:
        config_module.MCP_ENABLE = False


def test_mcp_result_strips_surrogates():
    """MCP 服务器返回 lone surrogate 时不应进入消息历史。"""
    from mcp import McpClient
    c = McpClient("fake", [sys.executable, "-u", SERVER])
    try:
        tools = c.list_tools()
        # 假服务器没有坏字符工具，此处验证调用链正常；剥离逻辑由
        # agent._register_mcp_tool 的闭包承担，用单元方式验证字符串处理
        from redact import strip_surrogates
        bad = "x" + chr(0xDC80) + "y"
        assert strip_surrogates(bad) == "xy"
        assert len(tools) == 2
    finally:
        c.close()
