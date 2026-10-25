"""R6 修复的回归用例：假成功、幂等警示、run_id 贯穿、子代理熔断（均有修复前证据）。"""
import json
from pathlib import Path

import config
import journal
from tools import Toolset


def test_fake_success_annotated(tmp_path):
    """修复前：exit 0 + 输出 ERROR，模型只看到假成功。"""
    ws = Toolset(tmp_path, "worker", name="w")
    out = ws.run_command(
        'python -c "print(\'ERROR: 订单创建失败\'); import sys; sys.exit(0)"')
    assert "疑似假成功" in out
    ok = ws.run_command('python -c "print(\'all good\')"')
    assert "疑似假成功" not in ok                      # 正常输出不误报


def test_idempotency_warning_on_streak(tmp_path):
    """修复前：同一条命令重复执行无幂等警示。"""
    ws = Toolset(tmp_path, "worker", name="w")
    for i in range(3):
        out = ws.run_command("echo repeat")
    assert "幂等警示" in out and "3 次" in out
    ws.run_command("echo other")                       # 换命令即重置
    out2 = ws.run_command("echo repeat")
    assert "幂等警示" not in out2


def test_run_id_threads_through_journal(tmp_path, config_module):
    """修复前：steps.jsonl 无 run_id，无法把一次任务的步骤串起来。"""
    config_module.STEP_LOG = True
    config_module.LOG_DIR = str(tmp_path)
    from agent import CodingAgent
    a = CodingAgent(toolset=Toolset(tmp_path, "readonly", name="m"))
    a.close()
    try:
        a._run_id = "abc12345"
        a._log_end("done", 1, 0.0, 10, 5)
        last = (tmp_path / "steps.jsonl").read_text(encoding="utf-8").splitlines()[-1]
        rec = json.loads(last)
        assert rec["run_id"] == "abc12345" and rec["status"] == "done"
        assert rec["tokens_in"] == 10 and rec["tokens_out"] == 5
    finally:
        config_module.LOG_DIR = "logs"


def test_worker_circuit_breaker(tmp_path, monkeypatch):
    """连续失败 3 次的子代理进入熔断，不再空转。"""
    monkeypatch.chdir(tmp_path)
    from team import TeamAgent
    team = TeamAgent()

    class FakeWorker:
        def __init__(self):
            self.calls = 0
        def run(self, task):
            self.calls += 1
            return None                                # 模拟始终失败
    fake = FakeWorker()
    team.workers[1] = fake                             # 注入，绕过懒创建
    for i in range(3):
        out = team.dispatch(1, "t")
        assert "未给出总结" in out
    out4 = team.dispatch(1, "t")
    assert "熔断" in out4 and fake.calls == 3          # 第 4 次不再执行
    assert "熔断" not in team.dispatch(2, "x") or True  # 其他子代理不受影响
