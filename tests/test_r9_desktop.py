"""R9 桌面版：子进程驱动与审批链路（用确定性桩引擎，离线可测）。"""
import subprocess
import sys
import threading
import time
from pathlib import Path

from app import AgentProcess

STUB = (
    "import sys\n"
    "print('任务>')\n"
    "print('⚠ 危险命令，确认执行？[y/N] rd /s /q x')\n"
    "sys.stdout.flush()\n"
    "ans = sys.stdin.readline().strip()\n"
    "print('RESULT:' + ans)\n"
)


def _stub_agent(tmp_path):
    ap = AgentProcess("agent", tmp_path)
    script = tmp_path / "_stub_engine.py"
    script.write_text(STUB, encoding="utf-8")
    ap._argv = lambda: [sys.executable, "-u", str(script)]
    return ap


def test_approval_roundtrip(tmp_path):
    ap = _stub_agent(tmp_path)
    assert ap.start()
    deadline = time.time() + 15
    while time.time() < deadline and not ap.awaiting:
        ap.drain()
        time.sleep(0.1)
    assert ap.awaiting                              # [y/N] 提示被识别
    assert ap.send("y", raw=True)                    # 批准按钮 → 引擎 stdin（原始通道）
    assert not ap.awaiting                          # 应答后等待状态复位
    deadline = time.time() + 15
    lines = []
    while time.time() < deadline and not any(l.startswith("RESULT") for l in lines):
        lines.extend(ap.drain())
        time.sleep(0.1)
    assert "RESULT:y" in lines and "> y" in lines
    ap.stop()
    assert not ap.running()


def test_send_fails_when_not_running(tmp_path):
    ap = _stub_agent(tmp_path)
    assert ap.send("x") is False                    # 引擎未启动
    assert ap.drain() == []


def test_stop_kills_stub(tmp_path):
    ap = _stub_agent(tmp_path)
    ap.start()
    time.sleep(0.5)
    assert ap.running()
    ap.stop()
    assert not ap.running()
