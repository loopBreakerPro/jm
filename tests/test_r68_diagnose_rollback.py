"""R68：静态诊断（diagnose）与测试失败自动回滚。"""
from pathlib import Path
import pytest
import config
import diagnose
import snapshot
import tools as _tmod
from tools import Toolset


def _ts(tmp_path, role="main"):
    config.CMD_MEM_LIMIT_MB = 0
    return Toolset(tmp_path, role, name="test")


def test_diagnose_undefined_name(tmp_path):
    (tmp_path / "a.py").write_text(
        "def f():\n    return undefined_var\n", encoding="utf-8")
    out = diagnose.diagnose_python(tmp_path, "a.py")
    assert "undefined_var" in out


def test_diagnose_attr_typo(tmp_path):
    (tmp_path / "b.py").write_text(
        "class X:\n    def __init__(self):\n        self.name = 'a'\n"
        "    def f(self):\n        return self.nmae\n", encoding="utf-8")
    out = diagnose.diagnose_python(tmp_path, "b.py")
    assert "nmae" in out and "name" in out


def test_diagnose_clean_file_no_findings(tmp_path):
    (tmp_path / "c.py").write_text(
        "import os\n\ndef f(x):\n    return os.path.join('a', x)\n",
        encoding="utf-8")
    assert diagnose.diagnose_python(tmp_path, "c.py") == ""


def test_diagnose_missing_import_stdlib(tmp_path):
    """用了 os 但忘了 import——高频 NameError，必须报出来（不能因名字常见而豁免）。"""
    (tmp_path / "a.py").write_text(
        "def f():\n    return os.path.join('a', 'b')\n", encoding="utf-8")
    out = diagnose.diagnose_python(tmp_path, "a.py")
    assert "os" in out


def test_diagnose_missing_import_thirdparty_alias(tmp_path):
    """用了 np 但忘了 import numpy as np——第三方别名也必须报。"""
    (tmp_path / "b.py").write_text(
        "def f():\n    return np.array([1])\n", encoding="utf-8")
    assert "np" in diagnose.diagnose_python(tmp_path, "b.py")


def test_diagnose_correct_import_no_false_positive(tmp_path):
    """正确 import numpy as np 后使用——不得误报。"""
    (tmp_path / "c.py").write_text(
        "import numpy as np\n\ndef f():\n    return np.array([1])\n", encoding="utf-8")
    assert diagnose.diagnose_python(tmp_path, "c.py") == ""


def test_diagnose_star_import_skips(tmp_path):
    """from x import * 场景名字可能全部来自星号导入，应跳过未定义检测（防误报）。"""
    (tmp_path / "d.py").write_text(
        "from settings import *\n\ndef f():\n    return BASE_URL\n", encoding="utf-8")
    assert diagnose.diagnose_python(tmp_path, "d.py") == ""


def test_diagnose_except_as_binding_not_false_positive(tmp_path):
    """except ... as e 块内 str(e)/print(e) 是合法绑定，不得误报未定义。"""
    (tmp_path / "e.py").write_text(
        "def f():\n    try:\n        x = 1 / 0\n"
        "    except Exception as e:\n        return str(e)\n", encoding="utf-8")
    assert diagnose.diagnose_python(tmp_path, "e.py") == ""


def test_diagnose_nested_except_binding(tmp_path):
    """嵌套 except（内层 e2 赋给外层 e）不得误报 e2 未定义。"""
    (tmp_path / "f.py").write_text(
        "def run(self):\n    try:\n        self._chat()\n"
        "    except Exception as e:\n        try:\n            self._chat()\n"
        "        except Exception as e2:\n            e = e2\n", encoding="utf-8")
    assert diagnose.diagnose_python(tmp_path, "f.py") == ""


def test_diagnose_skips_non_py(tmp_path):
    (tmp_path / "d.txt").write_text("hello", encoding="utf-8")
    assert diagnose.diagnose_after_edit(tmp_path, "d.txt") == ""


def test_split_hunks():
    diff = [
        "--- a/x.py", "+++ b/x.py",
        "@@ -1,2 +1,2 @@", " a", "-b", "+c",
        "@@ -4,2 +4,2 @@", " d", "-e", "+f",
    ]
    hunks = _tmod.split_hunks(diff)
    assert len(hunks) == 2
    assert hunks[0]["header"].startswith("@@")
    assert "-b" in hunks[0]["body"] and "+c" in hunks[0]["body"]


def _two_hunk_diff():
    """构造两个真实 hunk：20 行改第 2 行和第 15 行（间隔 > context 3）。"""
    import difflib
    old = [f"line{i}" for i in range(20)]
    new = old.copy()
    new[2] = "LINE2_CHANGED"
    new[15] = "LINE15_CHANGED"
    diff = list(difflib.unified_diff(old, new, fromfile="a/x", tofile="b/x",
                                     lineterm=""))
    hunks = _tmod.split_hunks(diff)
    assert len(hunks) == 2
    return "\n".join(old), "\n".join(new), hunks


def test_apply_hunks_select_subset():
    old_text, new_text, hunks = _two_hunk_diff()
    full = _tmod.apply_hunks(old_text, new_text, hunks, "all")
    assert full == new_text
    # 只选第 1 块：line2 改、line15 恢复
    partial = _tmod.apply_hunks(old_text, new_text, hunks, "1")
    assert partial is not None
    lines = partial.splitlines()
    assert lines[2] == "LINE2_CHANGED"
    assert lines[15] == "line15"
    # 只选第 2 块：line2 恢复、line15 改
    partial2 = _tmod.apply_hunks(old_text, new_text, hunks, "2")
    assert partial2 is not None
    lines2 = partial2.splitlines()
    assert lines2[2] == "line2"
    assert lines2[15] == "LINE15_CHANGED"


def test_apply_hunks_preserves_line_order():
    """回归：部分接受时行序不得错乱（旧实现把删除行插到首条 context 之后）。"""
    old_text, new_text, hunks = _two_hunk_diff()
    partial = _tmod.apply_hunks(old_text, new_text, hunks, "1")
    assert partial == old_text.replace("line2", "LINE2_CHANGED")
    # 行数不变（1 处替换，无增删行）
    assert partial.count("\n") == old_text.count("\n")


def test_apply_hunks_invalid_selection(tmp_path):
    _, new_text, hunks = _two_hunk_diff()
    assert _tmod.apply_hunks("", new_text, hunks, "9") is None
    assert _tmod.apply_hunks("", new_text, hunks, "abc") is None
    # header 无法解析且需部分选择时放弃（不写错文件）
    bad = [{"header": "@@ h", "body": [" a", "-b", "+c"]},
           {"header": "@@ h2", "body": [" d", "-e", "+f"]}]
    assert _tmod.apply_hunks("a\nb\nd\ne", "a\nc\nd\nf", bad, "1") is None


def test_rollback_unverified_restores(tmp_path, monkeypatch):
    """AUTO_ROLLBACK 回退验证点之后的编辑。"""
    ts = _ts(tmp_path)
    ts.ensure_verify_state()["verified_at"] = 0
    # 模拟一次编辑：写文件并记录快照
    p = tmp_path / "x.py"
    p.write_text("v1\n", encoding="utf-8")
    snap = snapshot.save(tmp_path, "x.py", b"v1\n")
    ts._record_snapshot(snap, p)
    ts.file_changes = 1
    p.write_text("v2\n", encoding="utf-8")       # 编辑后的内容
    # 回滚
    out = ts._rollback_unverified()
    assert "回滚" in out
    assert p.read_text(encoding="utf-8") == "v1\n"
    assert ts.file_changes == 0


def test_rollback_noop_when_verified(tmp_path):
    ts = _ts(tmp_path)
    ts.ensure_verify_state()["verified_at"] = 1
    ts.file_changes = 1                           # 无未验证编辑
    assert ts._rollback_unverified() == ""


def test_rollback_skips_worker(tmp_path):
    ts = _ts(tmp_path, role="worker")
    assert ts._rollback_unverified() == ""


def test_diagnose_in_sandbox_sources():
    """diagnose.py 必须在容器沙箱的引擎源码列表里，否则沙箱内编辑会报缺模块。"""
    import sandbox
    assert "diagnose.py" in sandbox.ENGINE_SOURCES


# ===== 诊断闭环：结果被跟踪，收尾闸门兜底 =====

def test_diag_state_tracked_and_cleared(tmp_path):
    ts = _ts(tmp_path)
    p = tmp_path / "a.py"
    p.write_text("def f():\n    return undefined_var\n", encoding="utf-8")
    out = ts._diagnose_after_edit(p)
    assert "undefined_var" in out
    assert "a.py" in ts.unresolved_diags()       # 诊断被跟踪
    # 修好后诊断消失 → 从 _diag_state 移出
    p.write_text("def f():\n    return 1\n", encoding="utf-8")
    assert ts._diagnose_after_edit(p) == ""
    assert "a.py" not in ts.unresolved_diags()


def test_diag_state_ignores_non_python(tmp_path):
    ts = _ts(tmp_path)
    p = tmp_path / "a.js"
    p.write_text("const x = undefined_var;\n", encoding="utf-8")
    assert ts._diagnose_after_edit(p) == ""      # 只诊断 .py
    assert not ts.unresolved_diags()


def test_diag_gate_nudges_when_unresolved(tmp_path):
    from agent import CodingAgent
    trust = pytest.importorskip("trust")
    trust.set_trust(tmp_path, True)
    a = CodingAgent(toolset=Toolset(tmp_path, "main", name="m"))
    a.close()
    ts = a.toolset
    (tmp_path / "bug.py").write_text(
        "def f():\n    return undefined_var\n", encoding="utf-8")
    ts._diagnose_after_edit(tmp_path / "bug.py")
    assert a._diag_gate_on_finish() is True      # 有未解决诊断 → 打回一次
    assert "undefined_var" in a.messages[-1]["content"]   # 点名具体诊断
    assert "bug.py" in a.messages[-1]["content"]
    assert a._diag_gate_on_finish() is False     # 有界：默认 DIAG_NUDGES=1，不再纠缠


def test_diag_gate_noop_when_clean(tmp_path):
    from agent import CodingAgent
    trust = pytest.importorskip("trust")
    trust.set_trust(tmp_path, True)
    a = CodingAgent(toolset=Toolset(tmp_path, "main", name="m"))
    a.close()
    assert a._diag_gate_on_finish() is False     # 无诊断 → 不打断收尾


def test_diagnose_no_match_or_typeparam_false_positives(tmp_path):
    """match/case 绑定与 PEP 695 类型参数不是 Name(Store) 节点——修复前被
    报为"可能未定义的名字"回灌给模型（与"只报高置信问题"的承诺矛盾）。"""
    import ast
    import diagnose as D
    src = (
        "def handle(cmd):\n"
        "    match cmd:\n"
        "        case 'go':\n"
        "            other = 1\n"
        "        case _:\n"
        "            other = 2\n"
        "    return other\n"
        "\n"
        "def area[T](shape: T) -> T:\n"
        "    return shape\n"
    )
    tree = ast.parse(src)
    names = D._collect_names(tree)
    assert {"other", "T"} <= names
    assert not D._undefined_names(tree, names)
