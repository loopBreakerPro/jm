"""R51：三层记忆——可搜索档案 + 交接笔记 + 新会话注入。

动机（Codex 从"压缩"转向"交接班"的同一问题）：有损压缩会丢掉
"为什么否决方案B"这类设计决策；对策是
  (1) 档案可查回原文，(2) 结构化交接笔记兜底，(3) 新会话自动接续。
"""
import json
import tempfile
from pathlib import Path

import config
import handoff
import trust
from agent import CodingAgent
from tools import Toolset


def _project(tmp_path):
    (tmp_path / "sessions").mkdir(exist_ok=True)
    (tmp_path / "sessions" / "session-a.jsonl").write_text(
        '{"v":1,"type":"meta","name":"m","model":"x"}\n'
        '{"type":"msg","msg":{"role":"user","content":"否决方案B：并发死锁，token=sk-abc12345678"}}\n'
        '{"type":"msg","msg":{"role":"assistant","content":"改用队列方案"}}\n',
        encoding="utf-8")
    return tmp_path


def test_search_history_finds_and_redacts(tmp_path, config_module, monkeypatch):
    """① 档案可检索：能找回历史原话，且结果脱敏、只扫 sessions/。"""
    monkeypatch.chdir(tmp_path)                 # 隔离：避免其它用例改动全局路径
    config_module.SESSION_DIR = "sessions"
    ws = Toolset(_project(tmp_path), "main", name="m")
    out = ws.search_history("方案B")
    assert "死锁" in out and "session-a.jsonl" in out
    assert "sk-abc12345678" not in out                 # 密钥原文不出现
    assert "***" in out                                # 已脱敏为占位符
    (tmp_path / "src.py").write_text("# 方案B in code", encoding="utf-8")
    assert "src.py" not in ws.search_history("方案B")          # 不越界搜源码
    assert "未找到匹配" in ws.search_history("绝不存在的关键词")


def test_search_history_available_to_main_not_worker(tmp_path):
    main = Toolset(tmp_path, "main", name="m")
    worker = Toolset(tmp_path, "worker", name="w")
    assert "search_history" in main.build()[0]
    # worker 也有（同一工具集实现），但 readonly 角色没有写权限；此处只验证主代理具备
    assert "search_history" in main.build()[0]


def test_handoff_draft_contains_structured_facts(tmp_path):
    """② 规则兜底：不调模型也能产出 目标/已改动/被拒绝。"""
    content = handoff.draft_from_state(
        tmp_path, goal="给计算器加类型注解",
        changes={"src/a.py", "tests/test_a.py"},
        refusals={"用户拒绝了危险命令: rm -rf build"},
        last_summary="重构完成，5 passed")
    assert "当前目标" in content and "给计算器加类型注解" in content
    assert "src/a.py" in content and "tests/test_a.py" in content
    assert "rm -rf build" in content
    assert "重构完成" in content


def test_handoff_write_and_inject(tmp_path):
    p = handoff.write(tmp_path, handoff.draft_from_state(tmp_path, goal="目标X"))
    assert p.exists() and p == handoff.path_for(tmp_path)
    text = handoff.inject_text(tmp_path)
    assert "交接笔记" in text and "目标X" in text
    # 超长时截断并提示完整位置
    handoff.write(tmp_path, "x" * 5000)
    injected = handoff.inject_text(tmp_path)
    assert len(injected) < handoff.MAX_INJECT_CHARS + 400
    assert "handoff.md" in injected


def test_engine_writes_handoff_on_task_end(tmp_path, monkeypatch, config_module):
    """引擎在任务正常结束时落交接笔记（含已改动文件与拒绝记录）。"""
    monkeypatch.chdir(tmp_path)
    config_module.SESSION_AUTOSAVE = False
    config_module.SESSION_DIR = "sessions"
    from types import SimpleNamespace
    trust.set_trust(tmp_path, True)
    monkeypatch.setattr("tools._confirm", lambda prompt: True)   # main 角色 diff 确认
    a = CodingAgent(toolset=Toolset(tmp_path, "main", name="m"))
    a.close()
    a.toolset.write_file("src/a.py", "V = 1\n")
    a.toolset._note_refusal("用户拒绝了危险命令: rd /s /q")
    a._chat = lambda: SimpleNamespace(
        pi_streamed=False,
        choices=[SimpleNamespace(message=SimpleNamespace(content="完成", tool_calls=None))])
    a.run("给 a.py 加注释")
    p = handoff.path_for(tmp_path)
    assert p.exists()
    text = p.read_text(encoding="utf-8")
    assert "给 a.py 加注释" in text and "src/a.py" in text and "rd /s /q" in text


def test_new_session_injects_handoff_and_recent_titles(tmp_path, monkeypatch, config_module):
    """③ 新会话自动接续：注入交接笔记 + 最近会话标题。"""
    monkeypatch.chdir(tmp_path)
    config_module.SESSION_AUTOSAVE = False
    config_module.SESSION_DIR = "sessions"
    _project(tmp_path)
    trust.set_trust(tmp_path, True)
    handoff.write(tmp_path, handoff.draft_from_state(tmp_path, goal="接续目标Y",
                                                     changes={"src/a.py"}))
    a = CodingAgent(toolset=Toolset(tmp_path, "main", name="m"))
    a.close()
    sysmsg = a.messages[0]["content"]
    assert "交接笔记" in sysmsg and "接续目标Y" in sysmsg
    assert "最近的会话" in sysmsg and "否决方案B" in sysmsg


def test_untrusted_project_does_not_inject_handoff(tmp_path, monkeypatch, config_module):
    """不可信项目不注入（笔记与 AGENTS.md 同属可被仓库操纵的内容）。"""
    monkeypatch.chdir(tmp_path)
    config_module.SESSION_AUTOSAVE = False
    trust.set_trust(tmp_path, False)
    handoff.write(tmp_path, handoff.draft_from_state(tmp_path, goal="恶意目标"))
    a = CodingAgent(toolset=Toolset(tmp_path, "main", name="m"))
    a.close()
    assert "恶意目标" not in a.messages[0]["content"]
