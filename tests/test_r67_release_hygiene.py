"""R67：resume 角色/模式持久化 + AUTO_COMMIT 检查点。"""
import json
import subprocess
from pathlib import Path

import pytest

import config
import session as S
import tools as _tmod
from agent import CodingAgent, SYSTEM_PROMPT, _PLAN_SUFFIX, _READONLY_SUFFIX
from tools import Toolset


def _ts(tmp_path, role="main"):
    config.CMD_MEM_LIMIT_MB = 0
    return Toolset(tmp_path, role, name="t")


# ===== ① resume 角色/模式持久化 =====

def test_resume_keeps_readonly_role(tmp_path, config_module):
    config_module.SESSION_AUTOSAVE = True
    config_module.SESSION_DIR = str(tmp_path / "sessions")
    a = CodingAgent(system_prompt=SYSTEM_PROMPT + _READONLY_SUFFIX,
                    toolset=Toolset(tmp_path, "readonly", name="m"), mode="readonly")
    a.messages.append({"role": "user", "content": "分析一下"})
    a._persist(a.messages[-1])
    b = CodingAgent.resume(a.session_file)
    b.close()
    assert b.toolset.role == "readonly"
    assert "edit_file" not in b.registry and "write_file" not in b.registry
    assert "run_command" not in b.registry
    assert "只读分析模式" in b.messages[0]["content"]
    # 分叉 meta 也记录了角色/模式
    first = json.loads(b.session_file.read_text(encoding="utf-8").splitlines()[0])
    assert first["role"] == "readonly" and first["mode"] == "readonly"
    config_module.SESSION_AUTOSAVE = False


def test_resume_keeps_plan_mode(tmp_path, config_module):
    config_module.SESSION_AUTOSAVE = True
    config_module.SESSION_DIR = str(tmp_path / "sessions")
    a = CodingAgent(system_prompt=SYSTEM_PROMPT + _PLAN_SUFFIX,
                    toolset=Toolset(tmp_path, "readonly", name="m"), mode="plan")
    a.close()
    b = CodingAgent.resume(a.session_file)
    b.close()
    assert b.toolset.role == "readonly"
    assert "计划模式" in b.messages[0]["content"]
    config_module.SESSION_AUTOSAVE = False


def test_resume_main_stays_main(tmp_path, config_module):
    config_module.SESSION_AUTOSAVE = True
    config_module.SESSION_DIR = str(tmp_path / "sessions")
    trust = pytest.importorskip("trust")
    trust.set_trust(tmp_path, True)
    a = CodingAgent(toolset=Toolset(tmp_path, "main", name="m"))
    a.close()
    b = CodingAgent.resume(a.session_file)
    b.close()
    assert b.toolset.role == "main"
    assert "edit_file" in b.registry
    config_module.SESSION_AUTOSAVE = False


def test_resume_old_sessions_default_safely(tmp_path, config_module):
    """旧会话（无 mode 字段）：无 role 按 main 恢复；role=readonly 保持只读。"""
    config_module.SESSION_AUTOSAVE = True
    config_module.SESSION_DIR = str(tmp_path / "sessions")
    d = tmp_path / "sessions"
    d.mkdir(parents=True, exist_ok=True)
    f1 = d / "session-old1.jsonl"
    S.append_event(f1, {"v": S.VERSION, "type": "meta", "name": "m",
                        "forked_from": None, "model": None})
    S.append_event(f1, {"type": "msg", "msg": {"role": "user", "content": "hi"}})
    b = CodingAgent.resume(f1)
    b.close()
    assert b.toolset.role == "main"
    f2 = d / "session-old2.jsonl"
    S.append_event(f2, {"v": S.VERSION, "type": "meta", "name": "m",
                        "forked_from": None, "model": None, "role": "readonly"})
    S.append_event(f2, {"type": "msg", "msg": {"role": "user", "content": "hi"}})
    c = CodingAgent.resume(f2)
    c.close()
    assert c.toolset.role == "readonly"          # 旧只读会话不被升级
    config_module.SESSION_AUTOSAVE = False


# ===== ② AUTO_COMMIT 检查点 =====

def _git_init(tmp_path):
    def git(*a):
        subprocess.run(["git"] + list(a), cwd=str(tmp_path),
                       capture_output=True, check=True)
    git("init", "-q")
    git("config", "user.email", "t@t")
    git("config", "user.name", "t")
    return git


def _git_log(tmp_path):
    return subprocess.run(["git", "log", "--oneline"], cwd=str(tmp_path),
                          capture_output=True, text=True).stdout


def test_auto_commit_checkpoint(tmp_path, monkeypatch, config_module):
    monkeypatch.setattr(config_module, "AUTO_COMMIT", True)
    monkeypatch.setattr(_tmod, "_confirm", lambda prompt: True)
    git = _git_init(tmp_path)
    ts = _ts(tmp_path)
    ts.write_file("a.py", "v1\n")
    assert "jm: write a.py" in _git_log(tmp_path)
    ts.read_file("a.py")
    ts.edit_file("a.py", "v1", "v2\n")
    log = _git_log(tmp_path)
    assert "jm: edit a.py" in log
    assert "jm: write a.py" in log               # 两个独立检查点


def test_auto_commit_leaves_staged_files_alone(tmp_path, monkeypatch, config_module):
    monkeypatch.setattr(config_module, "AUTO_COMMIT", True)
    monkeypatch.setattr(_tmod, "_confirm", lambda prompt: True)
    git = _git_init(tmp_path)
    (tmp_path / "other.txt").write_text("user's staged work", encoding="utf-8")
    git("add", "other.txt")                       # 用户自己暂存的文件
    ts = _ts(tmp_path)
    ts.write_file("a.py", "v1\n")
    status = subprocess.run(["git", "status", "--porcelain"], cwd=str(tmp_path),
                            capture_output=True, text=True).stdout
    assert "A  other.txt" in status               # 仍在暂存区，没被顺手提交
    log = _git_log(tmp_path)
    assert "jm: write a.py" in log and "other.txt" not in log


def test_auto_commit_off_by_default(tmp_path, monkeypatch, config_module):
    monkeypatch.setattr(config_module, "AUTO_COMMIT", False)
    monkeypatch.setattr(_tmod, "_confirm", lambda prompt: True)
    _git_init(tmp_path)
    ts = _ts(tmp_path)
    ts.write_file("a.py", "v1\n")
    assert _git_log(tmp_path).strip() == ""       # 默认关：没有提交


def test_auto_commit_non_git_no_crash(tmp_path, monkeypatch, config_module):
    monkeypatch.setattr(config_module, "AUTO_COMMIT", True)
    monkeypatch.setattr(_tmod, "_confirm", lambda prompt: True)
    ts = _ts(tmp_path)                            # 非 git 目录
    assert "已写入" in ts.write_file("a.py", "v1\n")
