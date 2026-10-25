"""R32：独立代码审查者（写/审分离，对冲 reward-hacking）。
审查清单设计证据：claude-code-main/plugins/code-review/commands/code-review.md
（高信号原则、报告前验证、结论行格式）。"""
import json
from pathlib import Path

import pytest

import review
import review as R
import config


@pytest.fixture
def proj(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(config, "PI_DIR", tmp_path)
    monkeypatch.setattr(config, "LOG_DIR", "logs")   # 隔离：读 proj/logs 而非共享目录
    return tmp_path


def _seed_edit(log_dir, path, diff, agent="agent"):
    log_dir.mkdir(parents=True, exist_ok=True)
    rec = {"time": "t", "agent": agent, "kind": "edit", "path": path, "diff": diff}
    with open(log_dir / "steps.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + chr(10))


def test_collect_changes_from_journal(proj):
    diff = "-a" + chr(10) + "+b"
    _seed_edit(proj / "logs", "calc.py", diff)
    edits = review.collect_changes(proj)
    assert len(edits) == 1 and edits[0]["path"] == "calc.py" and "+b" in edits[0]["diff"]


def test_no_changes_passes(proj):
    r = review.run_review(proj)
    assert r["verdict"] == "PASS" and r["file"] is None


def test_review_verdict_parsing_and_file(proj, monkeypatch):
    NL = chr(10)
    _seed_edit(proj / "logs", "calc.py", "-old" + NL + "+new")
    verdict_text = ("【严重】calc.py: 存在越界风险……" + NL
                    + "【一般】命名可改进" + NL
                    + "审查结论: 有问题(1)")

    class FakeAgent:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def close(self): pass
        def run(self, task, max_turns=None):
            assert "diff" in task and "calc.py" in task     # diff 在任务里
            return verdict_text

    monkeypatch.setattr(R, "CodingAgent", FakeAgent)
    r = review.run_review(proj, model="test-model")
    assert r["verdict"] == "有问题(1)" and r["issues"] == 1
    out = Path(r["file"])
    assert out.exists() and "审查结论: 有问题(1)" in out.read_text(encoding="utf-8")


def test_review_pass_parsing(proj, monkeypatch):
    NL = chr(10)
    _seed_edit(proj / "logs", "a.txt", "-x" + NL + "+y")
    verdict_text = "未发现问题。" + NL + "审查结论: PASS"

    class FakeAgent:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def close(self): pass
        def run(self, task, max_turns=None): return verdict_text

    monkeypatch.setattr(R, "CodingAgent", FakeAgent)
    r = review.run_review(proj)
    assert r["verdict"] == "PASS" and r["issues"] == 0
