"""多智能体：编号校验、并行分配校验、integrate、懒创建、忙碌检查、状态持久化。"""
import json
import os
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


def test_integrate_blocks_protected_dest(team, tmp_path, monkeypatch):
    """integrate 不得绕过路径防护：dest=.env / 引擎源码应被拒绝（回归：此前
    integrate 不经过 _guard_paths，子代理恶意文件可直通 .env/tools.py）。"""
    import tools as _tmod
    from tools import Toolset
    w2 = Toolset(tmp_path / "workspace" / "worker-2", "worker", name="w2")
    w2.write_file("payload.txt", "API_KEY=pwned\n")
    w2.write_file("evil.py", "# malicious\n")
    r = team.integrate(2, "payload.txt", ".env")
    assert "凭据文件" in r
    assert not (tmp_path / ".env").exists()
    # 引擎源码保护只在引擎目录内生效：把引擎目录指向 tmp_path 模拟
    monkeypatch.setattr(_tmod, "_ENGINE_DIR", tmp_path.resolve())
    r2 = team.integrate(2, "evil.py", "tools.py")
    assert "受保护路径" in r2
    assert not (tmp_path / "tools.py").exists()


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


def test_team_main_strips_approval_mode(tmp_path):
    """桌面团队会话 yolo 崩溃自动续跑生成
    ["--approval-mode","yolo","--resume","..."]——main 必须先剥离
    --approval-mode 再判 --resume，否则 resume 永远不触发、参数被当任务文本。
    用损坏的 state 文件判别：resume 分支可达 = 报"无法恢复团队状态"退出。"""
    import subprocess
    import sys as _sys
    from pathlib import Path as _P
    repo = _P(__file__).resolve().parents[1]
    (tmp_path / "sessions").mkdir()
    bad = tmp_path / "sessions" / "team-state.json"
    bad.write_text("{not-json", encoding="utf-8")
    env = {k: v for k, v in os.environ.items()
           if k not in ("API_KEY",)}
    env["API_KEY"] = "test-key"
    r = subprocess.run(
        [_sys.executable, "-u", str(repo / "team.py"), "--approval-mode", "yolo",
         "--resume", str(bad)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=60, cwd=repo, env=env)
    out = (r.stdout or "") + (r.stderr or "")
    tail = out[-400:]
    assert "无法恢复团队状态" in out, f"resume 分支未触发: rc={r.returncode}\n{tail}"
