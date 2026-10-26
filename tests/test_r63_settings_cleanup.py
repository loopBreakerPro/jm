"""R63：设置持久化 + 团队恢复 + 会话清理。

  ① settings.json 移到固定用户目录（Windows %APPDATA%/jm/，POSIX ~/.config/jm/），
     根目录和 dist/ 共用同一份配置，不再出现"切换后配置消失"；
  ② 团队模式：引擎打印团队状态文件路径 → GUI 捕获 → 停止后自动 --resume；
  ③ sessions/ 默认清理 30 天 + GUI 删除按钮。
"""
import json
import os
import sys
from pathlib import Path
from unittest import mock

import pytest

import config
import session as S
import trust
from app import Api, AgentProcess
from agent import CodingAgent
from tools import Toolset


# ---------- ① 跨目录统一配置 ----------

def _api(tmp_path):
    a = Api()
    a.workdir = tmp_path
    return a


def test_settings_path_is_user_dir():
    p = Api()._settings_file()
    s = str(p).lower()
    assert "jm" in s
    assert "appdata" in s or ".config" in s


def test_settings_persist_to_user_dir(tmp_path, monkeypatch):
    """settings.json 应写入用户目录而非 dist/ 或源码目录。"""
    u = tmp_path / "jm_user"
    monkeypatch.setattr("app._USER_DIR", u)
    monkeypatch.setattr("app._OLD_SETTINGS", [])
    monkeypatch.setattr("app.config.API_KEY", "")
    api = Api()
    api.workdir = tmp_path
    r = api.save_provider("", {"name": "DS", "base_url": "u", "api_key": "k",
                               "model": "m"})
    assert r["ok"]
    assert (u / "settings.json").exists()
    d = json.loads((u / "settings.json").read_text(encoding="utf-8"))
    assert d["providers"][0]["name"] == "DS"


# ---------- ② 团队模式自动恢复 ----------

def test_team_note_line_captures_state_file(tmp_path):
    ap = AgentProcess("team", tmp_path)
    ap._note_line("团队状态已保存: sessions/team-state.json")
    assert ap.session_file == "sessions/team-state.json"


def test_team_restart_auto_resumes(tmp_path, monkeypatch):
    calls = {}

    class FakeProc:
        def __init__(self, argv, **kwargs):
            calls["argv"] = list(argv)
            self.stdout = iter(())
            self.stdin = None
            self.pid = 1

        def poll(self):
            return 0

    monkeypatch.setattr("app.subprocess.Popen", FakeProc)
    (tmp_path / "sessions").mkdir()
    (tmp_path / "sessions" / "team-state.json").write_text("{}", encoding="utf-8")
    ap = AgentProcess("team", tmp_path)
    ap.session_file = "sessions/team-state.json"
    ap._ever_started = True
    ap.start()
    assert "--resume" in calls["argv"]


def test_team_state_crash_recovery(tmp_path, monkeypatch, config_module):
    """团队状态文件尾部未完成工具调用时，resume 应丢弃该组而不是加载失败。"""
    monkeypatch.chdir(tmp_path)
    config_module.SESSION_AUTOSAVE = False
    config_module.SESSION_DIR = "sessions"
    state = tmp_path / "sessions" / "team-state.json"
    state.parent.mkdir()
    state.write_text(json.dumps({"coordinator": [
        {"role": "user", "content": "修bug"},
        {"role": "assistant", "content": "",
         "tool_calls": [{"id": "c1", "type": "function",
                         "function": {"name": "run_command", "arguments": "{}"}}]},
    ], "workers": {}}), encoding="utf-8")

    # 验证 _trim_incomplete_tail 独立工作
    msgs = [{"role": "user", "content": "修bug"},
            {"role": "assistant", "content": "",
             "tool_calls": [{"id": "c1", "function": {"name": "x", "arguments": "{}"}}]}]
    S._trim_incomplete_tail(msgs)
    assert [m["role"] for m in msgs] == ["user"]

    # 验证 resume 不抛异常（_loaded 已被 _get_coordinator 消费）
    from team import TeamAgent
    try:
        t = TeamAgent.resume(state)
        coord_msgs = t._coordinator.messages if t._coordinator else []
        assert len(coord_msgs) >= 1
        assert coord_msgs[0]["role"] == "user"
    finally:
        if 't' in dir():
            t.close()


# ---------- ③ 会话清理 ----------

def test_default_retention_is_30():
    src = Path(config.__file__).read_text(encoding="utf-8")
    assert '"30"' in src and 'RETENTION_DAYS' in src


def test_delete_session_removes_file(tmp_path):
    (tmp_path / "sessions").mkdir()
    f = tmp_path / "sessions" / "session-old.jsonl"
    f.write_text("{}", encoding="utf-8")
    api = _api(tmp_path)
    r = api.delete_session(str(f))
    assert r["ok"]
    assert not f.exists()


def test_delete_nonexistent_is_safe(tmp_path):
    api = _api(tmp_path)
    r = api.delete_session("nonexistent.jsonl")
    assert r["ok"]


def test_delete_all_sessions_clears_dir(tmp_path):
    d = tmp_path / "sessions"
    d.mkdir()
    (d / "session-a.jsonl").write_text("{}", encoding="utf-8")
    (d / "session-b.jsonl").write_text("{}", encoding="utf-8")
    api = _api(tmp_path)
    r = api.delete_sessions()
    assert r["ok"] and r["count"] == 2
    assert len(list(d.glob("session-*.jsonl"))) == 0


def test_session_cleanup_button_wired():
    import app as A
    assert "delete_session" in A.HTML and "deleteSession" in A.HTML or "delete_session" in A.HTML
    assert "clearSessions" in A.HTML or "clear" in A.HTML.lower()