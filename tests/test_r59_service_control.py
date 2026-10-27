"""R59：借鉴 Codex 的两项实现。

  ① 命令 stdin 与引擎任务协议隔离（Codex: StdioPolicy::RedirectForShellTool 用 null）；
  ② Linux PR_SET_PDEATHSIG：父进程被强杀时子进程收到 SIGTERM。

  （③ 显式保留后台服务已在 93461f0 移除，相关测试随 tools.manage_services 一并清理。）
"""
import os
import subprocess
import sys
import time

import pytest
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
