"""评测运行器：任务定义在 evals/tasks/<id>/task.json，独立工作区运行，检查脚本判定。

task.json 字段：
  task           给智能体的任务描述
  setup          初始文件 {文件名: 内容}
  check_command  判定命令（exit 0 = 通过），task 目录里的其他文件会复制进工作区

用法: python eval.py [task_id ...]    # 不带参数跑全部
结果追加到 evals/results.jsonl（pass/fail、耗时、检查输出摘要）。
"""
import os

os.environ.setdefault("TRUST_ENABLE", "0")   # 评测工作区是合成的，跳过信任门

import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

from agent import CodingAgent
from tools import Toolset
from tools import _child_env as tools_child_env

ROOT = Path(__file__).resolve().parent
TASKS = ROOT / "evals" / "tasks"
RUNS = ROOT / "evals" / "runs"
MAX_TURNS = 15


def run_task(task_dir: Path) -> bool:
    spec = json.loads((task_dir / "task.json").read_text(encoding="utf-8"))
    # 同一任务只保留最近 2 次运行目录，避免 evals/runs 无限累积
    for old in sorted(RUNS.glob(f"{task_dir.name}-*"))[:-2]:
        shutil.rmtree(old, ignore_errors=True)
    ws = RUNS / f"{task_dir.name}-{time.strftime('%Y%m%d-%H%M%S')}"
    ws.mkdir(parents=True, exist_ok=True)
    for name, content in (spec.get("setup") or {}).items():
        (ws / name).write_text(content, encoding="utf-8")
    for f in task_dir.iterdir():
        if f.name != "task.json" and f.is_file():
            shutil.copy2(f, ws / f.name)
    print(f"[{task_dir.name}] 运行中 -> {ws}")
    agent = CodingAgent(toolset=Toolset(ws, "main", name=f"eval-{task_dir.name}"),
                        name=f"eval-{task_dir.name}")
    t0 = time.monotonic()
    try:
        agent.run(spec["task"], max_turns=MAX_TURNS)
    finally:
        agent.close()
    r = subprocess.run(spec.get("check_command", "python _check.py"), shell=True,
                       capture_output=True, text=True, cwd=ws, timeout=120,
                       encoding="utf-8", errors="replace",
                       env=tools_child_env())
    rec = {"id": task_dir.name, "pass": r.returncode == 0, "exit": r.returncode,
           "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
           "wall_s": round(time.monotonic() - t0, 1),
           "turns": getattr(agent, "last_turns", 0),
           "run_id": getattr(agent, "_run_id", ""),
           "file_changes": agent.toolset.file_changes,
           "check_out": ((r.stdout or "") + (r.stderr or ""))[:400]}
    with open(ROOT / "evals" / "results.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    print(f"[{task_dir.name}] {'PASS' if rec['pass'] else 'FAIL'}"
          f"（{rec['wall_s']}s，{rec['file_changes']} 次改动）"
          f" 检查输出: {rec['check_out'][:100]!r}")
    return rec["pass"]


def main():
    ids = sys.argv[1:]
    dirs = sorted(TASKS.iterdir()) if not ids else [TASKS / i for i in ids]
    results = {d.name: run_task(d) for d in dirs if d.is_dir()}
    print("\n汇总:", {k: "PASS" if v else "FAIL" for k, v in results.items()})


if __name__ == "__main__":
    main()
