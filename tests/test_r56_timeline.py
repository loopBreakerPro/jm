"""R56：执行轨迹（时间线）数据面。

  · 引擎每轮记录 turn 事件：耗时、输入/输出 token、缓存命中、工具数；
  · GUI「轨迹」按钮读取 steps.jsonl，按最近一次任务分组展示耗时条；
  · blocked 也要在轨迹里留痕（停止原因可见）。
"""
import json
from pathlib import Path
from types import SimpleNamespace

import config
import journal
import trust
from agent import CodingAgent
from tools import Toolset


def _usage(prompt=100, completion=20, cached=60):
    return SimpleNamespace(prompt_tokens=prompt, completion_tokens=completion,
                           prompt_cache_hit_tokens=cached)


def _agent(tmp_path, monkeypatch, config_module):
    monkeypatch.chdir(tmp_path)
    config_module.SESSION_AUTOSAVE = False
    config_module.STEP_LOG = True
    config_module.LOG_DIR = "logs"
    trust.set_trust(tmp_path, True)
    a = CodingAgent(toolset=Toolset(tmp_path, "main", name="m"))
    a.close()
    return a


def _logs(tmp_path):
    f = Path(tmp_path) / "logs" / "steps.jsonl"
    out = []
    if f.exists():
        for line in f.read_text(encoding="utf-8").splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
    return out


def test_run_logs_turn_with_tokens(tmp_path, monkeypatch, config_module):
    a = _agent(tmp_path, monkeypatch, config_module)
    a._chat = lambda: SimpleNamespace(
        pi_streamed=True, usage=_usage(),
        choices=[SimpleNamespace(message=SimpleNamespace(content="完成", tool_calls=None))])
    a.run("x", max_turns=2)
    turns = [r for r in _logs(tmp_path) if r.get("kind") == "turn"]
    assert len(turns) == 1
    t = turns[0]
    assert t["prompt_tokens"] == 100 and t["completion_tokens"] == 20
    assert t["cached_tokens"] == 60 and t["tool_calls"] == 0
    assert isinstance(t["ms"], int) and t["run_id"]


def test_cached_tokens_supports_openai_shape():
    u = SimpleNamespace(prompt_tokens=10, completion_tokens=2,
                        prompt_tokens_details=SimpleNamespace(cached_tokens=7))
    assert CodingAgent._cached_tokens(u) == 7
    assert CodingAgent._cached_tokens(None) == 0
    assert CodingAgent._cached_tokens(SimpleNamespace()) == 0


def test_blocked_run_leaves_trace(tmp_path, monkeypatch, config_module):
    import plan as PLAN
    a = _agent(tmp_path, monkeypatch, config_module)
    PLAN.update(tmp_path, [{"step": "部署", "status": "blocked", "reason": "缺密钥"}])
    a.attach_plan()
    a._chat = lambda: (_ for _ in ()).throw(AssertionError("不应调用模型"))
    a.run("执行计划", max_turns=3)
    assert any(r.get("kind") == "plan_blocked" and r.get("reason") == "缺密钥"
               for r in _logs(tmp_path))


def test_run_timeline_api_parses_events(tmp_path):
    from app import Api
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    recs = [
        {"kind": "turn", "time": "2026-10-25T10:00:00", "agent": "m", "ms": 1200,
         "prompt_tokens": 5000, "completion_tokens": 300, "cached_tokens": 4000,
         "tool_calls": 2, "run_id": "r1"},
        {"kind": "tool", "time": "2026-10-25T10:00:02", "agent": "m", "tool": "read_file",
         "ms": 15, "ok": True, "out_chars": 120, "run_id": "r1"},
        {"kind": "tool", "time": "2026-10-25T10:00:03", "agent": "m", "tool": "run_command",
         "ms": 2400, "ok": False, "out_chars": 40, "run_id": "r1"},
        {"kind": "run_end", "time": "2026-10-25T10:00:06", "agent": "m", "status": "done",
         "turns": 3, "wall_ms": 6000, "tokens_in": 6000, "tokens_out": 500,
         "run_id": "r1"},
    ]
    (log_dir / "steps.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in recs) + "\n",
        encoding="utf-8")
    api = Api()
    api.workdir = tmp_path
    rows = api.run_timeline()
    assert [r["kind"] for r in rows] == ["turn", "tool", "tool", "run_end"]
    assert rows[0]["tokens_in"] == 5000 and rows[0]["cached"] == 4000
    assert rows[2]["ok"] is False and rows[3]["status"] == "done"


def test_timeline_ui_wired():
    import app as A
    assert "function showTimeline(" in A.HTML
    assert "function closeTimeline(" in A.HTML
    assert "pywebview.api.run_timeline" in A.HTML
    assert 'id="tl"' in A.HTML and 'id="tllist"' in A.HTML
