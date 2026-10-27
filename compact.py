"""上下文主动压缩：防止对话历史累积撑爆上下文。

三层防护各管一段，互不替代：
  OUTPUT_LIMIT（tools.py）  —— 单条工具输出的峰值；
  maybe_compact（本模块）   —— 历史累积（高水位触发，压到低水位附近）；
  MAX_TURNS（config.py）    —— 死循环/任务不收敛。

安全与隐私边界（压缩只是模型视图，不是安全边界）：
  - 占位符只放结构化安全元信息（工具名/退出码/副作用/脱敏后的路径与报错首行），
    一律经 redact() 脱敏，不携带 secret/PII 原文；摘要是结构化事实，不是自然语言结论；
  - 审批/拒绝/越权记录（谁批准了什么、什么被拒绝过）永不压缩，防止模型换说法重试；
  - 副作用操作保留执行状态（effect=wrote:xxx / exit_code），防止压缩掉证据后重复执行；
  - 原始消息在压缩前完整归档到 AUDIT_DIR（审计/排障用），事件日志只记元数据不记内容；
  - 阈值/边界/组识别只基于消息内部结构，不解析输出内容——压缩逻辑不可被输入操控。

压缩单位是"工具组"：一条 assistant(tool_calls) + 其后连续的若干条 tool 消息。
整组处理，且只改写 tool 消息的 content，assistant 的 tool_calls 原样保留，
因此 tool_call_id 配对永远完整——可以丢细节，不能丢协议结构。
"""
import json
import re
import time
import uuid
from pathlib import Path

import config
from redact import redact, strip_surrogates
from tools import REFUSAL_MARKERS as _PROTECTED_MARKERS

COMPACT_MARK = "[已压缩]"

_exit_re = re.compile(r"exit_code=(-?\d+)")
# 失败关键行特征：pytest 的 FAILED/ERROR、unittest 的 FAIL:/ERROR:、npm 的 failing、
# 以及 Traceback/AssertionError——压缩失败命令时据此从输出尾部找回"具体失败点"
_fail_re = re.compile(r"FAILED|FAIL:|FAILURES|ERROR:|AssertionError|\bfailed\b|\bfailing\b|Traceback")


def estimate_size(messages) -> int:
    """序列化字符数，作为上下文规模的近似（统计/审计用）。"""
    return len(json.dumps(messages, ensure_ascii=False))


# CJK 及全角标点：中文语境下约 1 字 ≈ 1 token；其余字符按 3.5 字符/token 估算。
_CJK_RANGES = ((0x2E80, 0x9FFF), (0xAC00, 0xD7AF), (0xF900, 0xFAFF),
               (0xFF00, 0xFFEF), (0x3000, 0x303F))


def _is_cjk(ch: str) -> bool:
    o = ord(ch)
    return any(lo <= o <= hi for lo, hi in _CJK_RANGES)


def estimate_tokens(messages) -> int:
    """无 API usage 时的 token 估算（宁多勿少），与真实窗口同单位比较。

    旧实现用固定 24k **字符** 兜底，在 128k token 窗口下会把 4 万字符的
    正常历史误判为“快满了”；这里改为估算 token，量级才对得上。"""
    try:
        text = json.dumps(messages, ensure_ascii=False)
    except (TypeError, ValueError):
        text = str(messages)
    cjk = sum(1 for ch in text if _is_cjk(ch))
    other = len(text) - cjk
    return int(cjk + other / 3.5) + 8 * len(messages)


def validate_structure(messages) -> None:
    """结构校验：每个 tool 消息必须应答此前某个 assistant 未应答的 tool_call_id，
    且最终不允许有应答缺失。违反则抛 ValueError。测试与调试用。"""
    pending = []
    for m in messages:
        role = m.get("role")
        if role == "assistant":
            pending += [c["id"] for c in m.get("tool_calls") or []]
        elif role == "tool":
            cid = m.get("tool_call_id")
            if cid not in pending:
                raise ValueError(f"孤儿 tool 消息: {cid}")
            pending.remove(cid)
    if pending:
        raise ValueError(f"未被应答的 tool_calls: {pending}")


def _group_end(messages, i: int) -> int:
    """工具组（assistant + 其后连续 tool 消息）的结束索引，开区间。"""
    ids = {c.get("id") for c in messages[i].get("tool_calls") or []}
    j = i + 1
    while (j < len(messages)
           and messages[j].get("role") == "tool"
           and messages[j].get("tool_call_id") in ids):
        j += 1
    return j


def _find_keep_boundary(messages) -> int:
    """保留边界索引：从尾部收回最近 config.RECENT_TURNS 轮工具交互。

    一"轮"以带 tool_calls 的 assistant 为起点（其后的 tool 消息和纯文本
    assistant 跟着走）；纯文本 assistant 不计入轮数——它本来也永远不会被修改。
    中途遇到 user（新任务起点）提前停：当前任务不足 N 轮时整体保留。
    边界只会落在 user/assistant 消息上，天然不会切进工具组。"""
    boundary = len(messages)
    turns = 0
    for i in range(len(messages) - 1, -1, -1):
        m = messages[i]
        if m.get("role") == "user":
            boundary = i
            break
        if m.get("role") == "assistant" and m.get("tool_calls"):
            turns += 1
            boundary = i
            if turns >= config.RECENT_TURNS:
                break
    return boundary


def _summarize(call: dict, content: str) -> str:
    """折叠一条工具结果：只保留结构化安全元信息，字段值一律经 redact() 脱敏。

    副作用状态（effect=wrote/edited:<path>）必须保留——压缩掉"已执行"的证据
    可能导致模型重复执行有副作用的操作。拒绝/拦截类结果根本不会走到这里
    （受保护组不压缩，见 _PROTECTED_MARKERS）。"""
    fn = call.get("function") or {}
    try:
        args = json.loads(fn.get("arguments") or "{}")
    except ValueError:
        args = {}
    name = fn.get("name", "?")
    bits = [f"{COMPACT_MARK} tool={name}"]
    m = _exit_re.search(content)
    exit_code = m.group(1) if m else None
    if exit_code is not None:
        bits.append(f"exit_code={exit_code}")
    if name == "write_file" and isinstance(args.get("path"), str):
        # path 截断：超长 path 会让占位符本身巨大，且已带 COMPACT_MARK 被幂等跳过、
        # 永不再折，压缩失效
        bits.append(f"effect=wrote:{redact(args['path'][:200])}")
        mm = re.search(r"（(\d+) 字符）", content)
        if mm:
            bits.append(f"chars={mm.group(1)}")
    elif name == "edit_file" and isinstance(args.get("path"), str):
        bits.append(f"effect=edited:{redact(args['path'][:200])}")
        mm = re.search(r"替换 (\d+) 处", content)
        if mm:
            bits.append(f"edits={mm.group(1)}")
    else:
        for key in ("path", "src", "dest", "pattern", "cmd"):
            v = args.get(key)
            if isinstance(v, str) and v:
                bits.append(f"{key}={redact(v[:80])}")
                break
    if "工具执行错误" in content or (exit_code is not None and exit_code != "0"):
        # 跳过输出里开头的 exit_code=N 状态行，取真正的报错首行；脱敏后保留 120 字符
        first = next((l.strip() for l in content.splitlines()
                      if l.strip() and not _exit_re.search(l)), "")
        if first:
            bits.append(f"首行: {redact(first)[:120]}")
        # 失败关键行通常在输出末尾（pytest 的 FAILED tests/...、unittest 的 FAIL:、
        # npm 的 failing）——只留"首行"会丢掉"哪个测试挂了"，压缩后模型无从修复。
        # 最多补 3 条，防止摘要本身膨胀。
        n_fail = 0
        for l in content.splitlines():
            s = l.strip()
            if s and s != first and not _exit_re.search(s) and _fail_re.search(s):
                bits.append(f"失败: {redact(s)[:120]}")
                n_fail += 1
                if n_fail >= 3:
                    break
    return " ".join(bits)


def _has_protected(tools) -> bool:
    """组内是否含审批/拒绝/越权记录——这类记录压缩后模型可能忘记"已被拒绝"而换说法重试。"""
    return any(any(marker in str(t.get("content", "")) for marker in _PROTECTED_MARKERS)
               for t in tools)


def _write_audit(name, messages, stats, protected_groups) -> None:
    """压缩前把原始消息完整归档（审计/排障看原始记录，模型只看压缩视图）；
    事件日志只记元数据，绝不写消息原文。"""
    if not config.AUDIT_ARCHIVE:
        return
    ts = time.strftime("%Y%m%d-%H%M%S")
    audit_dir = Path(config.AUDIT_DIR)
    audit_dir.mkdir(parents=True, exist_ok=True)
    fname = f"{ts}-{name}-{uuid.uuid4().hex[:6]}-original.json"
    (audit_dir / fname).write_text(
        json.dumps(strip_surrogates(messages), ensure_ascii=False, indent=1),
        encoding="utf-8")
    event = {"time": ts, "agent": name,
             "chars_before": stats["chars_before"], "chars_after": stats["chars_after"],
             "tokens_before": stats.get("tokens_before"),
             "tokens_after": stats.get("tokens_after"),
             "target_tokens": stats.get("target_tokens"),
             "messages": stats["messages"], "folded_groups": stats["folded_groups"],
             "protected_groups": protected_groups, "keep_from": stats["keep_from"],
             "archive": fname}
    with open(audit_dir / "events.log", "a", encoding="utf-8") as f:
        f.write(json.dumps(event, ensure_ascii=False) + "\n")


def adaptive_headroom(growth):
    """压缩预留空间：按实测增长自适应，避免固定百分比浪费窗口。

    growth 为近几轮 prompt_tokens 单轮增量的最大值：
    - 增长平缓（如每轮 +1K）时被保底值接住（覆盖模型输出预算 + 一轮测量滞后），
      200K 窗口约 92% 才触发——几乎用满；
    - 突发增长（如读大文件单轮 +50K）时 headroom 随之放大，自动提前触发，
      永远留出"再跑两轮"的余量；
    - 无增长数据（仅一轮实测）时退回 COMPACT_AT 百分比自举；
    - 结果夹在 [floor, 窗口 × MAX_RATIO] 之间，防止病态增长把触发线压得过低。
    """
    if growth is None:
        return config.CONTEXT_TOKENS * (1 - config.COMPACT_AT)
    return min(max(growth * config.COMPACT_GROWTH_LOOKAHEAD,
                   config.COMPACT_HEADROOM_FLOOR),
               config.CONTEXT_TOKENS * config.COMPACT_HEADROOM_MAX_RATIO)


def maybe_compact(messages, name="agent", measured_tokens=None, growth=None, force=False):
    """主入口：低于触发线原样返回；超过则折叠保留边界之前的工具组。

    触发条件（"接近满即压缩"，留白自适应）：
    - force=True：跳过水位检查，立即压缩（API 报 prompt-too-long 后的自愈路径）；
    - measured_tokens（上轮 API 实测 prompt_tokens + 其后新增消息的估算）优先：
      超过 CONTEXT_TOKENS - adaptive_headroom(growth) 即触发；
    - 无实测（新任务首轮/后端不返回 usage）用 CJK 感知的 token 估算
      （estimate_tokens）与真实窗口比较，而不是旧的固定字符水位。

    - 只改写 tool content，消息条数与 tool_call_id 配对不变；
    - 已带 COMPACT_MARK 的组直接跳过（幂等，不会反复压缩）；
    - 含审批/拒绝/越权记录的组整组保留，永不压缩；
    - 折叠到窗口的 COMPACT_TARGET_RATIO（默认 35%）；缓存感知时新者优先，
      否则最大优先；
    - 折叠发生前，原始消息归档到审计目录。
    返回 (新列表, 统计 dict 或 None)。
    """
    current_tokens = (measured_tokens if measured_tokens is not None
                      else estimate_tokens(messages))
    trigger = "forced" if force else None
    target_tokens = 0 if force else int(
        config.CONTEXT_TOKENS * config.COMPACT_TARGET_RATIO)
    if not force:
        line = config.CONTEXT_TOKENS - adaptive_headroom(growth)
        if current_tokens <= line:
            return messages, None
        trigger = "tokens" if measured_tokens is not None else "estimate"
    size = estimate_size(messages)
    keep_from = _find_keep_boundary(messages)
    head, kept = messages[:keep_from], messages[keep_from:]

    # 扫描 head 中的工具组：位置、可否折叠、体积（字符 + token 估算）
    groups, i = [], 0
    while i < len(head):
        msg = head[i]
        if msg.get("role") == "assistant" and msg.get("tool_calls"):
            end = _group_end(head, i)
            tools = head[i + 1:end]
            already = all(str(t.get("content", "")).startswith(COMPACT_MARK) for t in tools)
            groups.append({
                "start": i, "end": end, "tools": tools,
                "foldable": bool(tools) and not already and not _has_protected(tools),
                "size": sum(len(str(t.get("content", ""))) for t in tools),
                "tokens": estimate_tokens(tools)})
            i = end
        else:
            i += 1

    # 折叠选择：缓存感知时新者优先（保留更长的缓存前缀，命中上下文缓存）；
    # 否则最大优先（同样的压缩量动最少的组，信息损失最小）。
    # force（上下文超限自愈）时忽略目标水位——API 已判定超限，折掉全部可折叠组。
    cache_aware = bool(config.COMPACT_CACHE_AWARE and not force)
    mode = "新者优先" if cache_aware else "最大优先"
    key = (lambda g: g["start"]) if cache_aware else (lambda g: g["tokens"])
    selected, projected = set(), current_tokens
    for g in sorted((g for g in groups if g["foldable"]), key=key, reverse=True):
        if projected <= target_tokens and selected:
            break
        selected.add(g["start"])
        projected -= max(0, g["tokens"] - 40 * len(g["tools"]))

    protected = sum(1 for g in groups if _has_protected(g["tools"]))
    by_start = {g["start"]: g for g in groups}
    out, folded, i = [], 0, 0
    while i < len(head):
        g = by_start.get(i)
        if g is None:
            out.append(head[i])
            i += 1
            continue
        if i in selected:
            msg = head[i]
            calls = {c.get("id"): c for c in msg["tool_calls"]}
            out.append(dict(msg))
            out.extend({**t, "content": _summarize(
                calls.get(t.get("tool_call_id"), {}), str(t.get("content", "")))}
                for t in g["tools"])
            folded += 1
        else:
            out.extend(head[i:g["end"]])
        i = g["end"]
    result = out + kept
    stats = {"chars_before": size, "chars_after": estimate_size(result),
             "tokens_before": current_tokens,
             "tokens_after": estimate_tokens(result),
             "target_tokens": target_tokens,
             "messages": len(messages), "folded_groups": folded,
             "keep_from": keep_from, "trigger": trigger,
             "measured_tokens": measured_tokens,
             "growth": growth}
    if folded:                  # 只有实际丢弃了细节才归档；幂等空跑不产生审计事件
        _write_audit(name, messages, stats, protected)
    if folded or protected:                    # 无事可做时不刷日志
        src = (f"实测 {measured_tokens} tokens" if measured_tokens is not None
               else f"估算 {current_tokens} tokens")
        print(f"  [{name}] 上下文压缩（触发: {trigger}，{src}，"
              f"目标 ≤ {target_tokens} tokens，最近 {config.RECENT_TURNS} 轮完整保留）: "
              f"字符 {stats['chars_before']}->{stats['chars_after']}, "
              f"折叠 {folded} 个工具组（{mode}）, 受保护 {protected} 组, "
              f"保留边界 idx={keep_from}")
    return result, stats
