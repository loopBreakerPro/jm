"""脱敏与扫描规则。"""
from redact import redact, scan_secrets


def test_key_patterns():
    assert redact("sk-abc123def456ghi789xyz") == "sk-***"
    assert redact("api_key=8f3a9b2c7d1e") == "api_key=***"
    assert "hunter2secret" not in redact("password: hunter2secret")
    assert redact("Authorization: Bearer abcdef1234567890") == "Authorization: Bearer ***"
    assert "AKIAIOSFODNN7EXAMPLE" not in redact("AKIAIOSFODNN7EXAMPLE deploy")


def test_pii_patterns():
    assert "zhangsan@example.com" not in redact("contact zhangsan@example.com now")
    assert "***@***" in redact("contact zhangsan@example.com now")
    assert "p4ss" not in redact("postgres://admin:p4ss@db.host:5432/x")
    assert redact("deadbeef" * 8) == "<hex32+>"


def test_scan_secrets_labels():
    hits = scan_secrets("see 192.168.1.10 and sk-abc12345678 password=x")
    assert "api_key" in hits and "内网地址" in hits and "凭据" in hits
