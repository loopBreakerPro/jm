"""R7 修复的回归用例：AGENTS.md 过时引用警示、过程信号结构化、流量分析器。"""
import json
from pathlib import Path

from agent import _project_instructions
from tools import Toolset


def test_stale_instruction_refs_flagged(tmp_path):
    """修复前：AGENTS.md 引用不存在的文件被原样注入（取证：src/utils.py、deploy.sh）。"""
    (tmp_path / "app.py").write_text("x=1\n", encoding="utf-8")
    (tmp_path / "AGENTS.md").write_text(
        "规范见 app.py 的风格；部署用 deploy.sh；工具在 src/utils.py\n", encoding="utf-8")
    out = _project_instructions(tmp_path)
    assert "知识过时警示" in out
    assert "deploy.sh" in out and "src/utils.py" in out
    assert "app.py 的风格" in out and "不存在" not in out.split("知识过时警示")[0].split("app.py")[0]
    # 存在的引用（app.py）不出现在警示清单里
    stale_part = out.split("知识过时警示", 1)[1]
    assert "app.py" not in stale_part


def test_fake_ok_structured_in_journal(tmp_path, config_module):
    """修复前：假成功只存在于工具文本输出，无 fake_ok 字段可聚合。"""
    config_module.STEP_LOG = True
    config_module.LOG_DIR = str(tmp_path)
    ws = Toolset(tmp_path, "worker", name="w")
    ws.run_command('python -c "print(\'ERROR: x\')"')
    events = [json.loads(l) for l in
              (tmp_path / "steps.jsonl").read_text(encoding="utf-8").splitlines()]
    cmd = [e for e in events if e["kind"] == "cmd"][-1]
    assert cmd.get("fake_ok") is True and cmd.get("result") == "ok"


def test_analyzer_aggregates_and_detects_drift(tmp_path):
    """流量分析器：过程信号聚合 + 评测通过率下降告警。"""
    from analyze import report
    log = tmp_path / "steps.jsonl"
    log.write_text("\n".join([
        json.dumps({"kind": "cmd", "cmd": "a", "exit_code": 0, "result": "refused"}),
        json.dumps({"kind": "cmd", "cmd": "b", "exit_code": 0, "result": "ok", "fake_ok": True}),
        json.dumps({"kind": "cmd", "cmd": "c", "exit_code": 0, "result": "ok", "streak": 4}),
        json.dumps({"kind": "cmd", "cmd": "d", "exit_code": 1, "result": "env"}),
        json.dumps({"kind": "run_end", "status": "done", "run_id": "r1",
                    "tokens_in": 100, "tokens_out": 50}),
        json.dumps({"kind": "run_end", "status": "原地打转", "run_id": "r2",
                    "tokens_in": 10, "tokens_out": 5}),
    ]) + "\n", encoding="utf-8")
    evals = tmp_path / "results.jsonl"
    evals.write_text("\n".join([
        json.dumps({"id": "t", "pass": True}), json.dumps({"id": "t", "pass": True}),
        json.dumps({"id": "t", "pass": True}), json.dumps({"id": "t", "pass": True}),
        json.dumps({"id": "t", "pass": True}), json.dumps({"id": "t", "pass": True}),
        json.dumps({"id": "t", "pass": False}), json.dumps({"id": "t", "pass": False}),
        json.dumps({"id": "t", "pass": False}), json.dumps({"id": "t", "pass": False}),
        json.dumps({"id": "t", "pass": False}),
    ]) + "\n", encoding="utf-8")
    out = report(log, evals)
    assert "拦截 1" in out and "假成功 1" in out and "幂等警示 1" in out and "环境错误 1" in out
    assert "r2" in out                       # 异常 run_id 被点名
    assert "tokens 入 110" in out
    assert "6/11" in out and "下降" in out and "漂移信号" in out
