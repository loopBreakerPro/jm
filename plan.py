"""计划（Plan Mode）的数据模型：受保护、可校验、可续跑的「人机契约」。

设计要点：
  · 计划是**结构化 JSON**（`.jm/plan.json`），不是自由文本里的标签——
    工具通道写入 + 服务端校验，才能当契约用；
  · **每次提交完整列表**（对齐 Codex 的 update_plan 语义）：不维护增量/id 映射；
  · 状态枚举 pending / in_progress / completed / blocked；最多一个 in_progress；
    blocked 必须给出 reason——它是**交给人的信号**，不是让模型自己糊弄过去的状态；
  · 计划文件受保护：只能由 update_plan 工具写，write_file/edit_file 一律拒绝；
  · approved 标记落盘：模式切换"原子化"，崩了重启也知道计划已获批准。
"""
import json
import os
import time
from pathlib import Path

STATUSES = ("pending", "in_progress", "completed", "blocked")
PLAN_REL = ".jm/plan.json"
LEGACY_PLAN_REL = ".pi/plan.json"         # 改名前的目录，仅读取兼容
MAX_STEPS = 30
MAX_STEP_CHARS = 300
MAX_REASON_CHARS = 200


class PlanError(ValueError):
    """计划不合法（缺步骤/状态非法/in_progress 多于一个等）。"""


def plan_path(root) -> Path:
    return Path(root) / PLAN_REL


def load(root):
    """读计划：优先 .jm/plan.json，旧项目回退 .pi/plan.json。"""
    for rel in (PLAN_REL, LEGACY_PLAN_REL):
        p = Path(root) / rel
        if not p.exists():
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        if isinstance(data, dict) and data.get("steps"):
            steps = data["steps"]
            # 半写/手改损坏的计划按不存在处理（render/progress 直接取键会崩，
            # --execute-plan 启动即 traceback、contract_text 让每轮系统提示组装崩溃）
            if (not isinstance(steps, list)
                    or not all(isinstance(s, dict) and s.get("step") for s in steps)):
                continue
            for i, s in enumerate(steps, 1):  # 缺省字段补齐（手改文件常见）
                s.setdefault("id", i)
                s.setdefault("status", "pending")
            data["steps"] = steps
            return data
    return None


def save(root, plan) -> Path:
    p = plan_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    plan = dict(plan)
    plan["version"] = 1
    plan["updated"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    tmp = p.with_suffix(".json.tmp")      # 原子替换：崩溃不会留下半个 plan.json
    tmp.write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)
    return p


def normalize(steps, goal=None):
    """把模型给的列表规范化为合法计划；不合法抛 PlanError（不静默修正）。"""
    if not isinstance(steps, list) or not steps:
        raise PlanError("steps 必须是非空数组（每步含 step 字段）")
    if len(steps) > MAX_STEPS:
        raise PlanError(f"计划最多 {MAX_STEPS} 步（当前 {len(steps)}）")
    out, seen_in_progress = [], 0
    for i, item in enumerate(steps, 1):
        if isinstance(item, str):
            item = {"step": item}
        if not isinstance(item, dict):
            raise PlanError(f"第 {i} 步格式非法（应为对象或字符串）")
        text = str(item.get("step") or "").strip()
        if not text:
            raise PlanError(f"第 {i} 步缺少 step 描述")
        status = str(item.get("status") or "pending").strip()
        if status not in STATUSES:
            raise PlanError(f"第 {i} 步状态非法: {status!r}（可选 {STATUSES}）")
        if status == "in_progress":
            seen_in_progress += 1
        step = {"id": i, "step": text[:MAX_STEP_CHARS], "status": status}
        if status == "blocked":
            reason = str(item.get("reason") or "").strip()
            if not reason:
                raise PlanError(f"第 {i} 步标记 blocked 时必须给出 reason"
                                f"（卡在哪、需要什么人工介入）")
            step["reason"] = reason[:MAX_REASON_CHARS]
        out.append(step)
    if seen_in_progress > 1:
        raise PlanError(f"最多一个步骤可以是 in_progress（当前 {seen_in_progress} 个）")
    return {"version": 1, "goal": (goal or "").strip()[:400], "steps": out,
            "approved": False}


def update(root, steps, goal=None):
    """完整替换计划（保留已有 approved/首次 goal，除非显式给出）。"""
    prev = load(root) or {}
    plan = normalize(steps, goal=goal if goal is not None else prev.get("goal", ""))
    plan["approved"] = bool(prev.get("approved"))
    save(root, plan)
    return plan


def approve(root) -> bool:
    plan = load(root)
    if not plan:
        raise PlanError("没有可批准的计划")
    plan["approved"] = True
    save(root, plan)
    return True


def progress(plan):
    if not plan:
        return 0, 0
    total = len(plan.get("steps") or [])
    done = sum(1 for s in plan.get("steps") or [] if s.get("status") == "completed")
    return done, total


def is_complete(plan) -> bool:
    done, total = progress(plan)
    return bool(total) and done == total


def blocked_steps(plan):
    """被标记为 blocked 的步骤（引擎据此立即停下、交给人处理）。"""
    return [s for s in (plan or {}).get("steps") or []
            if s.get("status") == "blocked"]


def has_blocked(plan) -> bool:
    return bool(blocked_steps(plan))


def current_step(plan):
    for s in (plan or {}).get("steps") or []:
        if s.get("status") == "in_progress":
            return s
    for s in (plan or {}).get("steps") or []:
        if s.get("status") == "pending":
            return s
    return None


def render(plan, marks=True):
    """人类可读渲染（CLI 打印 / 系统提示注入共用）。"""
    if not plan:
        return "（无计划）"
    icon = {"pending": "☐", "in_progress": "◐", "completed": "☑", "blocked": "⛔"} \
        if marks else \
           {"pending": "[ ]", "in_progress": "[>]", "completed": "[x]", "blocked": "[!]"}
    done, total = progress(plan)
    lines = [f"计划（{done}/{total} 完成）" + (f" 目标: {plan['goal']}" if plan.get("goal") else "")]
    for s in plan.get("steps") or []:
        line = f"  {icon.get(s.get('status'), '?')} {s.get('id', '?')}. {s.get('step', '')}"
        if s.get("status") == "blocked" and s.get("reason"):
            line += f"（阻塞: {s['reason']}）"
        lines.append(line)
    return "\n".join(lines)


def contract_text(root) -> str:
    """供系统提示注入的契约文本（仅 exec 模式使用；限量）。"""
    plan = load(root)
    if not plan:
        return ""
    head = ("\n\n# 已批准的执行计划（契约：按步骤推进，用 update_plan 更新状态；"
            "未全部 completed 前不要收工）\n")
    if has_blocked(plan):
        head += ("注意：已有步骤被标记为 blocked——引擎会立即停止并等待人工介入，"
                 "不要假装完成，也不要绕过该步骤继续后续工作。\n")
    head += ("规则：遇到无法自行解决的外部依赖（缺密钥/权限/需求矛盾），"
             "把该步标为 blocked 并在 reason 里写清楚需要什么人工介入。\n")
    return head + render(plan, marks=False)[:2500]
