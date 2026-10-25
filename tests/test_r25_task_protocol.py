"""R25：GUI 多行任务传输协议（哨兵 + JSON 单行承载）。
修复前证据：多行任务只剩第一行（"请帮我完成以下开发任务："后正文全丢，
引擎检查上个会话发现同样问题复现两次）。"""
import json
import subprocess
import sys
import time
from pathlib import Path

import config
from agent import parse_task_line

TASK_SENTINEL = config.TASK_SENTINEL
MULTILINE = "请帮我完成以下开发任务：\n新建 math_utils.py。\n在里面写 fib(n)。\n再写测试并运行。"


def test_parse_task_line_sentinel_multiline():
    raw = TASK_SENTINEL + json.dumps(MULTILINE)          # GUI 实际写入的单行
    task, images = parse_task_line(raw)
    assert task == MULTILINE and images == []            # 全部内容完整还原（R27 起返回二元组）


def test_parse_task_line_plain_passthrough():
    assert parse_task_line("帮我修复登录 bug") == ("帮我修复登录 bug", [])
    assert parse_task_line("") == ("", [])
    assert parse_task_line("  ") == ("  ", [])          # 不做静默处理，交由调用方 strip


def test_parse_task_line_malformed_falls_back():
    """协议损坏时退回原文而不是丢内容。"""
    raw = TASK_SENTINEL + "{这不是合法 JSON"
    assert parse_task_line(raw) == ("{这不是合法 JSON", [])


def test_parse_task_line_sentinel_inside_task_survives():
    """任务正文本身含哨兵字样时不受影响（只按前缀切一次，JSON 承载正文）。"""
    inner = "任务内容里包含 " + TASK_SENTINEL + " 字样"
    raw = TASK_SENTINEL + json.dumps(inner)
    assert parse_task_line(raw) == (inner, [])


def test_gui_send_multiline_arrives_intact(tmp_path):
    """端到端（stub 引擎）：GUI AgentProcess 发送多行任务 → 引擎收到完整单行协议并还原。"""
    from app import AgentProcess, Api
    stub = (
        "import sys\n"
        "line = sys.stdin.readline()\n"
        "print('GOT:' + ('MULTILINE-OK' if line.startswith('@') and chr(10) in json.loads(line[len('@@" + "PI-TASK@@'):]) else 'BROKEN'), flush=True)\n"
    ).replace("import sys", "import sys, json", 1)
    script = tmp_path / "_stub.py"
    script.write_text(stub, encoding="utf-8")

    ap = AgentProcess("agent", tmp_path)
    ap._argv = lambda: [sys.executable, "-u", str(script)]
    assert ap.start()
    ap.send(MULTILINE)                                   # GUI 路径：自动加哨兵
    deadline = time.time() + 15
    got = ""
    while time.time() < deadline and "MULTILINE" not in got:
        got += "\n".join(ap.drain())
        time.sleep(0.2)
    assert "MULTILINE-OK" in got
    ap.stop()


def test_approval_answer_goes_raw(tmp_path):
    """审批应答（y）必须走原始通道——不能被包进任务协议。"""
    from app import AgentProcess
    stub = (
        "import sys\n"
        "print('⚠ 危险命令，确认执行？[y/N] x', flush=True)\n"
        "ans = sys.stdin.readline().strip()\n"
        "print('ANSWER:' + ans, flush=True)\n"
    )
    script = tmp_path / "_stub2.py"
    script.write_text(stub, encoding="utf-8")
    ap = AgentProcess("agent", tmp_path)
    ap._argv = lambda: [sys.executable, "-u", str(script)]
    ap.start()
    deadline = time.time() + 15
    while time.time() < deadline and not ap.awaiting:
        ap.drain(); time.sleep(0.1)
    assert ap.awaiting
    ap.send("y", raw=True)                              # 审批应答 = 原始通道
    deadline = time.time() + 15
    lines = []
    while time.time() < deadline and not any(l.startswith("ANSWER:") for l in lines):
        lines.extend(ap.drain()); time.sleep(0.1)
    assert "ANSWER:y" in lines
    ap.stop()


def test_team_loop_uses_protocol(tmp_path, monkeypatch, config_module):
    """team.py 主循环同样解析哨兵协议。"""
    monkeypatch.chdir(tmp_path)
    import team
    team_src = Path(__file__).resolve().parents[1] / "team.py"
    assert "parse_task_line" in team_src.read_text(encoding="utf-8")
    # 冒烟：解析函数在 team 命名空间可用
    assert callable(team.parse_task_line)
