"""R48：三个"底裤级"问题的回归（均先取证）：
  ① edit_file 超长内容不崩（实测 50KB/150KB 正常）——回归保护；
  ② 协议行不再挂在提示符后（"任务> @@PI-TOOL@@" 曾导致界面显示原始串）；
  ③ resume 后不丢失"已改过哪些文件"的事实（曾导致只改测试就误报 reward hacking）。"""
import json
from types import SimpleNamespace

import config
import pytest
from agent import CodingAgent
from tools import Toolset


# ===== ① edit_file 大负载 =====

def test_edit_file_large_payload(tmp_path, monkeypatch):
    monkeypatch.setattr("tools._confirm", lambda prompt: True)   # main 角色 diff 确认
    ws = Toolset(tmp_path, "main", name="m")
    ws.write_file("big.py", "MARKER = 1\n")
    big = "DATA = '''\n" + ("中文\"引号'转义\n" * 9000) + "'''\n"   # ~8 万字符
    assert len(big) > 60_000
    out = ws.edit_file("big.py", "MARKER = 1", big)
    assert "替换 1 处" in out
    assert (tmp_path / "big.py").stat().st_size > 60_000


def test_edit_file_large_missing_old_reports_cleanly(tmp_path, monkeypatch):
    """大负载但匹配不到 → 明确报错（不崩、不半改）。"""
    monkeypatch.setattr("tools._confirm", lambda prompt: True)
    ws = Toolset(tmp_path, "main", name="m")
    ws.write_file("a.py", "X = 1\n")
    with pytest.raises(ValueError, match="未在文件中找到"):
        ws.edit_file("a.py", "NOT_THERE", "y" * 100_000)
    assert (tmp_path / "a.py").read_text(encoding="utf-8") == "X = 1\n"


# ===== ② 协议行前缀（界面侧防御 + 引擎侧换行）=====

def test_ui_strips_prompt_prefix_defensively():
    import app as A
    # 界面必须能容忍"任务> @@PI-TOOL@@"这类前缀残留
    assert "任务>" in A.HTML
    assert "indexOf('@@PI-TOOL@@')" in A.HTML
    # 不得再要求哨兵在行首
    assert "l.indexOf('@@PI-TOOL@@') === 0" not in A.HTML


def test_engine_prints_newline_after_piped_prompt():
    import app as A
    import agent as AG
    # 引擎在非 TTY 下读入任务后补换行（源码层保证协议行独立成行）
    src = open(AG.__file__, encoding="utf-8").read()
    assert "if not _stdout_is_tty():" in src and "print()" in src


# ===== ③ resume 恢复"已改过"事实 =====

def _msgs_with_edits(paths):
    calls = [{"id": f"c{i}", "type": "function",
              "function": {"name": "write_file",
                           "arguments": json.dumps({"path": p, "content": "x"})}}
             for i, p in enumerate(paths)]
    return [{"role": "system", "content": "s"},
            {"role": "user", "content": "任务"},
            {"role": "assistant", "content": "", "tool_calls": calls},
            *[{"role": "tool", "tool_call_id": c["id"], "content": "已写入"}
              for c in calls]]


def test_historical_changed_paths_extraction():
    msgs = _msgs_with_edits(["src/app.py", "tests/test_app.py"])
    paths = CodingAgent._historical_changed_paths(msgs)
    assert paths == {"src/app.py", "tests/test_app.py"}


def test_resume_restores_changed_paths(tmp_path, monkeypatch, config_module):
    """修复前：resume 后 changed_paths 为空 → 只改测试就误报 reward hacking。"""
    monkeypatch.chdir(tmp_path)
    config_module.SESSION_AUTOSAVE = True
    config_module.SESSION_DIR = str(tmp_path / "sessions")
    config_module.LOG_DIR = "logs"
    monkeypatch.setattr("builtins.input", lambda *a, **k: "y")
    # 造一个已有 src 改动的会话
    a = CodingAgent(toolset=Toolset(tmp_path, "main", name="m"))
    for m in _msgs_with_edits(["src/app.py"]):
        a.messages.append(m)
        a._persist(m)
    b = CodingAgent.resume(a.session_file)
    assert "src/app.py" in b.toolset.changed_paths        # 修复前为空集
    assert "src/app.py" in b.toolset.reported_changes     # 历史不重复告警
    # 现在只改测试文件 → 不应再误报
    (tmp_path / "tests").mkdir(exist_ok=True)
    (tmp_path / "tests" / "test_app.py").write_text("def t():\n    assert True\n",
                                                    encoding="utf-8")
    b.toolset.write_file("tests/test_app.py", "def t():\n    assert True\n")
    out = b.toolset.run_command("python -m pytest tests -q")
    assert "reward hacking" not in out                    # 修复前为 True
    config_module.SESSION_AUTOSAVE = False
    a.close(); b.close()


def test_new_session_still_warns_when_only_tests(tmp_path, monkeypatch, config_module):
    """对照：全新的会话（无历史）只改测试时仍必须告警——防线不能被打漏。"""
    monkeypatch.chdir(tmp_path)
    config_module.LOG_DIR = "logs"
    config_module.SESSION_AUTOSAVE = False
    monkeypatch.setattr("builtins.input", lambda *a, **k: "y")
    ws = Toolset(tmp_path, "main", name="m")
    (tmp_path / "tests").mkdir()
    # 通过工具新建测试文件（新建不受防篡改拦截，但计入改动集）
    ws.write_file("tests/test_a.py", "def test_a():\n    assert True\n")
    out = ws.run_command("python -m pytest tests -q")
    assert "reward hacking" in out


def test_changes_modal_has_all_close_paths():
    """改动面板必须有三种退出方式（曾只有一个小 ✕，用户找不到退出）。"""
    import app as A
    h = A.HTML
    assert "closeChanges()" in h
    assert "✕ 关闭" in h
    # 背景点击
    assert "_chgsEl.addEventListener('click'" in h
    # Esc 统一关闭最上层弹层
    assert "closeTopOverlay" in h and "anyOverlayOpen" in h


def test_diff_lines_are_color_coded():
    """改动面板：新增/删除/hunk 三类行必须分别着色（曾同色难辨）。"""
    import app as A
    h = A.HTML
    for cls in (".d-add", ".d-del", ".d-hunk", ".d-file"):
        assert cls in h
    assert "renderDiffLines" in h
    # 绿色/红色语义（浅底深字，便于区分）
    assert "#e6ffec" in h and "#ffebe9" in h


def test_transcript_lines_are_role_colored():
    import app as A
    h = A.HTML
    for cls in (".t-user", ".t-assist", ".t-call", ".t-result"):
        assert cls in h
    # 转写不再用 420 字符的激进截断
    src = open(A.__file__, encoding="utf-8").read()
    assert "limit = 3000" in src
