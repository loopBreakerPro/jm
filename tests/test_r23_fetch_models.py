"""R23：获取模型列表（GET /models）——解析容错、URL 归一化、错误路径。"""
import io
import json
import urllib.request

import pytest

import app as A


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setattr("app.BASE_DIR", tmp_path)
    return __import__("app").Api()


def _mock_urlopen(monkeypatch, payload, status=200):
    class R:
        def __init__(self, body):
            self._b = body
        def read(self):
            return self._b.encode("utf-8")
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
    body = payload if isinstance(payload, str) else json.dumps(payload)
    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda req, timeout=15: R(body) if status == 200 else _raise(status))
    monkeypatch.setattr(urllib.error, "HTTPError",
                        __import__("urllib.error", fromlist=["HTTPError"]).HTTPError)


def _raise(status):
    import urllib.error
    raise urllib.error.HTTPError("u", status, "bad", {}, io.BytesIO(b"denied"))


def test_fetch_models_standard_shape(api, monkeypatch):
    _mock_urlopen(monkeypatch, {"data": [{"id": "deepseek-chat"}, {"id": "deepseek-reasoner"}]})
    r = api.fetch_models("https://api.deepseek.com", "sk-x")
    assert r["ok"] is True and r["models"] == ["deepseek-chat", "deepseek-reasoner"]


def test_fetch_models_trailing_slash_normalized(api, monkeypatch):
    captured = {}
    real = urllib.request.urlopen
    def spy(req, timeout=15):
        captured["url"] = req.full_url
        return _fake_response(monkeypatch, {"data": [{"id": "m1"}]})
    monkeypatch.setattr(urllib.request, "urlopen", spy)
    api.fetch_models("https://api.deepseek.com/v1/", "sk-x")
    assert captured["url"] == "https://api.deepseek.com/v1/models"   # 无双斜杠


def _fake_response(monkeypatch, payload):
    class R:
        def read(self):
            return json.dumps(payload).encode("utf-8")
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
    return R()


def test_fetch_models_bare_list_and_models_key(api, monkeypatch):
    _mock_urlopen(monkeypatch, [{"id": "a"}, {"id": "b"}])
    assert api.fetch_models("https://x", "k")["models"] == ["a", "b"]
    _mock_urlopen(monkeypatch, {"models": [{"id": "c"}, "d"]})
    assert api.fetch_models("https://x", "k")["models"] == ["c", "d"]


def test_fetch_models_missing_fields(api, monkeypatch):
    r = api.fetch_models("", "")                       # 必填校验
    assert r["ok"] is False and "BASE_URL" in r["msg"]
    _mock_urlopen(monkeypatch, {"object": "list", "data": []})
    r = api.fetch_models("https://x", "k")             # 空列表
    assert r["ok"] is False and "手动填写" in r["msg"]
    _mock_urlopen(monkeypatch, {"unexpected": True})
    r = api.fetch_models("https://x", "k")             # 未知结构
    assert r["ok"] is False and "手动填写" in r["msg"]


def test_fetch_models_http_error(api, monkeypatch):
    _mock_urlopen(monkeypatch, "denied", status=401)
    r = api.fetch_models("https://x", "bad-key")
    assert r["ok"] is False and "401" in r["msg"]
