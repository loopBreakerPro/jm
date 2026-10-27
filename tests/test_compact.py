"""压缩：结构完整性、幂等、自适应留白、缓存感知、受保护记录、占位符。"""
import json

import compact
from compact import adaptive_headroom


def mk_tool(cid, content):
    return {"role": "tool", "tool_call_id": cid, "content": content}


def mk_asst(cid, name, args):
    return {"role": "assistant", "content": "",
            "tool_calls": [{"id": cid, "type": "function",
                            "function": {"name": name, "arguments": json.dumps(args)}}]}


def build(config_mod):
    config_mod.CONTEXT_TOKENS, config_mod.COMPACT_AT = 100000, 0.6
    config_mod.COMPACT_GROWTH_LOOKAHEAD = 2
    config_mod.COMPACT_HEADROOM_FLOOR = 16000
    config_mod.COMPACT_HEADROOM_MAX_RATIO = 0.45
    config_mod.COMPACT_TARGET_RATIO = 0.35
    config_mod.RECENT_TURNS, config_mod.AUDIT_ARCHIVE = 1, False
    return [{"role": "system", "content": "s"}, {"role": "user", "content": "t"},
            mk_asst("g1", "read_file", {"path": "a.py"}), mk_tool("g1", "内容 " * 60),
            mk_asst("g2", "write_file", {"path": "b.py"}), mk_tool("g2", "已写入 " * 60),
            mk_asst("g3", "run_command", {"cmd": "pytest"}),
            mk_tool("g3", "用户拒绝了该命令，未执行" + "。" * 80),
            {"role": "assistant", "content": "end"}]


def test_adaptive_headroom(config_module):
    config_module.CONTEXT_TOKENS, config_module.COMPACT_AT = 100000, 0.6
    config_module.COMPACT_GROWTH_LOOKAHEAD = 2
    config_module.COMPACT_HEADROOM_FLOOR = 16000
    config_module.COMPACT_HEADROOM_MAX_RATIO = 0.45
    assert adaptive_headroom(None) == 40000          # 自举
    assert adaptive_headroom(1000) == 16000          # 保底
    assert adaptive_headroom(20000) == 40000         # 增长 × 2
    assert adaptive_headroom(900000) == 45000        # 上限 45%


def test_trigger_modes(config_module):
    msgs = build(config_module)
    out, st = compact.maybe_compact(msgs, "t", measured_tokens=70000, growth=1000)
    assert st is None                                  # 平缓增长不压（线 84000）
    out, st = compact.maybe_compact(msgs, "t", measured_tokens=90000, growth=1000)
    assert st["trigger"] == "tokens" and st["folded_groups"] >= 1
    out, st = compact.maybe_compact(msgs, "t", measured_tokens=500)   # 实测优先
    assert st is None


def test_estimate_trigger_no_false_positive(config_module):
    """回归：4 万字符的正常历史在 128k 窗口下不得压缩。

    修复前用固定 COMPACT_HIGH=24000 **字符** 兜底，新任务首轮没有实测 token
    时会直接误压；现在按 CJK 感知的 token 估算与真实窗口比较。"""
    config_module.CONTEXT_TOKENS, config_module.COMPACT_AT = 128000, 0.6
    config_module.COMPACT_GROWTH_LOOKAHEAD = 2
    config_module.COMPACT_HEADROOM_FLOOR = 16000
    config_module.COMPACT_HEADROOM_MAX_RATIO = 0.45
    config_module.COMPACT_TARGET_RATIO = 0.35
    config_module.RECENT_TURNS, config_module.AUDIT_ARCHIVE = 6, False
    msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "任务"}]
    for i in range(20):
        msgs += [mk_asst(f"g{i}", "read_file", {"path": f"f{i}.py"}),
                 mk_tool(f"g{i}", "中文说明与代码片段 " * 200)]
    assert compact.estimate_size(msgs) > 30000          # 场景和用户遇到的一致
    out, st = compact.maybe_compact(msgs, "t")          # 无实测（新任务首轮）
    assert st is None, "4 万字符 / 约 2 万 token 不该触发 128k 窗口的压缩"

    huge = [{"role": "system", "content": "s"}, {"role": "user", "content": "任务"}]
    for i in range(40):
        huge += [mk_asst(f"h{i}", "read_file", {"path": f"h{i}.py"}),
                 mk_tool(f"h{i}", "内容" * 5000)]
    out, st = compact.maybe_compact(huge, "t")
    assert st and st["trigger"] == "estimate"
    assert st["target_tokens"] == int(128000 * 0.35)    # 压到窗口 35% 而不是 12k 字符
    assert st["tokens_after"] <= st["tokens_before"]


def test_structure_idempotent_protected(config_module):
    msgs = build(config_module)
    out, st = compact.maybe_compact(msgs, "t", measured_tokens=95000, growth=None)
    compact.validate_structure(out)
    assert st["folded_groups"] == 2                    # g1/g2 折叠，g3 受保护
    g3 = next(m for m in out if m.get("tool_call_id") == "g3")
    assert g3["content"].startswith("用户拒绝了该命令")  # 拒绝记录原文保留
    out2, st2 = compact.maybe_compact(out, "t", measured_tokens=95000, growth=None)
    assert out2 == out and st2["folded_groups"] == 0   # 幂等


def test_placeholder_content(config_module):
    msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "t"},
            mk_asst("c1", "run_command", {"cmd": "curl -H 'Authorization: Bearer abc1234567890' x"}),
            mk_tool("c1", "exit_code=1\nError: user a@corp.com failed"),
            mk_asst("c2", "write_file", {"path": "src/a.ts", "content": "x"}),
            mk_tool("c2", "done " * 100),
            mk_asst("c3", "grep", {"pattern": "x"}), mk_tool("c3", "r"),
            {"role": "assistant", "content": "end"}]
    out, _ = compact.maybe_compact(msgs, "t", measured_tokens=95000, growth=None)
    t1 = next(m for m in out if m.get("tool_call_id") == "c1")
    assert "abc1234567890" not in t1["content"] and "***@***" in t1["content"]
    t2 = next(m for m in out if m.get("tool_call_id") == "c2")
    assert "effect=wrote:src/a.ts" in t2["content"]


def test_cache_aware_prefers_latest(config_module):
    """缓存感知：同样达标时优先折较新的组，保留更长的缓存前缀。"""
    msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "t"},
            mk_asst("old1", "grep", {"pattern": "a"}), mk_tool("old1", "OLD " * 300),
            mk_asst("new1", "read_file", {"path": "big"}),
            mk_tool("new1", "NEW " * 100),
            mk_asst("last", "grep", {"pattern": "z"}), mk_tool("last", "z"),
            {"role": "assistant", "content": "end"}]
    config_module.CONTEXT_TOKENS, config_module.COMPACT_AT = 100000, 0.6
    config_module.COMPACT_CACHE_AWARE = True
    # 目标刚好比当前少 1 token：折一个新组即达标
    config_module.COMPACT_TARGET_RATIO = (95000 - 1) / config_module.CONTEXT_TOKENS
    out, _ = compact.maybe_compact(msgs, "t", measured_tokens=95000, growth=None)
    t_old = next(m for m in out if m.get("tool_call_id") == "old1")
    t_new = next(m for m in out if m.get("tool_call_id") == "new1")
    assert t_new["content"].startswith("[已压缩]")       # 新组被折
    assert not t_old["content"].startswith("[已压缩]")   # 老组保留 = 前缀缓存存活


def test_summarize_keeps_failure_detail():
    """压缩失败命令时，必须保留「哪个测试挂了」（尾部 FAILED 行），而非只留首行。"""
    content = ("exit_code=1\n"
               "================= test session starts =================\n"
               "collected 8 items\n"
               "FAILED tests/test_b.py::test_login - AssertionError: assert 200 == 401\n"
               "=================== 1 failed, 7 passed ==================")
    call = {"function": {"name": "run_command",
                         "arguments": json.dumps({"cmd": "python -m pytest -q"})}}
    out = compact._summarize(call, content)
    assert "FAILED tests/test_b.py::test_login" in out
    assert "AssertionError" in out


def test_summarize_keeps_edit_scale():
    """压缩 edit_file 时保留改动规模（替换 N 处），模型知道改了多少。"""
    call = {"function": {"name": "edit_file",
                         "arguments": json.dumps({"path": "src/app.py"})}}
    out = compact._summarize(call, "已在 src/app.py 替换 3 处（单次原子写入）")
    assert "edits=3" in out and "effect=edited:src/app.py" in out


def test_summarize_keeps_write_scale():
    """压缩 write_file 时保留字符数。"""
    call = {"function": {"name": "write_file",
                         "arguments": json.dumps({"path": "src/util.py"})}}
    out = compact._summarize(call, "已写入 src/util.py（1024 字符）")
    assert "chars=1024" in out

