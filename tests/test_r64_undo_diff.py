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
    """非 main 角色直接返回 (空, 新内容)。"""
    ts = _ts(tmp_path, role="worker")
    r = ts._diff_review(tmp_path / "x.py", "old", "new")
    assert r == ("", "new")

def test_diff_review_accepts_main(tmp_path, monkeypatch):
    ts = _ts(tmp_path, role="main")
    monkeypatch.setattr(_tmod, "_confirm", lambda prompt: True)
    r = ts._diff_review(tmp_path / "x.py", "", "print(1)\n")
    assert r == ("", "print(1)\n")

def test_diff_review_rejects_when_user_says_no(tmp_path, monkeypatch):
    ts = _ts(tmp_path, role="main")
    monkeypatch.setattr(_tmod, "_confirm", lambda prompt: False)
    r = ts._diff_review(tmp_path / "x.py", "old", "new")
    assert "拒绝" in r[0]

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


def test_confirm_non_tty_prints_yn_marker(monkeypatch):
    """非 TTY（GUI）下 _confirm 必须打印含 [y/N] 的提示行——GUI 审批横幅靠
    输出里的 [y/N] 文本触发，若置空 prompt 则横幅永不亮、引擎静默阻塞。"""
    import stdin_broker as sb
    captured = {}

    class _FakeBroker:
        def ask(self, prompt):
            captured["prompt"] = prompt
            return True

    monkeypatch.setattr(sb, "active", lambda: True)
    monkeypatch.setattr(sb, "get", lambda: _FakeBroker())
    monkeypatch.setattr(_tmod, "_is_tty", lambda: False)

    r = _tmod._confirm("⚠ 危险命令，确认执行？[y/N] rm -rf x\n> ")
    assert r is True
    assert "[y/N]" in captured["prompt"]          # 关键：保留 [y/N] 供 GUI 检测
    assert captured["prompt"].endswith("\n")
    assert ">" not in captured["prompt"]          # 不打印输入提示符


def test_cap_hunks_truncates():
    """_cap_hunks 只用于展示：超出预算的 body 丢弃，保留 hunk 结构；预算充足不截。"""
    hunks = [
        {"header": "@@ h1", "body": [" a", " b", " c"]},
        {"header": "@@ h2", "body": [" d", " e", " f"]},
        {"header": "@@ h3", "body": [" g", " h"]},
    ]
    capped = _tmod._cap_hunks(hunks, max_lines=5)
    assert len(capped) == 2                        # h3 被整体丢弃
    assert capped[0]["body"] == [" a", " b", " c"]
    assert capped[1]["body"] == [" d", " e"]       # h2 截到前 2 行
    assert _tmod._cap_hunks(hunks, max_lines=100) == hunks


def test_ask_hunks_non_tty_falls_back_to_confirm(tmp_path, monkeypatch):
    """非 TTY（GUI）下多 hunk 审批退化为整体确认：_confirm 真→all，假→None。"""
    ts = _ts(tmp_path, role="main")
    monkeypatch.setattr(_tmod, "_is_tty", lambda: False)
    monkeypatch.setattr(_tmod, "_confirm", lambda prompt: True)
    assert ts._ask_hunks(tmp_path / "x.py", "+2/-2", 2) == "all"
    monkeypatch.setattr(_tmod, "_confirm", lambda prompt: False)
    assert ts._ask_hunks(tmp_path / "x.py", "+2/-2", 2) is None


def test_wildcard_delete_backs_up(tmp_path, config_module):
    """通配符删除（del *.py）必须 glob 展开后逐实体备份——此前 Path 不展开
    *?[，shell 展开删除后零快照、--undo 救不回。"""
    config_module.SNAPSHOT_ENABLE = True
    ts = _ts(tmp_path)
    (tmp_path / "a.py").write_text("x=1\n", encoding="utf-8")
    (tmp_path / "b.py").write_text("y=2\n", encoding="utf-8")
    assert ts._backup_delete_targets("del *.py") is None
    # 模拟 shell 通配符删除
    (tmp_path / "a.py").unlink()
    (tmp_path / "b.py").unlink()
    assert not (tmp_path / "a.py").exists()
    snapshot.restore(tmp_path, 2)                       # 撤销 2 次删除
    assert (tmp_path / "a.py").read_text(encoding="utf-8") == "x=1\n"
    assert (tmp_path / "b.py").read_text(encoding="utf-8") == "y=2\n"