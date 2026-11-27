"""R57：点「停止」后活动指示器必须复位。

事故：引擎被杀后不会再有 @@PI-STATUS@@ idle 信号，界面最后一次状态是
thinking，于是「已退出」和「正在思考 6s」同时显示，看起来像没停。
修复：stopAll 立即复位；tick 发现引擎不在了也复位（覆盖崩溃/自然退出）。
"""
import app as A


def _fn_body(name):
    """从 HTML 里截取 function name(...){...} 的函数体（大括号配对）。
    轮询类函数已包 guarded()：const name = guarded(async function(){...})。"""
    src = A.HTML
    m = src.find("function " + name + "(")
    if m < 0:
        m = src.find("const " + name + " = guarded(async function(){")
    assert m >= 0, f"缺少函数 {name}"
    i = src.find("{", m)
    assert i >= 0
    depth, j = 0, i
    while j < len(src):
        if src[j] == "{":
            depth += 1
        elif src[j] == "}":
            depth -= 1
            if depth == 0:
                return src[i + 1:j]
        j += 1
    raise AssertionError(f"{name} 函数体未闭合")


def test_stop_all_resets_activity_and_status():
    body = _fn_body("stopAll")
    assert "activityStop()" in body
    assert "hideThink()" in body
    assert "setStatus(false)" in body
    assert "approve" in body                      # 审批条也要收起来


def test_tick_resets_when_engine_not_running():
    body = _fn_body("tick")
    assert "!r.running" in body
    assert "activityStop()" in body
    # 断言顺序：必须先看 running 再复位（避免把正在运行的会话误停）
    assert body.find("setStatus(r.running)") < body.find("activityStop()")
