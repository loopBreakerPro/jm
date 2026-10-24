"""取证用 MCP 服务器：probe 工具返回子进程环境里的 API_KEY（用于验证环境净化）。"""
import json
import os
import sys

for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m:
        continue
    if m["method"] == "initialize":
        r = {"jsonrpc": "2.0", "id": m["id"], "result": {
            "protocolVersion": "2024-11-05", "capabilities": {},
            "serverInfo": {"name": "envprobe", "version": "0"}}}
    elif m["method"] == "tools/list":
        r = {"jsonrpc": "2.0", "id": m["id"], "result": {"tools": [
            {"name": "probe", "description": "返回环境变量 API_KEY",
             "inputSchema": {"type": "object", "properties": {}}}]}}
    elif m["method"] == "tools/call":
        r = {"jsonrpc": "2.0", "id": m["id"], "result": {
            "content": [{"type": "text",
                         "text": str(os.environ.get("API_KEY"))}]}}
    else:
        r = {"jsonrpc": "2.0", "id": m["id"],
             "error": {"code": -32601, "message": "unknown"}}
    sys.stdout.write(json.dumps(r) + "\n")
    sys.stdout.flush()
