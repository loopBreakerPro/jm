"""会话持久化：追加式 JSONL 事件流（参照 Codex rollout 的设计）。

- 只追加、不回写：每条消息变更后 append 一行，崩溃最多丢最后一个未落盘事件；
- 带版本号：加载时校验，版本不兼容直接拒绝而不是猜测迁移；
- resume 重放并分叉：读取原文件重建 messages，后续写入新文件（forked_from 记录
  来源），原始会话不可变——审计与恢复共用同一套机制。
"""
import json
import time
import uuid
from pathlib import Path

import config
from compact import validate_structure
from redact import strip_surrogates

VERSION = 1


def new_session_path(name: str = "agent") -> Path:
    d = Path(config.SESSION_DIR)
    d.mkdir(parents=True, exist_ok=True)
    return d / f"session-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}.jsonl"


def append_event(fp: Path, event: dict) -> None:
    event = strip_surrogates(event)      # 模型输出的 lone surrogate 会让 UTF-8 写盘崩溃
    with open(fp, "a", encoding="utf-8") as f:
        f.write(json.dumps(event, ensure_ascii=False) + "\n")


def write_meta(fp: Path, name: str, forked_from=None, model=None) -> None:
    append_event(fp, {"v": VERSION, "type": "meta", "name": name,
                      "forked_from": str(forked_from) if forked_from else None,
                      "model": model})


def load_session(path):
    """读取会话文件，返回 (meta, messages)。版本不兼容或结构非法则抛 ValueError。
    末行若不是合法 JSON（崩溃残留的半行），忽略并告警而不是拒绝整份会话。"""
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"会话文件不存在: {path}")
    meta, messages = None, []
    lines = [l for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
    for n, line in enumerate(lines, 1):
        try:
            event = json.loads(line)
        except ValueError:
            if n == len(lines):
                print(f"  [session] 末行不完整（疑似崩溃残留），已忽略: {path}")
                break
            raise ValueError(f"第 {n} 行不是合法 JSON，文件可能损坏: {path}")
        if event.get("type") == "meta":
            if meta is not None:
                raise ValueError(f"多处 meta 行: {path}")
            if event.get("v") != VERSION:
                raise ValueError(f"会话版本不兼容（文件 v={event.get('v')}，"
                                 f"当前 v={VERSION}），拒绝加载: {path}")
            meta = event
        elif event.get("type") == "msg":
            messages.append(event["msg"])
        else:
            raise ValueError(f"未知事件类型 {event.get('type')!r}: {path} 第 {n} 行")
    if meta is None:
        raise ValueError(f"缺少 meta 首行: {path}")
    validate_structure(messages)     # 重放前先校验 tool_call 配对完整
    return meta, messages


def latest_session() -> Path:
    """最近一次会话文件；不存在则抛 FileNotFoundError。"""
    d = Path(config.SESSION_DIR)
    files = sorted(d.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not files:
        raise FileNotFoundError("没有任何历史会话")
    return files[0]
