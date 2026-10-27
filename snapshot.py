"""编辑快照与撤销：每次工具写/改文件前保存原始字节，--undo 按 LIFO 回滚。

快照保存 base64 原始字节，恢复时原样写回（完整保留 CRLF/BOM/编码）。
新建文件的快照 content 为 null，撤销即删除该文件。目录最多保留最近 100 份。
支持目录级备份（shell 删除前）：整树复制到 snapshots/_dirs/，恢复时先清后还原。
"""
import base64
import json
import shutil
import time
import uuid
from pathlib import Path

import config


def _dir(root) -> Path:
    d = Path(root) / "snapshots"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _evict(root, files):
    """淘汰旧快照记录；目录类快照连同 _dirs/<id>/ 整树备份一起删——否则每次
    shell 删目录都留下孤儿副本（node_modules 这类可达几百 MB，只增不减）。"""
    for f in files:
        try:
            rec = json.loads(f.read_text(encoding="utf-8"))
            if rec.get("kind") == "dir" and rec.get("store"):
                store = _dir(root) / rec["store"]
                shutil.rmtree(store.parent, ignore_errors=True)  # 父级 = _dirs/<id>
        except (OSError, ValueError):
            pass
        try:
            f.unlink()
        except OSError:
            pass


def save(root, rel_path: str, old_bytes):
    """写文件前调用。old_bytes 为 None 表示新建文件。返回快照文件名。"""
    if not config.SNAPSHOT_ENABLE:
        return None
    rec = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "path": rel_path,
           "content": base64.b64encode(old_bytes).decode() if old_bytes is not None else None}
    # 文件名用纳秒时间戳：同一秒内的多个快照也能按时间严格排序（LIFO 撤销依赖此序）
    name = f"{time.time_ns():019d}-{uuid.uuid4().hex[:4]}.json"
    d = _dir(root)
    (d / name).write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
    _evict(root, sorted(d.glob("*.json"))[:-100])   # 只保留最近 100 份
    return name


def save_dir(root, rel_path: str):
    """shell 删除目录前的整树备份（先备份后删除）。返回快照文件名。"""
    if not config.SNAPSHOT_ENABLE:
        return None
    src = Path(root) / rel_path
    if not src.is_dir():
        return None
    did = f"dir-{time.time_ns():019d}-{uuid.uuid4().hex[:4]}"
    dst = _dir(root) / "_dirs" / did / src.name
    dst.mkdir(parents=True, exist_ok=True)
    shutil.copytree(src, dst, dirs_exist_ok=True)
    rec = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "path": rel_path,
           "kind": "dir", "store": f"_dirs/{did}/{src.name}"}
    name = f"{time.time_ns():019d}-{uuid.uuid4().hex[:4]}.json"
    (_dir(root) / name).write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
    _evict(root, sorted(_dir(root).glob("*.json"))[:-100])
    return name


def list_snapshots(root, limit=40):
    """回滚面板的数据源：最近 N 个快照的元数据（时间/文件/内容大小）。
    不返回内容本身——面板只需要概览，如需预览由 restore_snapshot 处理。"""
    d = _dir(root)
    out = []
    for f in sorted(d.glob("*.json"), reverse=True)[:limit]:
        try:
            rec = json.loads(f.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            continue
        out.append({
            "file": rec.get("path", ""),
            "time": rec.get("time", ""),
            "kind": rec.get("kind") or "file",
            "is_new": rec.get("content") is None,
            "snapshot": f.name,
        })
    return out


def count(root) -> int:
    d = _dir(root)
    return len(list(d.glob("*.json")))


def _restore_one(root, f: Path, out: list) -> None:
    """恢复单个快照文件（按 rec 内容还原或删除），并把该快照记录删除。
    损坏/缺失时把说明 append 进 out 而不中断。"""
    try:                                       # 单条损坏不中断整条撤销链
        rec = json.loads(f.read_text(encoding="utf-8"))
        p = Path(root) / rec["path"]
    except (OSError, ValueError, KeyError, TypeError):
        out.append(f"跳过损坏的快照记录 {f.name}")
        return
    if rec.get("kind") == "dir":
        store = _dir(root) / rec["store"]
        if p.exists():
            shutil.rmtree(p)
        if store.is_dir():
            p.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(store, p)
            out.append(f"已还原目录 {rec['path']}（回到 {rec['time']} 之前）")
        else:
            out.append(f"跳过 {rec['path']}（备份存储缺失）")
        shutil.rmtree(store.parent, ignore_errors=True)   # 实体备份一并回收
        f.unlink()
        return
    if rec["content"] is None:
        if p.exists():
            p.unlink()
            out.append(f"已删除 {rec['path']}（撤销新建）")
        else:
            out.append(f"跳过 {rec['path']}（新建文件已不存在）")
    else:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(base64.b64decode(rec["content"]))
        out.append(f"已还原 {rec['path']}（回到 {rec['time']} 之前的内容）")
    f.unlink()


def restore(root, n: int = 1):
    """撤销最近 n 次工具写/改（LIFO），返回描述列表。"""
    files = sorted(_dir(root).glob("*.json"))
    out = []
    for f in files[-n:][::-1]:
        _restore_one(root, f, out)
    return out or ["没有可撤销的快照"]


def restore_names(root, names):
    """按快照文件名精确恢复（测试失败自动回滚用）：只恢复 names 里列出的
    快照，不碰其它快照。返回描述列表。

    必须**倒序**恢复：每个快照记录的是「该次编辑之前」的内容，同一文件连续
    多次编辑时，先恢复旧快照会被后续新快照覆盖，最终停在最后一次编辑前而非
    最早基线。倒序（新→旧）才能逐层回到验证点（与 restore() 的 files[-n:][::-1]
    语义一致）。"""
    out = []
    for name in reversed(names):
        if not name:
            continue
        f = _dir(root) / name
        if f.exists():
            _restore_one(root, f, out)
        else:
            out.append(f"跳过 {name}（快照已不存在，可能已被淘汰）")
    return out or ["没有可恢复的快照"]
