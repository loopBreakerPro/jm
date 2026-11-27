"""生产流量分析：把 logs/steps.jsonl 与 evals/results.jsonl 变成持续评估信号。

实验室式的一次性基准测不到生产失败模式（复合错误、级联、漂移）；本工具基于
真实使用流量做过程级聚合——每次跑完真实任务后执行 `python analyze.py`，
看的不只是"结果对不对"，还有"过程里哪里在坏"。

用法: python analyze.py
"""
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

LOG = Path("logs/steps.jsonl")
EVALS = Path("evals/results.jsonl")


def _load(path: Path):
    if not path.exists():
        return []
    out = []
    for l in path.read_text(encoding="utf-8").splitlines():
        if not l.strip():
            continue
        try:
            out.append(json.loads(l))
        except ValueError:
            continue                     # 崩溃残留的半行：跳过，不让整个报告崩掉
    return out


def report(log_path=LOG, evals_path=EVALS) -> str:
    events = _load(Path(log_path))
    runs, cmds = {}, []
    tokens_in = tokens_out = cost = edits = 0
    tool_counter = Counter()
    for e in events:
        kind = e.get("kind")
        if kind == "run_end":
            runs[e.get("run_id") or e.get("agent", "?")] = e
            tokens_in += e.get("tokens_in", 0) or 0
            tokens_out += e.get("tokens_out", 0) or 0
            cost += e.get("cost_usd", 0) or 0
        elif kind == "cmd":
            cmds.append(e)
            tool_counter["run_command"] += 1
        elif kind == "tool":
            tool_counter[e.get("tool", "?")] += 1
        elif kind == "edit":
            edits += 1

    lines = ["== 任务（按 run_id 去重，最新状态）=="]
    status = Counter(r.get("status", "?") for r in runs.values())
    lines.append(f"  总数 {len(runs)}，状态分布 {dict(status)}")
    abnormal = sorted(rid for rid, r in runs.items()
                      if r.get("status") not in ("done", None))
    if abnormal:
        lines.append(f"  ⚠ 未正常完成的 run_id: {', '.join(abnormal[:10])}"
                     f"{' 等' if len(abnormal) > 10 else ''}——对照 sessions/ 复盘失败链")

    lines.append("== 命令过程信号（生产失败模式聚合并持续观测）==")
    signals = {
        "拦截": sum(1 for c in cmds if c.get("result") == "refused"),
        "假成功": sum(1 for c in cmds if c.get("fake_ok")),
        "幂等警示": sum(1 for c in cmds if c.get("streak")),
        "超时": sum(1 for c in cmds if c.get("result") == "timeout"),
        "环境错误": sum(1 for c in cmds if c.get("result") == "env"),
        "代码错误": sum(1 for c in cmds if c.get("result") == "code"),
    }
    lines.append(f"  命令 {len(cmds)} 次：" + "，".join(f"{k} {v}" for k, v in signals.items()))
    hot = [f"{k}={v}" for k, v in signals.items() if v]
    if hot:
        lines.append(f"  ⚡ 关注: {', '.join(hot)}（持续观测，突增即漂移信号）")
    lines.append(f"  文件编辑 {edits} 次；工具调用 Top5: {tool_counter.most_common(5)}")
    lines.append(f"== 资源 ==\n  tokens 入 {tokens_in:,} / 出 {tokens_out:,}，"
                 f"成本估算 ${cost:.4f}")

    evals = _load(Path(evals_path))
    if evals:
        lines.append("== 评测（持续通过率与趋势）==")
        by_id = defaultdict(list)
        for e in evals:
            tid = e.get("id")
            if tid is None:
                continue
            by_id[tid].append(e)
        for tid, rs in sorted(by_id.items()):
            rate = sum(1 for r in rs if r.get("pass")) / len(rs)
            lines.append(f"  {tid}: {sum(1 for r in rs if r.get('pass'))}/{len(rs)}"
                         f" 通过（{rate:.0%}），最近一次 "
                         f"{'PASS' if rs[-1].get('pass') else 'FAIL'}")
        recent, older = evals[-5:], evals[:-5]
        if older:
            r_rate = sum(1 for e in recent if e.get("pass")) / len(recent)
            o_rate = sum(1 for e in older if e.get("pass")) / len(older)
            trend = "持平" if abs(r_rate - o_rate) < 1e-9 else ("上升" if r_rate > o_rate else "下降")
            lines.append(f"  趋势：最近 5 次 {r_rate:.0%} vs 更早 {o_rate:.0%} → {trend}")
            if trend == "下降":
                lines.append("  ⚠ 通过率下降——漂移信号：对照 git log 最近改动逐项回测")
    return "\n".join(lines)


def main():
    print(report())


if __name__ == "__main__":
    sys.exit(main())
