"""计划（Plan Mode）的数据模型：受保护、可校验、可续跑的「人机契约」。

设计要点：
  · 计划是**结构化 JSON**（`.jm/plan.json`），不是自由文本里的标签——
    工具通道写入 + 服务端校验，才能当契约用；
  · **每次提交完整列表**（对齐 Codex 的 update_plan 语义）：不维护增量/id 映射；
  · 状态枚举 pending / in_progress / completed；最多一个 in_progress，completed 不可回退；
  · 计划文件受保护：只能由 update_plan 工具写，write_file/edit_file 一律拒绝；
  · approved 标记落盘：模式切换"原子化"，崩了重启也知道计划已获批准。
"""
import json
import time
from pathlib import Path

STATUSES = ("pending", "in_progress", "completed")
PLAN_REL = ".jm/plan.json"
LEGACY_PLAN_REL = ".pi/plan.json"         # 改名前的目录，仅读取兼容
MAX_STEPS = 30
MAX_STEP_CHARS = 300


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
            return data
    return None


def save(root, plan) -> Path:
    p = plan_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    plan = dict(plan)
    plan["version"] = 1
    plan["updated"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    p.write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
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
        out.append({"id": i, "step": text[:MAX_STEP_CHARS], "status": status})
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
    icon = {"pending": "☐", "in_progress": "◐", "completed": "☑"} if marks else \
           {"pending": "[ ]", "in_progress": "[>]", "completed": "[x]"}
    done, total = progress(plan)
    lines = [f"计划（{done}/{total} 完成）" + (f" 目标: {plan['goal']}" if plan.get("goal") else "")]
    for s in plan.get("steps") or []:
        lines.append(f"  {icon.get(s['status'], '?')} {s['id']}. {s['step']}")
    return "\n".join(lines)


def contract_text(root) -> str:
    """供系统提示注入的契约文本（仅 exec 模式使用；限量）。"""
    plan = load(root)
    if not plan:
        return ""
    return ("\n\n# 已批准的执行计划（契约：按步骤推进，用 update_plan 更新状态；"
            "未全部 completed 前不要收工）\n" + render(plan, marks=False)[:2500])
