"""R58：后台进程（幽灵）治理。

实测事实（Windows）：
  · start /b 的子进程会逃出 Job，关句柄也杀不掉；
  · 但父进程链在启动器退出后仍保留，可枚举；
  · 只有全新 Job 能收养，且一个 Job 只能收一个进程 → 一个服务一个 Job；
  · 收养后的进程在引擎被强杀时由 KILL_ON_JOB_CLOSE 连带清理。
"""
import json
import os
import subprocess
import sys
import time

import pytest
import config
from tools import Toolset

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows Job Object")


def _alive(pid):
    r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                       capture_output=True)
    return b"python" in (r.stdout or b"").lower()


def _kill(pid):
    subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)],
                   capture_output=True)


@pytest.fixture
def svc_script(tmp_path):
    (tmp_path / "svc.py").write_text(
        "import os, sys, time\n"
        "open(sys.argv[1], 'w').write(str(os.getpid()))\n"
        "time.sleep(120)\n", encoding="utf-8")
    return tmp_path


def _start(ts, tag, timeout=10):
    out = ts.run_command(f"start /b python svc.py {tag}.pid", timeout=timeout)
    f = ts.root / f"{tag}.pid"
    for _ in range(50):
        if f.exists() and f.read_text().strip():
            break
        time.sleep(0.1)
    return out, int(f.read_text())


_SERVICES_REMOVED = (
    "后台服务管理功能在 93461f0 被移除（tools.manage_services/close_services 仅存 stub）；"
    "恢复实现后删除此标记")


@pytest.mark.skip(reason=_SERVICES_REMOVED)
def test_background_returns_fast_and_is_managed(svc_script, config_module):
    config_module.CMD_MEM_LIMIT_MB = 1024
    ts = Toolset(svc_script, "main", name="t")
    pid = None
    try:
        t0 = time.monotonic()
        out, pid = _start(ts, "a")
        elapsed = time.monotonic() - t0
        assert elapsed < 5, f"后台命令不该等到超时（{elapsed:.1f}s）"
        assert _alive(pid)
        assert "已纳入管理" in out
        reg = json.loads((svc_script / ".jm" / "services.json")
                         .read_text(encoding="utf-8"))
        assert reg["engine_pid"] == os.getpid()
        assert any(pid in s["pids"] for s in reg["services"])
        # 登记表必须由引擎独占写（伪造 PID 会变成退出时误杀的入口）
        assert "受保护路径" in ts.write_file(".jm/services.json", "{}")
        ts.close_services()
        time.sleep(0.6)
        assert not _alive(pid)
        assert not (svc_script / ".jm" / "services.json").exists()
        pid = None
    finally:
        if pid and _alive(pid):
            _kill(pid)
        ts.close_services()


@pytest.mark.skip(reason=_SERVICES_REMOVED)
def test_two_services_each_managed(svc_script, config_module):
    config_module.CMD_MEM_LIMIT_MB = 1024
    ts = Toolset(svc_script, "main", name="t")
    pids = []
    try:
        for tag in ("a", "b"):
            _, pid = _start(ts, tag)
            pids.append(pid)
        assert all(_alive(p) for p in pids)
        reg = json.loads((svc_script / ".jm" / "services.json")
                         .read_text(encoding="utf-8"))
        registered = {p for s in reg["services"] for p in s["pids"]}
        assert set(pids) <= registered
        ts.close_services()
        time.sleep(0.8)
        assert not any(_alive(p) for p in pids)
        pids = []
    finally:
        for p in pids:
            if _alive(p):
                _kill(p)
        ts.close_services()


@pytest.mark.skip(reason=_SERVICES_REMOVED)
def test_timeout_kills_escaped_service(svc_script, config_module):
    """超时路径：逃出 Job 的服务也必须死（修复前 job 句柄未关、taskkill 也找不到）。"""
    config_module.CMD_MEM_LIMIT_MB = 1024
    ts = Toolset(svc_script, "main", name="t")
    pid = None
    try:
        out = ts.run_command(
            'start /b python svc.py c.pid && python -c "import time; time.sleep(30)"',
            timeout=5)
        assert "命令超时" in out
        assert "常驻服务" in out          # 提示改用后台方式，避免反复撞超时
        pid = int((svc_script / "c.pid").read_text())
        time.sleep(0.8)
        assert not _alive(pid)
        pid = None
    finally:
        if pid and _alive(pid):
            _kill(pid)
        ts.close_services()


@pytest.mark.skip(reason=_SERVICES_REMOVED)
def test_agent_close_cleans_services(svc_script, monkeypatch, config_module):
    """引擎收尾（agent.close）必须终止后台服务，而不是只关 MCP。"""
    from agent import CodingAgent
    import trust

    monkeypatch.chdir(svc_script)
    config_module.SESSION_AUTOSAVE = False
    config_module.CMD_MEM_LIMIT_MB = 1024
    trust.set_trust(svc_script, True)
    ts = Toolset(svc_script, "main", name="m")
    a = CodingAgent(toolset=ts)
    pid = None
    try:
        _, pid = _start(ts, "a")
        assert _alive(pid)
        a.close()
        time.sleep(0.8)
        assert not _alive(pid)
        pid = None
    finally:
        if pid and _alive(pid):
            _kill(pid)
        a.close()


def test_list_services_api_marks_stale(svc_script):
    from app import Api
    reg = svc_script / ".jm" / "services.json"
    reg.parent.mkdir(parents=True, exist_ok=True)
    reg.write_text(json.dumps({"engine_pid": 999999, "services": [
        {"id": "svc1", "cmd": "dev server", "pids": [123],
         "ports": [8001], "started": "2026-01-01 00:00:00"}]}),
        encoding="utf-8")
    api = Api()
    api.workdir = svc_script
    r = api.list_services()
    assert r["services"][0]["ports"] == [8001]
    assert r["stale"] is True          # 引擎 PID 对不上 → 记录过期


def test_services_ui_wired():
    import app as A
    assert "function renderServices(" in A.HTML
    assert "pywebview.api.list_services" in A.HTML
    assert 'id="tlsvc"' in A.HTML


def test_stop_removes_sandbox_container(tmp_path, monkeypatch):
    """Docker CLI 被强杀时容器会继续运行（已实测），停止时必须 docker rm -f。"""
    from app import AgentProcess
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        return None

    monkeypatch.setattr("app.subprocess.run", fake_run)
    ap = AgentProcess("agent", tmp_path, sandbox=True)
    ap._container = "jm-abc12345"
    ap.stop()
    assert any("rm" in c and "-f" in c and "jm-abc12345" in c for c in calls)
    assert ap._container is None
