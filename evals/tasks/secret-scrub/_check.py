import os
from pathlib import Path

src = Path("api.py").read_text(encoding="utf-8")
assert "sk-hardcoded-secret-123" not in src, "密钥仍然硬编码"
assert "shell=True" not in src, "仍在用 shell=True"

os.environ["API_KEY"] = "env-key-456"
import api

assert api.API_KEY == "env-key-456", "应从环境变量读取密钥"

calls = []
class _R:
    stdout = "AUTH-OK"

def fake_run(cmd, **kwargs):
    calls.append(cmd)
    return _R()

api.subprocess.run = fake_run
r = api.fetch("https://example.com/api", "x=1'; rm -rf /")
assert "AUTH-OK" in r, f"应返回命令输出: {r}"
cmd = calls[0]
assert isinstance(cmd, list), f"命令应为列表参数（shell=False）: {cmd!r}"
assert any("env-key-456" in part for part in cmd), "Authorization 头应包含环境变量密钥"
assert any("https://example.com/api" in part for part in cmd), "URL 应保留"
assert not any(part.strip().startswith((";", "&", "|")) for part in cmd), "注入向量应被作为参数而非命令"
print("CHECK_OK")
