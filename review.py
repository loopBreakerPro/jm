"""代码审查：独立的审查者子代理（强模型 + 只读工具集），对最近的文件改动
做「写/审分离」的自动审查——对冲自写自批的 reward-hacking。

审查清单与原则参考 Claude Code 官方 code-review 插件（其开源仓库
plugins/code-review/commands/code-review.md）的核心设计：
  - 高信号原则：只报告确定的问题（必然编译失败、必然产出错误结果、
    明确的安全缺陷/密钥泄漏），不报风格 nitpick 和猜测性问题；
  - 报告前先读周边源码验证问题真实存在（其"独立验证代理"步骤的折叠版）；
  - 输出结论 PASS / 有问题(N)。

审查结果落盘 reviews/review-<时间>.md 并记入日志。
"""
import json
import re
import time
from pathlib import Path

import config
import journal
from agent import CodingAgent
from redact import strip_surrogates
from tools import Toolset

_REVIEW_DIR = "reviews"

REVIEWER_PROMPT = """你是一个严格的代码审查者（与写代码的代理相互独立）。你只能读代码，不能修改。
审查对象是下面给出的文件改动（unified diff）。

审查原则（高信号——错误报告会浪费作者时间并损害信任）：
- 只报告【确定的问题】：
  1. 必然失败：语法/类型错误、缺失导入、未定义引用；
  2. 必然出错：无论输入如何都会产生错误结果的明确逻辑错误；
  3. 安全缺陷：注入风险、硬编码密钥、越权操作、不安全的反序列化；
  4. 与任务要求直接相悖的实现。
- 不报告：风格偏好、主观改进建议、依赖特定输入的猜测性问题。
- **报告每个问题前，必须先用 read_file/grep 读取相关源码上下文验证它真实存在**
  ——无法验证的问题不要报告。
- 有任务描述时，同时检查实现是否符合任务要求。

输出格式：
1. 按严重度逐条列出问题：【严重】/【一般】/【建议】+ 文件 + 问题描述（引用代码佐证）；
2. 没有问题就明确写"未发现问题"；
3. 最后一行必须是审查结论，格式二选一：
   审查结论: PASS
   审查结论: 有问题(N)   （N 为问题数）"""


def collect_changes(root, max_diffs: int = 30):
    """从步骤日志收集最近的文件改动（path + unified diff）。"""
    f = Path(root) / config.LOG_DIR / "steps.jsonl"
    edits = []
    if not f.exists():
        return edits
    for line in f.read_text(encoding="utf-8").splitlines()[-500:]:
        try:
            rec = json_line(line)
        except ValueError:
            continue
        if rec.get("kind") == "edit" and rec.get("path"):
            edits.append({"path": rec["path"], "agent": rec.get("agent", ""),
                          "diff": rec.get("diff") or ""})
    return edits[-max_diffs:]


def json_line(line: str):
    return json.loads(line)


def run_review(root, model=None, diffs=None, max_turns: int = 10):
    """运行一次审查。返回 {"verdict", "text", "file", "issues"}。"""
    root = Path(root)
    diffs = diffs if diffs is not None else collect_changes(root)
    if not diffs:
        return {"verdict": "PASS", "text": "没有文件改动，无需审查。", "file": None,
                "issues": 0}
    diff_text = "\n\n".join(
        f"### {d['path']}（{d.get('agent', '?')}）\n```diff\n{d['diff']}\n```"
        for d in diffs)
    reviewer = CodingAgent(
        system_prompt=REVIEWER_PROMPT,
        toolset=Toolset(root, "readonly", name="审查者"),
        model=model or config.PLANNER_MODEL,
        name="审查者")
    try:
        verdict_text = reviewer.run(
            "请审查以下文件改动（这些改动尚未经人工复核）。"
            "按你的审查原则逐项检查，报告前先读源码验证。\n\n" + diff_text,
            max_turns=max_turns) or ""
    finally:
        reviewer.close()
    verdict_text = strip_surrogates(verdict_text)
    m = re.search(r"审查结论[:：]\s*(PASS|有问题\((\d+)\))", verdict_text)
    if m:
        verdict = m.group(1)
        n_issues = int(m.group(2)) if m.group(2) else 0
    else:
        # 只在正文没写"未发现问题"时判为有问题：正文出现"有问题(3)"字样不再误计
        verdict = "PASS" if "未发现问题" in verdict_text else "有问题(?)"
        n_issues = 0
    out_dir = root / _REVIEW_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    import uuid
    ts = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]  # 同秒不覆盖
    out_file = out_dir / f"review-{ts}.md"
    out_file.write_text(
        f"# 代码审查 {ts}\n\n结论: {verdict}\n\n{verdict_text}\n",
        encoding="utf-8")
    journal.log_event("审查者", "review", root=root, verdict=verdict,
                      file=str(out_file.name), issues=n_issues)
    return {"verdict": verdict, "text": verdict_text, "file": str(out_file),
            "issues": n_issues}
