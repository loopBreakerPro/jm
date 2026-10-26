"""R64：diff 审查 + 回滚面板 + 文件感知。"""
import json
from pathlib import Path
import pytest
import config
import snapshot
import tools as _tmod
from tools import Toolset

def _ts(tmp_path, role="main"):
    config.CMD_MEM_LIMIT_MB = 0
    return Toolset(tmp_path, role, name="test")

def test_diff_review_skips_worker(tmp_path):
    """非 main 角色直接返回空（workers 已被 _guard_paths 拦截，走不到这里）。"""
    ts = _ts(tmp_path, role="worker")
    r = ts._diff_review(tmp_path / "x.py", "old", "new")
    assert r == ""

def test_diff_review_accepts_main(tmp_path, monkeypatch):
    ts = _ts(tmp_path, role="main")
    monkeypatch.setattr(_tmod, "_confirm", lambda prompt: True)
    r = ts._diff_review(tmp_path / "x.py", "", "print(1)\n")
    assert r == ""

def test_diff_review_rejects_when_user_says_no(tmp_path, monkeypatch):
    ts = _ts(tmp_path, role="main")
    monkeypatch.setattr(_tmod, "_confirm", lambda prompt: False)
    r = ts._diff_review(tmp_path / "x.py", "old", "new")
    assert "拒绝" in r

def test_undo_gui_wired():
    import app as A
    assert "showUndo" in A.HTML and "undoSnap" in A.HTML
    assert "closeUndo" in A.HTML
    assert 'id="undo"' in A.HTML
    assert "list_snapshots" in A.HTML
    assert "restore_snapshot" in A.HTML

def test_diff_review_in_code():
    src = open(_tmod.__file__, encoding="utf-8").read()
    assert "_diff_review" in src

def test_edit_event_line(tmp_path, monkeypatch, capsys):
    """GUI 协议行：每次成功写/改后输出 @@PI-EDIT@@ 事件（紧凑编辑列表的数据源）。"""
    monkeypatch.setattr(_tmod, "_confirm", lambda prompt: True)
    ts = _ts(tmp_path)
    ts.write_file("a.py", "v1\n")                     # 新建：+1
    out = capsys.readouterr().out
    assert config.EDIT_SENTINEL in out and '"added": 1' in out
    ts.edit_file("a.py", "v1", "v2\nv3")              # 修改：+2 -1
    out = capsys.readouterr().out
    line = [l for l in out.splitlines() if config.EDIT_SENTINEL in l][0]
    ev = json.loads(line.split(config.EDIT_SENTINEL, 1)[1])
    assert ev == {"file": "a.py", "added": 2, "deleted": 1}

def test_mtime_conflict_hints(tmp_path):
    ts = _ts(tmp_path)
    p = tmp_path / "a.py"
    p.write_text("v1\n", encoding="utf-8")
    ts._seen[p] = p.stat().st_mtime_ns - 1
    p.write_text("v1\nv2\nv3\n", encoding="utf-8")
    r = ts._mtime_conflict(p)
    assert "已被外部修改" in r


def test_edit_file_diff_review_main(tmp_path, monkeypatch):
    """edit_file 在主代理角色下触发 diff 审查。"""
    ts = _ts(tmp_path, role="main")
    monkeypatch.setattr(_tmod, "_confirm", lambda prompt: True)
    p = tmp_path / "e.py"
    p.write_text("x=1\ny=2\n", encoding="utf-8")
    ts._seen[p] = p.stat().st_mtime_ns
    result = ts.edit_file("e.py", "x=1", "x=9")
    assert "已替换" in result or "替换" in result
    assert (tmp_path / "e.py").read_text(encoding="utf-8") == "x=9\ny=2\n"


def test_tool_copy_button_wired():
    import app as A
    assert "复制" in A.HTML and "clipboard" in A.HTML