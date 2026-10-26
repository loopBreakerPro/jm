"""R13：GUI 管道输入被 GBK stdin 解读成乱码+surrogateescape（修复前取证：
转储 user='浣犳槸浠\\udc80涔堟ā鍨\\udc8b'，即「你是什么模型」的 UTF-8 字节按 GBK 解码）。
机制级回归：默认 GBK locale 的管道 stdin，经 force_utf8_stdio 后正确读 UTF-8。"""
import os
import subprocess
import sys
from pathlib import Path

PI = Path(__file__).resolve().parents[1]


def _run_child(code, env_extra=None):
    env = {k: v for k, v in os.environ.items()
           if k not in ("PYTHONIOENCODING", "PYTHONUTF8")}   # 模拟 bootloader 剥离
    env.update(env_extra or {})
    return subprocess.run([sys.executable, "-X", "utf8=0", "-c", code],
                          input="你是什么模型\n".encode("utf-8"),   # GUI 写入的字节
                          capture_output=True, timeout=60, env=env)


def test_piped_utf8_stdin_decoded_correctly():
    """修复前：子进程 stdin 用 GBK 解码 UTF-8 字节 → 乱码 + \\udc80。"""
    # 不修复：读出乱码（显式 GBK + surrogateescape：精确复刻 locale-GBK 时代
    # 的坏行为——\udc80 乱码；CI 是 cp1252，靠系统 locale 的话长得不一样）
    r = _run_child("import sys; print(repr(sys.stdin.readline()))",
                   env_extra={"PYTHONIOENCODING": "gbk:surrogateescape"})
    assert r.returncode == 0
    out = r.stdout.decode("utf-8", "replace")
    assert "\\udc80" in out or "浣犳" in out            # 确认坏行为存在
    # 修复后：force_utf8_stdio 之后再读，得到正确文本
    code = ("import sys; sys.path.insert(0, r'%s'); "
            "import config; config.force_utf8_stdio(); "
            "print(sys.stdin.readline().strip())" % PI)
    r2 = _run_child(code)
    assert r2.returncode == 0, r2.stderr[-200:]
    assert "你是什么模型" in r2.stdout.decode("utf-8", "replace")


def test_task_surrogates_sanitized_at_run_entry(tmp_path, monkeypatch, config_module):
    """纵深防御：即便坏字符进入 run()，也在入历史前被剥离。"""
    from types import SimpleNamespace
    from agent import CodingAgent
    from tools import Toolset
    monkeypatch.chdir(tmp_path)

    captured = {}

    def fake_chat():
        captured["last_user"] = next(m["content"] for m in a.messages
                                     if m["role"] == "user")
        raise RuntimeError("stop")                       # 拿到内容即停

    a = CodingAgent(toolset=Toolset(tmp_path, "readonly", name="m"))
    a._chat = fake_chat
    a.run("任务" + chr(0xDC80) + "结束")
    assert chr(0xDC80) not in captured["last_user"]
    assert captured["last_user"] == "任务结束"
    a.close()
