"""drain() 环形缓冲溢出：累计口径 n_new 不得大于缓冲实际行数。

旧实现 snapshot[len(snapshot) - n_new:] 在 n_new > len 时负数索引被 Python
当作「从尾部倒数」，静默返回错误的一小段甚至空——GUI 卡顿后聊天流会莫名丢行，
审批提示也可能一起丢，且无任何报错。
"""
import threading
from collections import deque
from pathlib import Path

from app import AgentProcess


def make(maxlen=4000):
    """不启动子进程：只构造实例并喂 drain 依赖的三个字段。"""
    ap = AgentProcess("agent", Path.cwd())
    ap.lines = deque(maxlen=maxlen)
    ap.total = 0
    ap.cursor = 0
    ap.lock = threading.Lock()
    return ap


def push(ap, n):
    """连续编号追加（跨多次调用保持递增，避免标签重复）。"""
    for _ in range(n):
        ap.lines.append("L%d" % ap.total)
        ap.total += 1


def test_drain_never_returns_more_than_buffered():
    ap = make(maxlen=10)
    push(ap, 25)
    got = ap.drain()
    assert len(got) == 10
    assert got == ["L%d" % i for i in range(15, 25)]   # 最新 10 行
    assert ap.cursor == ap.total


def test_drain_after_overflow_returns_newest():
    """读了第一轮后再溢出：必须返回最新行，不能因负索引返回旧/空。"""
    ap = make(maxlen=4000)
    push(ap, 4000)
    assert len(ap.drain()) == 4000
    push(ap, 4500)
    got = ap.drain()
    assert len(got) == 4000
    assert got[0] == "L4500"
    assert got[-1] == "L8499"
    assert ap.cursor == ap.total


def test_drain_incremental_after_overflow():
    """常态：溢出后小步增量，绝不多给也不重复。"""
    ap = make(maxlen=4000)
    push(ap, 7300)
    assert len(ap.drain()) == 4000                    # 一次读走全部 4000 行
    push(ap, 3)
    assert ap.drain() == ["L7300", "L7301", "L7302"]
    assert ap.drain() == []
