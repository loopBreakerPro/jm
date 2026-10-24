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
    config_mod.COMPACT_HIGH, config_mod.COMPACT_LOW = 800, 0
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
    config_module.COMPACT_HIGH = 10 ** 9
    out, st = compact.maybe_compact(msgs, "t", measured_tokens=70000, growth=1000)
    assert st is None                                  # 平缓增长不压（线 84000）
    out, st = compact.maybe_compact(msgs, "t", measured_tokens=90000, growth=1000)
    assert st["trigger"] == "tokens" and st["folded_groups"] >= 1
    config_module.COMPACT_HIGH = 100
    out, st = compact.maybe_compact(msgs, "t", measured_tokens=500)   # 实测优先
    assert st is None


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
    config_module.COMPACT_LOW = compact.estimate_size(msgs) - 50   # 折一个新组即达标
    out, _ = compact.maybe_compact(msgs, "t", measured_tokens=95000, growth=None)
    t_old = next(m for m in out if m.get("tool_call_id") == "old1")
    t_new = next(m for m in out if m.get("tool_call_id") == "new1")
    assert t_new["content"].startswith("[已压缩]")       # 新组被折
    assert not t_old["content"].startswith("[已压缩]")   # 老组保留 = 前缀缓存存活
