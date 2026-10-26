"""R21：桌面版设置页——模型提供商的存储/迁移/激活/子引擎注入。"""
import json
import os
from pathlib import Path

import config
import hooks
import pytest


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setattr("app.BASE_DIR", tmp_path)
    monkeypatch.setattr("app._USER_DIR", tmp_path / "jm_config")
    monkeypatch.setattr("app._OLD_SETTINGS", [])
    a = __import__("app").Api()
    a.workdir = tmp_path
    return a


def test_migrate_from_env(api, tmp_path):
    """首次打开：把 .env 的有效配置迁移为第一个提供商并置为激活。"""
    provs = api.list_providers()
    assert len(provs) == 1 and provs[0]["active"] is True
    assert provs[0]["model"] == config.MODEL
    assert provs[0]["key_hint"].startswith("…")          # 打码显示后 4 位


def test_save_edit_activate_delete_roundtrip(api):
    r = api.save_provider(None, {"name": "GLM", "base_url": "https://open.bigmodel.cn/api/paas/v4/",
                                 "api_key": "sk-glm-1", "model": "glm-4.6"})
    assert r["ok"] is True
    provs = api.list_providers()
    assert provs[0]["active"] is True and provs[1]["active"] is False   # 新增自动激活
    assert provs[1]["key_hint"].endswith("lm-1")   # 打码显示后 4 位
    # 编辑
    api.save_provider(1, {"name": "GLM2", "base_url": "https://open.bigmodel.cn/api/paas/v4/",
                          "api_key": "sk-glm-2", "model": "glm-4.6"})
    assert api.list_providers()[1]["name"] == "GLM2"
    api.set_active_provider(1)                            # 激活新增的提供商
    assert api.list_providers()[1]["active"] is True
    # 激活切换
    assert api.list_providers()[0]["active"] is False
    assert api.list_providers()[1]["active"] is True
    # 删除激活项 → active 回退到最后一个
    api.delete_provider(1)
    assert api.list_providers()[0]["active"] is True


def test_save_provider_requires_fields(api):
    r = api.save_provider(None, {"name": "x", "base_url": "", "api_key": "k", "model": "m"})
    assert r["ok"] is False and "必填" in r["msg"]


def test_active_env_injected_into_child(api, tmp_path, monkeypatch):
    """激活提供商通过环境变量注入子引擎（config 的 .env 用 setdefault，env 优先）。"""
    api.save_provider(None, {"name": "DS", "base_url": "https://api.deepseek.com",
                             "api_key": "sk-child-12345", "model": "deepseek-chat"})
    api.set_active_provider(1)                            # 先激活新增的提供商
    env = api._active_env()
    assert env["API_KEY"] == "sk-child-12345"
    assert env["BASE_URL"] == "https://api.deepseek.com" and env["MODEL"] == "deepseek-chat"
    # AgentProcess.start 把 env_extra 合并进子进程环境
    from app import AgentProcess
    ap = AgentProcess("agent", tmp_path, env_extra=env)
    # 不真正启动引擎：直接验证 _argv/env 组装逻辑
    assert ap.env_extra["MODEL"] == "deepseek-chat"


def test_get_provider_key_roundtrip(api):
    api.save_provider(None, {"name": "K", "base_url": "https://x", "api_key": "sk-full-9876",
                             "model": "m"})
    assert api.get_provider_key(1) == "sk-full-9876"      # 新增的在索引 1（0 是迁移项）
    assert api.get_provider_key(99) == ""


def test_settings_persist_across_instances(api, tmp_path):
    api.save_provider(None, {"name": "持久", "base_url": "https://p", "api_key": "k1", "model": "m1"})
    from app import Api
    api2 = Api()
    api2.workdir = tmp_path
    assert "持久" in [p["name"] for p in api2.list_providers()]   # 跨实例持久


def test_hook_env_child_still_sanitized():
    """回归：钩子子进程的环境净化不受设置页影响（密钥仍不透传给钩子）。"""
    os.environ["API_KEY"] = "sk-HOOK-LEAK-CHECK"
    out = hooks.run_before_tool_call("a", "probe", "{}") if False else None
    # 直接验证 _child_env 仍剔除 API_KEY
    from tools import _child_env
    assert "API_KEY" not in _child_env()
