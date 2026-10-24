"""多智能体：编号校验、并行分配校验、integrate、懒创建、忙碌检查、状态持久化。"""
import json
import shutil

import pytest

from team import TeamAgent


@pytest.fixture
def team(config_module, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    return TeamAgent()


def test_worker_id_validation(team):
    for bad in (0, 7, "abc"):
        with pytest.raises(ValueError):
            team.dispatch(bad, "x")


def test_busy_check(team):
    team._busy.add(1)
    assert "正在忙" in team.dispatch(1, "任何任务")


def test_lazy_creation(team, tmp_path):
    assert team.workers == {}
    team._get_worker(3)
    assert 3 in team.workers and (tmp_path / "workspace" / "worker-3").is_dir()
    assert len(team.workers) == 1


def test_dispatch_parallel_validation(team):
    for bad in ("不是json", "[]", '{"worker":1}',
                '[{"worker":1,"task":"a"},{"worker":1,"task":"b"}]',
                '[{"worker":2,"task":""}]'):
        with pytest.raises(ValueError):
            team.dispatch_parallel(bad)


def test_integrate(team, tmp_path):
    from tools import Toolset
    w2 = Toolset(tmp_path / "workspace" / "worker-2", "worker", name="w2")
    w2.write_file("report.md", "# 成果")
    w2.write_file("src/util.py", "def add(a, b): return a + b\n")
    assert "集成到" in team.integrate(2, "report.md", "out/report.md")
    assert (tmp_path / "out" / "report.md").read_text(encoding="utf-8") == "# 成果"
    assert "集成到" in team.integrate(2, "src", "out/src")
    assert (tmp_path / "out" / "src" / "util.py").is_file()
    for src_bad, dest_bad in (("../worker-1/x", "y"), ("report.md", "../escape.md")):
        with pytest.raises(PermissionError):
            team.integrate(2, src_bad, dest_bad)
    with pytest.raises(FileNotFoundError):
        team.integrate(2, "不存在.md", "x")


def test_state_save_and_resume(team, tmp_path, config_module):
    config_module.SESSION_AUTOSAVE = True
    config_module.SESSION_DIR = str(tmp_path / "sessions")   # 隔离：不受其他用例污染
    team._get_coordinator()
    team._get_worker(1)
    team._save_state()
    state_file = tmp_path / "sessions" / "team-state.json"
    assert state_file.exists()
    team2 = TeamAgent.resume(state_file)
    assert team2._get_coordinator().messages == team._get_coordinator().messages
    assert team2._get_worker(1).messages == team._get_worker(1).messages
    config_module.SESSION_AUTOSAVE = False
