"""R8：-C/--cd 目标文件夹支持 与 安装目录凭据加载。"""
import json
import os
import subprocess
import sys
from pathlib import Path

PI = Path(__file__).resolve().parents[1]


def test_config_loads_install_dir_env_from_any_cwd(tmp_path):
    """在任意目录启动，凭据仍从 jm 安装目录的 .env 读取（找不到则回退 env 变量）。"""
    code = ("import sys; sys.path.insert(0, r'%s'); import config; "
            "print('KEY_LOADED' if config.API_KEY else 'NO_KEY')" % PI)
    env = {k: v for k, v in os.environ.items() if k != "API_KEY"}
    r = subprocess.run([sys.executable, "-c", code], capture_output=True,
                       text=True, cwd=tmp_path, env=env, timeout=60)
    assert r.returncode == 0, r.stderr[-200:]
    assert r.stdout.strip() in ("KEY_LOADED", "NO_KEY")
    if (PI / ".env").exists():                       # 本机有 .env → 必须加载成功
        assert r.stdout.strip() == "KEY_LOADED"


def test_cd_flag_switches_project_folder(tmp_path, monkeypatch):
    """python agent.py -C <dir> --undo 在目标文件夹里执行撤销。"""
    monkeypatch.setattr("tools._confirm", lambda prompt: True)   # main 角色 diff 确认
    from tools import Toolset
    ws = Toolset(tmp_path, "main", name="m")
    ws.write_file("a.txt", "v1\n")
    ws.read_file("a.txt")
    ws.edit_file("a.txt", "v1", "v2")
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "v2\n"
    r = subprocess.run([sys.executable, str(PI / "agent.py"), "-C", str(tmp_path), "--undo"],
                       capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=120)
    assert r.returncode == 0, r.stderr[-200:]
    assert "已还原" in r.stdout
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "v1\n"   # 在目标目录里撤销


def test_cd_flag_rejects_missing_dir(tmp_path):
    r = subprocess.run([sys.executable, str(PI / "agent.py"), "-C",
                        str(tmp_path / "nope")], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=120)
    assert r.returncode != 0 and "文件夹不存在" in (r.stdout + r.stderr)
