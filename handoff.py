"""交接笔记（handoff）：把"干到哪了、为什么这么干、下一步"变成结构化事实。

动机：上下文压缩是有损的——被折叠的组只剩占位符，"方案B 为什么被否决"
这类设计决策会彻底消失，模型几小时后可能重蹈覆辙（Codex 转向 handoff 范式
解决的正是这个问题）。

设计（关键是**不额外花钱、不依赖模型自觉**）：
  1. 规则兜底：压缩发生前/任务结束时，引擎用已有结构化数据生成草稿
     （目标、已改动文件、被拒绝的操作、最后一段总结）——纯规则，永远有内容；
  2. 模型维护：提示词要求它在关键节点更新 .jm/handoff.md 的「失败方案及原因」
     等语义信息（它本来就在写总结，顺手即可）；
  3. 自动摘录：任务正常结束时，把模型最终回答的前 300 字写进
     .jm/handoff-notes.md 的标记块——纯规则、零额外调用，专门兜住
     "为什么否决方案 B"这类规则拼装拿不到的自然语言结论；
     标记块可重复替换，绝不覆盖用户/模型手写的其余内容；
  4. 注入：新会话/恢复时把最近一份 handoff 注入系统提示，接续上下文。
"""
import time
from pathlib import Path

import config
from redact import redact, strip_surrogates

HANDOFF_REL = ".jm/handoff.md"
LEGACY_HANDOFF_REL = ".pi/handoff.md"      # 改名前的目录，仅读取兼容
NOTES_REL = ".jm/handoff-notes.md"
AUTO_BEGIN = "<!-- jm:auto-summary:begin -->"
AUTO_END = "<!-- jm:auto-summary:end -->"
AUTO_MAX_CHARS = 300
MAX_INJECT_CHARS = 2000


def path_for(root) -> Path:
    return Path(root) / HANDOFF_REL


def read(root) -> str:
    """读交接笔记：优先 .jm/，旧项目回退 .pi/（改名兼容）。
    UnicodeDecodeError 是 ValueError 不是 OSError——记事本存成 GBK 的 handoff.md
    属于预期输入，按空笔记处理而不是让启动/收尾崩溃。"""
    for rel in (HANDOFF_REL, LEGACY_HANDOFF_REL):
        p = Path(root) / rel
        try:
            if p.exists():
                return p.read_text(encoding="utf-8", errors="replace")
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
                  redact(strip_surrogates(extra_notes.strip()))[:1200], ""]
    return "\n".join(lines)


def write(root, content: str) -> Path:
    p = path_for(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    # 保留上一版，便于回溯
    if p.exists():
        try:
            prev = p.read_text(encoding="utf-8", errors="replace")
            if prev.strip():
                (p.parent / "handoff.prev.md").write_text(prev, encoding="utf-8")
        except (OSError, ValueError):
            pass
    p.write_text(content.rstrip() + "\n", encoding="utf-8")
    return p


def notes_path(root) -> Path:
    return Path(root) / NOTES_REL


def append_auto_summary(root, text: str, max_chars: int = AUTO_MAX_CHARS):
    """把模型最终回答的前 max_chars 字写进交接笔记扩充文件的自动摘要块。

    幂等：重复调用替换同一标记块，不会越写越长；手写内容原样保留在块外。
    内容为空则跳过（返回 None），失败不抛出（笔记是增强，不能影响主流程）。
    """
    try:
        body = " ".join(strip_surrogates(text or "").split())
        body = redact(body)[:max_chars].strip()
        if not body:
            return None
        p = notes_path(root)
        old = p.read_text(encoding="utf-8") if p.exists() else ""
        old = strip_surrogates(old)
        ts = time.strftime("%Y-%m-%d %H:%M")
        block = (f"{AUTO_BEGIN}\n## 自动摘要（模型最终回答摘录，{ts}）\n"
                 f"{body}\n{AUTO_END}")
        if AUTO_BEGIN in old and AUTO_END in old:
            before = old.split(AUTO_BEGIN, 1)[0].rstrip()
            after = old.split(AUTO_END, 1)[1].strip()
            new = (before + "\n\n" if before else "") + block + \
                  ("\n\n" + after if after else "")
        else:
            new = (old.rstrip() + "\n\n" if old.strip() else "") + block
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text(new.rstrip() + "\n", encoding="utf-8")
        tmp.replace(p)                      # 原子替换：半写状态不会被读到
        return p
    except Exception:
        return None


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
