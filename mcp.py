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
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

import config
from tools import _child_env

REQUEST_TIMEOUT = 30.0        # 每个 JSON-RPC 请求的超时（秒），防服务器 hang 死引擎


class McpClient:
    def __init__(self, name, argv, timeout=REQUEST_TIMEOUT):
        self.name = name
        self.timeout = timeout
        # 与 run_command 同规则：净化环境（密钥类变量默认不透传，ENV_ALLOW 豁免）；
        # 并强制 UTF-8——服务器子进程在 cp1252 等 locale 下 print 中文会炸
        kwargs = {"stdin": subprocess.PIPE, "stdout": subprocess.PIPE,
                  "stderr": subprocess.PIPE, "text": True, "encoding": "utf-8",
                  "errors": "replace",
                  "env": {**_child_env(), "PYTHONUTF8": "1",
                          "PYTHONIOENCODING": "utf-8"}}
        if sys.platform == "win32":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        self.proc = subprocess.Popen(argv, **kwargs)
        self._ids = itertools.count(1)
        self._msgs = queue.Queue()
        self._tools = None
        # stdout 读取线程：_request 从队列取消息并带超时——readline 本身无法设超时，
        # 没有 reader 线程时服务器 hang 死会让整个引擎无限期阻塞
        self._reader = threading.Thread(target=self._pump_stdout, daemon=True)
        # stderr 必须持续排空：写满管道缓冲（约 64KB）会反过来阻塞服务器进程，
        # 服务器停摆后 _read 也就永远等不到响应
        self._drainer = threading.Thread(target=self._drain_stderr, daemon=True)
        self._reader.start()
        self._drainer.start()
        try:
            self._request("initialize", {
                "protocolVersion": "2024-11-05", "capabilities": {},
                "clientInfo": {"name": "jm", "version": "1.0"}})
            self._notify("notifications/initialized", {})
        except Exception:
            self.close()                  # 握手失败也要回收已启动的子进程
            raise

    # ---------- 后台泵 ----------

    def _pump_stdout(self):
        try:
            for line in self.proc.stdout:
                try:
                    self._msgs.put(json.loads(line))
                except ValueError:
                    continue              # banner/日志等非 JSON 行：跳过
        except Exception:
            pass
        finally:
            self._msgs.put(None)          # EOF 哨兵：唤醒仍在等待的请求

    def _drain_stderr(self):
        try:
            for _ in self.proc.stderr:
                pass
        except Exception:
            pass

    # ---------- JSON-RPC 2.0 基础 ----------

    def _send(self, obj):
        # 服务器在握手后崩溃、stdin 已关闭时 write 会抛 BrokenPipeError/ValueError，
        # 统一转成 ConnectionError，让 _request/_notify 的调用方（load_servers、
        # 工具执行层）按「连接已断」处理，而不是让裸异常冒泡。
        try:
            self.proc.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n")
            self.proc.stdin.flush()
        except (BrokenPipeError, ValueError, OSError) as e:
            raise ConnectionError(
                f"MCP 服务器 {self.name} 连接已断开（进程可能已退出）") from e

    def _read(self, deadline):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"MCP 服务器 {self.name} 响应超时（{self.timeout:g}s）")
        try:
            msg = self._msgs.get(timeout=remaining)
        except queue.Empty:
            raise TimeoutError(f"MCP 服务器 {self.name} 响应超时（{self.timeout:g}s）")
        if msg is None:
            raise ConnectionError(f"MCP 服务器 {self.name} 无响应（进程可能已退出）")
        return msg

    def _request(self, method, params):
        rid = next(self._ids)
        self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        deadline = time.monotonic() + self.timeout
        while True:
            msg = self._read(deadline)
            if msg.get("id") == rid:
                if "error" in msg:
                    raise RuntimeError(f"MCP 错误（{self.name}.{method}）: {msg['error']}")
                return msg.get("result", {})
            # 服务器主动发的通知/请求在此版本中忽略

    def _notify(self, method, params):
        self._send({"jsonrpc": "2.0", "method": method, "params": params})

    # ---------- MCP 方法 ----------

    def list_tools(self):
        # 缓存首次结果：load_servers 打印与注册共用一次调用（list_tools 原本被调两次）
        if self._tools is None:
            self._tools = self._request("tools/list", {}).get("tools", [])
        return self._tools

    def call(self, name, arguments):
        result = self._request("tools/call", {"name": name, "arguments": arguments or {}})
        texts = [c.get("text", "") for c in (result.get("content") or [])
                 if c.get("type") == "text"]
        joined = "\n".join(t for t in texts if t)
        if result.get("isError"):
            # 带失败标记返回，模型不会把失败调用当成功
            return "（工具报错）" + (": " + joined if joined else "")
        return joined or "（工具未返回文本）"

    def close(self):
        try:                              # 先关 stdin，给服务器优雅退出的机会
            if self.proc.stdin and not self.proc.stdin.closed:
                self.proc.stdin.close()
        except Exception:
            pass
        try:
            self.proc.terminate()
            self.proc.wait(timeout=3)
        except Exception:
            try:
                self.proc.kill()
            except Exception:
                pass
        try:
            self.proc.wait(timeout=2)
        except Exception:
            pass


def load_servers():
    """从 config.MCP_CONFIG 读取并连接全部服务器；单个失败不影响其余。"""
    p = Path(config.MCP_CONFIG)
    if not p.exists():
        return []
    try:
        servers = (json.loads(p.read_text(encoding="utf-8")).get("servers") or {})
    except (OSError, ValueError) as e:
        # 配置损坏不能让引擎起不来（与"单个服务器失败不影响其余"同一原则）
        print(f"  [mcp] 配置 {config.MCP_CONFIG} 解析失败，已忽略: {e}")
        return []
    if not isinstance(servers, dict):
        return []
    clients = []
    for name, sc in servers.items():
        client = None
        try:
            client = McpClient(name, sc["command"])
            n = len(client.list_tools())
            clients.append(client)          # 完全初始化成功才入列
            print(f"  [mcp] 已连接 {name}（{n} 个工具）")
        except Exception as e:
            # list_tools 失败时 client 已创建（子进程已启动）却未入列：必须回收，
            # 否则半初始化客户端留在列表里 + 进程泄漏（旧实现 append 在前，失败后
            # 既没移除也没 close）
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass
            print(f"  [mcp] 服务器 {name} 连接失败，已跳过: {e}")
    return clients
