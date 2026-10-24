"""JSONL 步骤日志：记录每步工具调用与任务收尾的元数据，供排障/回放/后续评测。

只记事件与元数据（时间、代理、工具、参数摘要、耗时、输出规模、状态），
字符串字段一律经 redact() 脱敏——日志是给人看的，不是第二个敏感数据面。
"""
import json
import time
from pathlib import Path

import config
from redact import redact


def log_event(agent: str, kind: str, **fields) -> None:
    if not config.STEP_LOG:
        return
    log_dir = Path(config.LOG_DIR)
    log_dir.mkdir(parents=True, exist_ok=True)
    rec = {"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "agent": agent, "kind": kind}
    for k, v in fields.items():
        rec[k] = redact(v) if isinstance(v, str) else v
    with open(log_dir / "steps.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
