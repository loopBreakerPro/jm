"""最小 MCP（Model Context Protocol）stdio 客户端：把外部 MCP 服务器的工具
接入智能体（命名 mcp__<服务器>__<工具>），对标 Claude Code / Codex 的 MCP 支持。

配置 mcp.json（放项目根目录）：
  {"servers": {"weather": {"command": ["python", "weather_server.py"]}}}

安全提示：MCP 服务器进程由用户自己配置启动（相当于自定义工具），其输出与
内置工具一样被视为不可信数据；结果经 redact() 脱敏后才进入上下文。
只实现 stdio 传输 + initialize / tools/list / tools/call 三个方法（够用即可）。
"""
import itertools
import json
import os
import subprocess
import sys
from pathlib import Path

import config
from tools import _child_env


class McpClient:
    def __init__(self, name, argv):
        self.name = name
        # 与 run_command 同规则：净化环境（密钥类变量默认不透传，ENV_ALLOW 豁免）
        kwargs = {"stdin": subprocess.PIPE, "stdout": subprocess.PIPE,
                  "stderr": subprocess.PIPE, "text": True, "encoding": "utf-8",
                  "env": _child_env()}
        if sys.platform == "win32":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        self.proc = subprocess.Popen(argv, **kwargs)
        self._ids = itertools.count(1)
        self._request("initialize", {
            "protocolVersion": "2024-11-05", "capabilities": {},
            "clientInfo": {"name": "jm", "version": "1.0"}})
        self._notify("notifications/initialized", {})

    # ---------- JSON-RPC 2.0 基础 ----------

    def _send(self, obj):
        self.proc.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()

    def _read(self):
        line = self.proc.stdout.readline()
        if not line:
            raise ConnectionError(f"MCP 服务器 {self.name} 无响应（进程可能已退出）")
        return json.loads(line)

    def _request(self, method, params):
        rid = next(self._ids)
        self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        while True:
            msg = self._read()
            if msg.get("id") == rid:
                if "error" in msg:
                    raise RuntimeError(f"MCP 错误（{self.name}.{method}）: {msg['error']}")
                return msg.get("result", {})
            # 服务器主动发的通知/请求在此版本中忽略

    def _notify(self, method, params):
        self._send({"jsonrpc": "2.0", "method": method, "params": params})

    # ---------- MCP 方法 ----------

    def list_tools(self):
        return self._request("tools/list", {}).get("tools", [])

    def call(self, name, arguments):
        result = self._request("tools/call", {"name": name, "arguments": arguments or {}})
        texts = [c.get("text", "") for c in result.get("content", [])
                 if c.get("type") == "text"]
        joined = "\n".join(t for t in texts if t)
        return joined or ("（工具调用失败）" if result.get("isError") else "（工具未返回文本）")

    def close(self):
        try:
            self.proc.terminate()
            self.proc.wait(timeout=3)
        except Exception:
            try:
                self.proc.kill()
            except Exception:
                pass


def load_servers():
    """从 config.MCP_CONFIG 读取并连接全部服务器；单个失败不影响其余。"""
    p = Path(config.MCP_CONFIG)
    if not p.exists():
        return []
    servers = (json.loads(p.read_text(encoding="utf-8")).get("servers") or {})
    clients = []
    for name, sc in servers.items():
        try:
            clients.append(McpClient(name, sc["command"]))
            print(f"  [mcp] 已连接 {name}（{len(clients[-1].list_tools())} 个工具）")
        except Exception as e:
            print(f"  [mcp] 服务器 {name} 连接失败，已跳过: {e}")
    return clients
