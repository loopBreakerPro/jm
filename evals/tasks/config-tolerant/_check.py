from settings import Config

c = Config({"host": "localhost", "port": 8000})
assert c.get("host") == "localhost"
assert c.get("missing", "fallback") == "fallback"
assert c.get("missing") is None
assert c.require("host") == "localhost"
try:
    c.require("nope")
    raise SystemExit("require 应该抛 ValueError")
except ValueError as e:
    assert "nope" in str(e), f"错误消息应包含键名: {e}"
c.load({"debug": True})
assert c.get("debug") is True
print("CHECK_OK")
