"""R45：Docker 容器沙箱——可用性检测、隔离参数、环境变量传递、失败路径。
注：本机无 Docker，容器内真机运行未验证（见 README「未验证项」）。"""
import os
import subprocess
import tempfile
from pathlib import Path

import pytest

import sandbox


# ===== 命令构造（核心隔离保证，纯函数可测）=====

def test_run_command_has_isolation_flags(tmp_path):
    cmd = sandbox.build_run_command(tmp_path)
    joined = " ".join(cmd)
    # 只挂载项目目录，容器内无其他宿主路径
    assert f"-v {tmp_path.resolve()}:{sandbox.CONTAINER_WORKDIR}:rw" in joined
    assert f"-w {sandbox.CONTAINER_WORKDIR}" in joined
    # 不挂 docker socket（否则容器能操作宿主 Docker/数据库）
    assert "docker.sock" not in joined
    # 资源与文件系统限制
    assert "--memory 2g" in joined and "--cpus 2" in joined
    assert "--pids-limit 512" in joined
    assert "--read-only" in joined and "/tmp:rw,size=256m" in joined
    # 一次性容器 + 交互式 stdio（审批应答需要 stdin）
    assert "--rm" in joined and "run -i" in joined
    # 标记在容器内，避免递归再套沙箱
    assert "JM_IN_SANDBOX=1" in joined
    assert cmd[-2:] == ["python", f"{sandbox.CONTAINER_APP}/agent.py"]


def test_run_command_custom_limits_and_team_mode(tmp_path):
    cmd = sandbox.build_run_command(tmp_path, "team", memory="4g", cpus="4", pids=256)
    joined = " ".join(cmd)
    assert "--memory 4g" in joined and "--cpus 4" in joined and "--pids-limit 256" in joined
    assert cmd[-1].endswith("/team.py")


def test_env_file_passed_instead_of_inline_env(tmp_path):
    """密钥经 --env-file 传递（不在进程参数里），且文件内容格式正确。"""
    ef = sandbox._env_file({"API_KEY": "sk-test", "MODEL": "m1", "EMPTY": ""})
    try:
        cmd = sandbox.build_run_command(tmp_path, env_vars=ef)
        joined = " ".join(cmd)
        assert "--env-file" in joined
        assert "sk-test" not in joined            # 密钥不出现在命令行
        content = ef.read_text(encoding="utf-8")
        assert "API_KEY=sk-test" in content and "MODEL=m1" in content
    finally:
        ef.unlink()


def test_env_file_rejects_multiline_values(tmp_path):
    """含换行的值会破坏 env-file 格式 → 跳过（不静默注入错误配置）。"""
    ef = sandbox._env_file({"GOOD": "ok", "BAD": "line1\nline2"})
    try:
        c = ef.read_text(encoding="utf-8")
        assert "GOOD=ok" in c and "BAD" not in c
    finally:
        ef.unlink()


# ===== 可用性检测与失败路径 =====

def test_available_reports_missing_docker(monkeypatch):
    monkeypatch.setattr(sandbox, "docker_exe", lambda: None)
    ok, reason = sandbox.available()
    assert ok is False and "Docker" in reason


def test_available_reports_daemon_down(monkeypatch, tmp_path):
    monkeypatch.setattr(sandbox, "docker_exe", lambda: r"C:ake\docker.exe")
    fake = subprocess.CompletedProcess(
        args=[], returncode=1, stdout="",
        stderr="Cannot connect to the Docker daemon at unix:///var/run/docker.sock")
    monkeypatch.setattr(sandbox, "_run", lambda *a, **k: fake)
    ok, reason = sandbox.available()
    assert ok is False and "Docker Desktop" in reason


def test_available_ok(monkeypatch):
    monkeypatch.setattr(sandbox, "docker_exe", lambda: r"C:ake\docker.exe")
    fake = subprocess.CompletedProcess(args=[], returncode=0, stdout="27.1.1\n", stderr="")
    monkeypatch.setattr(sandbox, "_run", lambda *a, **k: fake)
    ok, reason = sandbox.available()
    assert ok is True and "27.1.1" in reason


def test_engine_root_fails_when_frozen(monkeypatch):
    monkeypatch.setattr(sandbox, "engine_root", sandbox.engine_root)
    import sys
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    with pytest.raises(sandbox.SandboxUnavailable, match="源码"):
        sandbox.engine_root()


def test_build_image_requires_docker(monkeypatch):
    monkeypatch.setattr(sandbox, "docker_exe", lambda: None)
    with pytest.raises(sandbox.SandboxUnavailable, match="Docker"):
        sandbox.build_image()


def test_check_ready_missing_image(monkeypatch, tmp_path):
    monkeypatch.setattr(sandbox, "available", lambda: (True, "Docker 27"))
    monkeypatch.setattr(sandbox, "image_exists", lambda: False)
    r = sandbox.check_ready(tmp_path)
    assert r["ok"] is False and "镜像" in r["msg"] and "--build-image" in r["msg"]


def test_check_ready_ok(monkeypatch, tmp_path):
    monkeypatch.setattr(sandbox, "available", lambda: (True, "Docker 27"))
    monkeypatch.setattr(sandbox, "image_exists", lambda: True)
    r = sandbox.check_ready(tmp_path)
    assert r["ok"] is True and "run" in r["cmd"] and "-i" in r["cmd"]


def test_dockerfile_copies_sources_and_drops_privileges():
    """镜像定义：非 root 用户运行 + 工作目录在挂载点。"""
    df = sandbox.DOCKERFILE.format(sources=" ".join(sandbox.ENGINE_SOURCES),
                                   workdir=sandbox.CONTAINER_WORKDIR)
    assert "USER jm" in df
    assert f"WORKDIR {sandbox.CONTAINER_WORKDIR}" in df
    assert "agent.py" in df
    for f in sandbox.ENGINE_SOURCES:            # 引擎依赖的模块都要进镜像
        assert f in df


def test_env_file_cleanup_waits_for_process(tmp_path):
    """修复前：Popen 后立即删 env 文件 → docker 读不到（实测报
    "open ...: The system cannot find the file specified"）。"""
    import subprocess, time
    ef = sandbox._env_file({"K": "v"})
    p = subprocess.Popen(["cmd", "/c", "ping -n 3 127.0.0.1 >nul"])
    sandbox.cleanup_when_done(p, ef)
    assert ef.exists()                       # 进程运行中：文件必须还在
    p.wait()
    deadline = time.time() + 5
    while time.time() < deadline and ef.exists():
        time.sleep(0.05)
    assert not ef.exists()                   # 结束后清理


def test_sandbox_engine_uses_agent_mode(tmp_path):
    """沙箱启动必须传 self.mode：团队会话 + 沙箱曾硬编码 "agent"，
    容器里跑的是单代理引擎（无 dispatch/integrate，行为静默退化）。"""
    from app import AgentProcess
    ap = AgentProcess("team", tmp_path, sandbox=True)
    argv = ap._argv()
    assert any(a.endswith("team.py") for a in argv), argv
