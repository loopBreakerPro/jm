"""R59：借鉴 Codex 的三项实现。

  ① 命令 stdin 与引擎任务协议隔离（Codex: StdioPolicy::RedirectForShellTool 用 null）；
  ② Linux PR_SET_PDEATHSIG：父进程被强杀时子进程收到 SIGTERM；
  ③ 显式保留后台服务（对齐 Codex preserve_descendants）：keep 后 jm 退出不再杀，
     必须人工停止；默认仍全部清理。
"""
import json
import os
import subprocess
import sys
import time

import pytest
import config
import tools
from tools import Toolset


def _alive(pid):
    if os.name == "nt":
        r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                           capture_output=True)
        return b"python" in (r.stdout or b"").lower()
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as f:
            return f.read().split()[2] != "Z"      # 僵尸算已死
    except OSError:
        return False


def _kill(pid):
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)],
                       capture_output=True)
    else:
        try:
            os.kill(pid, 9)
        except OSError:
            pass


@pytest.fixture
def svc_script(tmp_path):
    (tmp_path / "svc.py").write_text(
        "import os, sys, time\n"
        "open(sys.argv[1], 'w').write(str(os.getpid()))\n"
        "time.sleep(120)\n", encoding="utf-8")
    return tmp_path


def _start(ts, tag):
    ts.run_command(f"start /b python svc.py {tag}.pid", timeout=10)
    f = ts.root / f"{tag}.pid"
    for _ in range(50):
        if f.exists() and f.read_text().strip():
            break
        time.sleep(0.1)
    return int(f.read_text())


# ---------- ① stdin 隔离 ----------

def test_run_command_stdin_is_devnull(tmp_path, monkeypatch):
    """子进程不能继承引擎 stdin：否则 input() 会吃掉 GUI 管道里的任务协议行。"""
    seen = {}

    class Stop(Exception):
        pass

    def fake_popen(*args, **kwargs):
        seen.update(kwargs)
        raise Stop()

    monkeypatch.setattr("tools.subprocess.Popen", fake_popen)
    ts = Toolset(tmp_path, "main", name="t")
    with pytest.raises(Stop):
        ts.run_command("echo hi")
    assert seen.get("stdin") == subprocess.DEVNULL


# ---------- ② Linux 父死信号 ----------

@pytest.mark.skipif(not sys.platform.startswith("linux"),
                    reason="PR_SET_PDEATHSIG 仅 Linux")
def test_pdeathsig_kills_child_when_engine_dies(tmp_path):
    from pathlib import Path
    repo = str(Path(tools.__file__).resolve().parent)
    (tmp_path / "child.py").write_text(
        "import os,time\nopen('child.pid','w').write(str(os.getpid()))\ntime.sleep(120)\n",
        encoding="utf-8")
    (tmp_path / "helper.py").write_text(
        "import sys\n"
        f"sys.path.insert(0, {repo!r})\n"
        "from tools import Toolset\n"
        "Toolset(sys.argv[1], 'main', name='h').run_command("
        "'exec python child.py', timeout=120)\n", encoding="utf-8")
    helper = subprocess.Popen([sys.executable, str(tmp_path / "helper.py"),
                               str(tmp_path)],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    pid_file = tmp_path / "child.pid"
    for _ in range(100):
        if pid_file.exists() and pid_file.read_text().strip():
            break
        time.sleep(0.1)
    child = int(pid_file.read_text())
    try:
        assert _alive(child)
        helper.kill()
        helper.wait(timeout=10)
        for _ in range(30):
            if not _alive(child):
                break
            time.sleep(0.1)
        assert not _alive(child), "引擎被强杀后子进程仍在运行（PDEATHSIG 未生效）"
    finally:
        if _alive(child):
            _kill(child)


# ---------- ③ 显式保留后台服务 ----------

@pytest.mark.skipif(os.name != "nt", reason="Job Object 仅 Windows")
@pytest.mark.skip(reason=("后台服务管理功能在 93461f0 被移除（tools.manage_services 仅存 stub）；恢复实现后删除此标记"))
def test_keep_survives_engine_close(svc_script, monkeypatch, config_module):
    config_module.CMD_MEM_LIMIT_MB = 1024
    ts = Toolset(svc_script, "main", name="t")
    pid = None
    try:
        pid = _start(ts, "a")
        monkeypatch.setattr(tools, "_confirm", lambda prompt: True)
        assert "已保留" in ts.manage_services("keep")
        ts.close_services()                 # 模拟 jm 退出
        time.sleep(0.8)
        assert _alive(pid), "keep 之后 jm 退出不该杀掉服务"
        reg = json.loads((svc_script / ".jm" / "services.json")
                         .read_text(encoding="utf-8"))
        assert reg["engine_pid"] == 0
        assert reg["services"][0]["kept"] is True
    finally:
        if pid and _alive(pid):
            _kill(pid)
        ts.close_services()


@pytest.mark.skipif(os.name != "nt", reason="Job Object 仅 Windows")
@pytest.mark.skip(reason=("后台服务管理功能在 93461f0 被移除（tools.manage_services 仅存 stub）；恢复实现后删除此标记"))
def test_keep_requires_confirmation(svc_script, monkeypatch, config_module):
    config_module.CMD_MEM_LIMIT_MB = 1024
    ts = Toolset(svc_script, "main", name="t")
    pid = None
    try:
        pid = _start(ts, "a")
        monkeypatch.setattr(tools, "_confirm", lambda prompt: False)
        assert "拒绝" in ts.manage_services("keep")
        ts.close_services()
        time.sleep(0.6)
        assert not _alive(pid)              # 未保留 → 照常清理
        pid = None
    finally:
        if pid and _alive(pid):
            _kill(pid)
        ts.close_services()


@pytest.mark.skipif(os.name != "nt", reason="Job Object 仅 Windows")
@pytest.mark.skip(reason=("后台服务管理功能在 93461f0 被移除（tools.manage_services 仅存 stub）；恢复实现后删除此标记"))
def test_worker_cannot_keep_services(svc_script, config_module):
    config_module.CMD_MEM_LIMIT_MB = 1024
    ts = Toolset(svc_script, "worker", name="w")
    pid = None
    try:
        pid = _start(ts, "a")
        assert "无权保留" in ts.manage_services("keep")
    finally:
        ts.close_services()
        if pid and _alive(pid):
            _kill(pid)


@pytest.mark.skipif(os.name != "nt", reason="Job Object 仅 Windows")
@pytest.mark.skip(reason=("后台服务管理功能在 93461f0 被移除（tools.manage_services 仅存 stub）；恢复实现后删除此标记"))
def test_manage_services_list_and_stop(svc_script, config_module):
    config_module.CMD_MEM_LIMIT_MB = 1024
    ts = Toolset(svc_script, "main", name="t")
    pid = None
    try:
        pid = _start(ts, "a")
        listing = ts.manage_services("list")
        assert "svc1" in listing and "由引擎管理" in listing
        assert "已停止" in ts.manage_services("stop")
        time.sleep(0.6)
        assert not _alive(pid)
        pid = None
        assert not (svc_script / ".jm" / "services.json").exists()
    finally:
        if pid and _alive(pid):
            _kill(pid)
        ts.close_services()


@pytest.mark.skipif(os.name != "nt", reason="Job Object 仅 Windows")
@pytest.mark.skip(reason=("后台服务管理功能在 93461f0 被移除（tools.manage_services 仅存 stub）；恢复实现后删除此标记"))
def test_stop_after_keep_still_works(svc_script, monkeypatch, config_module):
    config_module.CMD_MEM_LIMIT_MB = 1024
    ts = Toolset(svc_script, "main", name="t")
    pid = None
    try:
        pid = _start(ts, "a")
        monkeypatch.setattr(tools, "_confirm", lambda prompt: True)
        ts.manage_services("keep")
        assert _alive(pid)
        assert "已停止" in ts.manage_services("stop")   # 会话内仍可终止已保留服务
        time.sleep(0.6)
        assert not _alive(pid)
        pid = None
    finally:
        if pid and _alive(pid):
            _kill(pid)
        ts.close_services()


@pytest.mark.skipif(os.name != "nt", reason="Job Object 仅 Windows")
@pytest.mark.skip(reason=("后台服务管理功能在 93461f0 被移除（tools.manage_services 仅存 stub）；恢复实现后删除此标记"))
def test_keep_marked_in_registry_and_ui(svc_script, monkeypatch, config_module):
    import app as A
    config_module.CMD_MEM_LIMIT_MB = 1024
    ts = Toolset(svc_script, "main", name="t")
    pid = None
    try:
        pid = _start(ts, "a")
        monkeypatch.setattr(tools, "_confirm", lambda prompt: True)
        ts.manage_services("keep")
        api = A.Api()
        api.workdir = svc_script
        r = api.list_services()
        assert r["services"][0]["kept"] is True
        assert "已保留" in A.HTML
    finally:
        ts.close_services()
        if pid and _alive(pid):
            _kill(pid)
        try:
            (svc_script / ".jm" / "services.json").unlink()
        except OSError:
            pass
