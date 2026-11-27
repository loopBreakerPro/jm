"""桌面版 HTML 完整性：所有脚本块必须无语法错误（R33 曾因字符串被传输层
拆成两行导致整块脚本解析失败而发布——此测试保证不再发生）。"""
from pathlib import Path

import app as A


def _script_blocks():
    blocks = A.HTML.split("<script>")[1:]
    return [b.split("</script>")[0] for b in blocks]


def test_all_script_blocks_parse():
    """用正则排除法扫描每行：未闭合的字符串字面量是历史事故的主要形态。"""
    for i, block in enumerate(_script_blocks(), 1):
        state = None
        escape = False
        for n, line in enumerate(block.splitlines(), 1):
            for ch in line:
                if state:
                    if escape:
                        escape = False
                    elif ch == "\\":
                        escape = True
                    elif ch == state:
                        state = None
                elif ch in ("'", '"', "`"):
                    state = ch
            assert state is None, f"脚本块 {i} 第 {n} 行存在未闭合字符串: {line!r}"


def test_no_real_newlines_inside_js_strings():
    """传输层曾把 \\n 转义展开为真实换行（R33 事故）——扫描捕获该形态。"""
    for i, block in enumerate(_script_blocks(), 1):
        lines = block.splitlines()
        for n, line in enumerate(lines, 1):
            s = None
            esc = False
            for ch in line:
                if s:
                    if esc:
                        esc = False
                    elif ch == "\\":
                        esc = True
                    elif ch == s:
                        s = None
                elif ch in ("'", '"'):
                    s = ch
            assert s is None, f"脚本块 {i} 第 {n} 行字符串未闭合: {line!r}"


def test_key_functions_present_in_html():
    """关键交互函数必须在脚本源码中出现（防止函数丢失导致按钮静默失效）。"""
    js_fns = ("function pick(", "function send(", "function newSess(",
              "function loadSess(", "function copyLog(", "function showChanges(",
              "function reviewChanges(", "function openSettings(",
              "function jumpToLast(", "function handleLine(", "function renderImgs(",
              # 轮询类已包 guarded() 防重入（web 模式轮询走 HTTP，公网 RTT 超过
              # 轮询间隔时会用同一游标并发 poll，同一批行渲染两次）
              "const refreshActive = guarded(", "const refreshProjects = guarded(",
              "const refreshPlan = guarded(", "const tick = guarded(")
    py_calls = ("pywebview.api.switch_session", "pywebview.api.close_session",
                "pywebview.api.create_session", "pywebview.api.run_review",
                "pywebview.api.run_changes", "pywebview.api.list_projects",
                "pywebview.api.list_active", "pywebview.api.list_sessions")
    for fn in js_fns:
        assert fn in A.HTML, f"缺少 {fn}"
    for call in py_calls:
        assert call in A.HTML, f"缺少桥接调用 {call}"


def test_modal_and_containers_exist():
    for el in ('id="modal"', 'id="chgs"', 'id="log"', 'id="proj"',
               'id="active"', 'id="amode"', 'id="imgfile"'):
        assert el in A.HTML, f"缺少元素 {el}"


def test_every_bridge_call_has_python_method():
    """JS 调用的每个 pywebview.api.X 都必须在 Api 上有对应方法。

    修复前事故：审批按钮调用 pywebview.api.answer，但 Python 侧从未实现——
    危险命令的审批卡点实际完全失效（引擎一直等 y/n，用户点按钮无反应）。
    """
    import re
    from app import Api
    calls = set(re.findall(r"pywebview\.api\.([a-z_][a-z0-9_]*)", A.HTML))
    assert calls, "未解析到任何桥接调用（HTML 结构可能变了）"
    missing = sorted(c for c in calls if not hasattr(Api, c))
    assert not missing, f"界面调用了不存在的桥方法: {missing}"
