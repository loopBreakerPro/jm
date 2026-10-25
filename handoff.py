"""交接笔记（handoff）：把"干到哪了、为什么这么干、下一步"变成结构化事实。

动机：上下文压缩是有损的——被折叠的组只剩占位符，"方案B 为什么被否决"
这类设计决策会彻底消失，模型几小时后可能重蹈覆辙（Codex 转向 handoff 范式
解决的正是这个问题）。

设计（关键是**不额外花钱、不依赖模型自觉**）：
  1. 规则兜底：压缩发生前/任务结束时，引擎用已有结构化数据生成草稿
     （目标、已改动文件、被拒绝的操作、最后一段总结）——纯规则，永远有内容；
  2. 模型维护：提示词要求它在关键节点更新 .jm/handoff.md 的「失败方案及原因」
     等语义信息（它本来就在写总结，顺手即可）；
  3. 注入：新会话/恢复时把最近一份 handoff 注入系统提示，接续上下文。
"""
import time
from pathlib import Path

import config
from redact import redact, strip_surrogates

HANDOFF_REL = ".jm/handoff.md"
LEGACY_HANDOFF_REL = ".pi/handoff.md"      # 改名前的目录，仅读取兼容
MAX_INJECT_CHARS = 2000


def path_for(root) -> Path:
    return Path(root) / HANDOFF_REL


def read(root) -> str:
    """读交接笔记：优先 .jm/，旧项目回退 .pi/（改名兼容）。"""
    for rel in (HANDOFF_REL, LEGACY_HANDOFF_REL):
        p = Path(root) / rel
        try:
            if p.exists():
                return p.read_text(encoding="utf-8")
        except OSError:
            continue
    return ""


def draft_from_state(root, goal: str = "", changes=None, refusals=None,
                     last_summary: str = "", extra_notes: str = "") -> str:
    """用规则数据生成交接草稿（不调用模型）。"""
    ts = time.strftime("%Y-%m-%d %H:%M")
    changes = sorted(changes or [])
    refusals = [r for r in (refusals or []) if r]
    lines = [f"# 交接笔记（自动生成 {ts}）", ""]
    if goal:
        lines += ["## 当前目标", redact(strip_surrogates(goal.strip()[:600])), ""]
    lines += ["## 已完成（改动过的文件）"]
    lines += [f"- {c}" for c in changes[:40]] or ["- （暂无文件改动）"]
    lines.append("")
    if refusals:
        lines += ["## 被拒绝/被拦截的操作（不要再尝试）"]
        lines += [f"- {redact(strip_surrogates(str(r)[:200]))}" for r in refusals[:10]]
        lines.append("")
    if last_summary:
        lines += ["## 最近一次结论（模型总结，节选）",
                  redact(strip_surrogates(last_summary.strip()[:800])), ""]
    if extra_notes:
        lines += ["## 模型补充（失败方案及原因 / 下一步）",
                  strip_surrogates(extra_notes.strip())[:1200], ""]
    return "\n".join(lines)


def write(root, content: str) -> Path:
    p = path_for(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    # 保留上一版，便于回溯
    if p.exists():
        try:
            prev = p.read_text(encoding="utf-8")
            if prev.strip():
                (p.parent / "handoff.prev.md").write_text(prev, encoding="utf-8")
        except OSError:
            pass
    p.write_text(content.rstrip() + "\n", encoding="utf-8")
    return p


def inject_text(root) -> str:
    """供系统提示注入的交接摘要（限量，避免挤占上下文）。"""
    text = read(root).strip()
    if not text:
        return ""
    if len(text) > MAX_INJECT_CHARS:
        text = text[:MAX_INJECT_CHARS] + "\n…（交接笔记过长已截断，完整见 .jm/handoff.md）"
    header = (f"\n\n# 上一次的交接笔记（来自 {HANDOFF_REL}；"
              f"它是上一段工作的结论，优先于你的默认假设，"
              f"但与当前事实冲突时以当前事实为准）\n")
    return header + text
