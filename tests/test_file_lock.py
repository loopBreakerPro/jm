"""_file_lock 的并发语义：同 key 互斥、不同 key 并行、用完后不留条目。

引擎是长寿进程（Web 演示版常驻），锁表若只增不减，就是按文件数无限增长的内存泄漏。
"""
import threading
import time
from pathlib import Path

import tools


def _run(fn, n=12):
    threads = [threading.Thread(target=fn) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()


def test_same_path_is_mutually_exclusive(tmp_path):
    p = tmp_path / "a.py"
    inside, peak, guard = 0, 0, threading.Lock()

    def work():
        nonlocal inside, peak
        with tools._file_lock(p):
            with guard:
                inside += 1
                peak = max(peak, inside)
            time.sleep(0.01)
            with guard:
                inside -= 1

    _run(work, 12)
    assert peak == 1
    assert tools._file_locks == {}          # 全部释放后不留条目


def test_case_insensitive_same_key(tmp_path):
    """同一文件的不同大小写必须映射到同一把锁（Windows 语义）。"""
    inside, peak, guard = 0, 0, threading.Lock()

    def work(upper):
        nonlocal inside, peak
        with tools._file_lock(Path(str(tmp_path / "A.PY") if upper else str(tmp_path / "a.py"))):
            with guard:
                inside += 1
                peak = max(peak, inside)
            time.sleep(0.01)
            with guard:
                inside -= 1

    threads = [threading.Thread(target=work, args=(i % 2 == 0,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert peak == 1
    assert tools._file_locks == {}
