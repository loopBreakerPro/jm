"""JSONL 步骤日志：记录每步工具调用与任务收尾的元数据，供排障/回放/后续评测。

只记事件与元数据（时间、代理、工具、参数摘要、耗时、输出规模、状态），
字符串字段一律经 redact() 脱敏——日志是给人看的，不是第二个敏感数据面。
超过 LOG_ROTATE_MB（默认 10MB）自动轮转为 steps.jsonl.1。
"""
import json
import os
import threading
import time
from pathlib import Path

import config
from redact import redact, strip_surrogates

# 全局写锁：只读工具并行执行后，多个线程会同时 log_event；JSONL 追加与
# 轮转（os.replace）必须串行，否则单行交错、轮转丢日志。
_write_lock = threading.Lock()


def cleanup_old_files(root, days: int = None):
    """保留期清理：删除 sessions/logs/snapshots 下超过 days 天未修改的文件。
    mtime 判定保证活跃文件（正在追加的会话/日志）天然安全；默认关闭
    （config.RETENTION_DAYS=0）。"""
    days = config.RETENTION_DAYS if days is None else days
    if days <= 0:
        return []
    cutoff = time.time() - days * 86400
    removed = []
    for d in (Path(root) / "sessions", Path(root) / "logs", Path(root) / "snapshots"):
        if not d.exists():
            continue
        for f in d.rglob("*"):
            try:
                if f.is_file() and f.stat().st_mtime < cutoff:
                    f.unlink()
                    removed.append(str(f))
            except OSError:
                pass                                 # 单文件失败不影响整体
    return removed


def log_event(agent: str, kind: str, root=None, **fields) -> None:
    if not config.STEP_LOG:
        return
    # root 缺省时回退 CWD（CLI 下 cwd=项目根，行为不变）；GUI 等进程内调用
    # 必须传 root——否则事件写进 GUI 目录而非项目，review/cleanup 都读不到
    log_dir = (Path(root) / config.LOG_DIR) if root else Path(config.LOG_DIR)
    log_dir.mkdir(parents=True, exist_ok=True)
    fp = log_dir / "steps.jsonl"
    rec = {"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "agent": agent, "kind": kind}
    for k, v in fields.items():
        rec[k] = strip_surrogates(redact(v)) if isinstance(v, str) else v
    with _write_lock:
        try:
            if fp.exists() and fp.stat().st_size > config.LOG_ROTATE_MB * 1024 * 1024:
                rotated = log_dir / "steps.jsonl.1"
                if rotated.exists():
                    rotated.unlink()
                os.replace(fp, rotated)
        except OSError:
            pass
        try:
            with open(fp, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except OSError:
            # 日志被另一进程独占（Windows 常见）：吞掉——日志失败不能被
            # 当成工具执行失败喂回模型，否则已成功的写操作会被重试
            pass
