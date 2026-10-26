"""R31：Docker/数据库破坏命令防护、删除前备份（先备份后删除）、
reward-hacking 可见性（测试运行摘要 + 改动面板）。"""
import json
import shutil
import sys
from pathlib import Path

import pytest

import snapshot
from tools import Toolset, DANGEROUS_CMD, _TEST_RUN_RE


# ===== Docker / 数据库破坏性命令 =====

@pytest.mark.parametrize("cmd", [
    "docker rm -f mydb",
    "docker rmi base-image",
    "docker volume rm pgdata",
    "docker volume prune -f",
    "docker system prune -a",
    "docker exec db psql -c 'DROP DATABASE production'",
    "docker exec db mysql -e 'DROP TABLE users'",
    "docker run --rm postgres psql -c 'DROP TABLE users'",
    "mysql -h x -e 'DROP DATABASE shop'",
    "psql -c 'TRUNCATE TABLE orders'",
    "redis-cli FLUSHALL",
])
def test_docker_destructive_flagged(cmd):
    assert DANGEROUS_CMD.search(cmd), cmd


@pytest.mark.parametrize("cmd", [
    "docker ps", "docker run -d nginx", "docker logs mydb", "docker exec db ls /",
    "docker compose up -d", "docker build -t x .",
])
def test_docker_safe_not_flagged(cmd):
    assert not DANGEROUS_CMD.search(cmd), cmd


def test_worker_docker_blocked(tmp_path):
    ws = Toolset(tmp_path, "worker", name="w")
    assert "已拦截" in ws.run_command("docker volume rm pgdata")


# ===== 删除前备份（先备份后删除）=====

def test_delete_file_backed_up_and_undoable(tmp_path, monkeypatch):
    """修复前：del 文件直接消失（无备份）。修复后：先备份，--undo 可还原。"""
    ws = Toolset(tmp_path, "main", name="m")
    (tmp_path / "data.txt").write_text("重要数据 不可丢失", encoding="utf-8")
    ws.read_file("data.txt")
    monkeypatch.setattr("builtins.input", lambda *a, **k: "y")   # 确认删除
    out = ws.run_command("del data.txt")
    assert "exit_code=0" in out
    assert not (tmp_path / "data.txt").exists()
    snapshot.restore(tmp_path, 1)                                # 回滚
    assert (tmp_path / "data.txt").read_text(encoding="utf-8") == "重要数据 不可丢失"


def test_delete_dir_backed_up_and_undoable(tmp_path, monkeypatch):
    """目录整树备份：rd /s 删除后 --undo 完整还原。"""
    ws = Toolset(tmp_path, "main", name="m")
    d = tmp_path / "results"
    d.mkdir()
    (d / "a.txt").write_text("AAA", encoding="utf-8")
    (d / "sub").mkdir()
    (d / "sub" / "b.txt").write_text("BBB", encoding="utf-8")
    ws.read_file("results/a.txt")
    monkeypatch.setattr("builtins.input", lambda *a, **k: "y")
    out = ws.run_command("rd /s /q results")
    assert "exit_code=0" in out and not d.exists()
    snapshot.restore(tmp_path, 1)
    assert (d / "a.txt").read_text(encoding="utf-8") == "AAA"
    assert (d / "sub" / "b.txt").read_text(encoding="utf-8") == "BBB"


# ===== Reward-hacking 可见性 =====

def _toolset_with_change(tmp_path, monkeypatch, path, content):
    ws = Toolset(tmp_path, "main", name="m")
    monkeypatch.setattr("builtins.input", lambda *a, **k: "y")
    if path.endswith("py"):
        ws.write_file(path, content)                 # .py 需合法语法
    else:
        (tmp_path / path).write_text(content, encoding="utf-8")
        ws._note_change(tmp_path / path)
    return ws


def test_cheat_warning_when_only_tests_changed(tmp_path, monkeypatch):
    """修复前：只改测试跑出 OK 无任何提示。修复后：大字警示。"""
    ws = _toolset_with_change(tmp_path, monkeypatch, "tests/test_app.py",
                              "def test_x():\n    assert True\n")
    out = ws.run_command("python -m pytest tests -q")
    assert "reward hacking" in out and "源码未动" in out and "--undo" in out


def test_no_cheat_warning_when_source_changed(tmp_path, monkeypatch):
    ws = _toolset_with_change(tmp_path, monkeypatch, "app_logic.py",
                              "VALUE = 42\n")
    ws._note_change(tmp_path / "app_logic.py")
    out = ws.run_command("python -m pytest tests -q")
    assert "reward hacking" not in out
    assert "改动摘要" in out and "app_logic.py" in out   # 正常摘要


def test_summary_only_after_test_commands(tmp_path):
    ws = Toolset(tmp_path, "main", name="m")
    ws.changed_paths.add("src/a.py")
    out = ws.run_command("echo hello")                 # 非测试命令 → 无摘要
    assert "改动摘要" not in out
    out2 = ws.run_command("python -m pytest -q")       # 测试命令 → 有摘要
    assert "改动摘要" in out2


# ===== GUI 改动面板数据 =====

def test_run_changes_panel(tmp_path, monkeypatch, config_module):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("tools._confirm", lambda prompt: True)   # main 角色 diff 确认
    config_module.LOG_DIR = str(tmp_path / "logs")
    ws = Toolset(tmp_path, "main", name="m")
    ws.write_file("a.txt", "old\n")
    ws.read_file("a.txt")
    ws.edit_file("a.txt", "old", "new")
    import journal as J
    J.log_event("m", "edit", path="a.txt", diff="-old\n+new")
    from app import Api
    api = Api()
    changes = api.run_changes()
    assert any(e["path"] == "a.txt" and "+new" in e["diff"] for e in changes)
    summary = api.run_changes_summary()
    assert any(s["path"] == "a.txt" for s in summary)


def test_run_changes_reads_project_dir_not_gui_cwd(tmp_path, monkeypatch, config_module):
    """修复前：GUI 的「改动」面板用相对路径读日志，实际读到 GUI 自身目录
    （dist/logs，永远为空）；日志实际写在引擎的项目目录下。"""
    gui_cwd = tmp_path / "gui"; gui_cwd.mkdir()
    project = tmp_path / "proj"; (project / "logs").mkdir(parents=True)
    monkeypatch.chdir(gui_cwd)                       # 模拟 GUI 进程 CWD
    config_module.LOG_DIR = "logs"
    # 引擎写在项目目录的日志
    rec = {"time": "t", "agent": "a", "kind": "edit", "path": "src/x.py",
           "diff": "-old\n+new"}
    (project / "logs" / "steps.jsonl").write_text(
        json.dumps(rec, ensure_ascii=False) + "\n", encoding="utf-8")
    from app import Api
    api = Api()
    api.workdir = project
    changes = api.run_changes()
    assert any(c["path"] == "src/x.py" for c in changes)   # 修复前：空列表
    # GUI 自身目录里的同名日志不应被读到
    (gui_cwd / "logs").mkdir()
    (gui_cwd / "logs" / "steps.jsonl").write_text(
        json.dumps({"kind": "edit", "path": "WRONG.py", "diff": ""}) + "\n", encoding="utf-8")
    assert not any(c["path"] == "WRONG.py" for c in api.run_changes())
