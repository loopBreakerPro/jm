"""独立 Web 引擎启动器：禁止工作区 .env 覆盖部署策略。"""
import os
import runpy
import sys
import threading
import time
from pathlib import Path


def _parent_alive(ppid):
    """探测原父进程是否仍存活。POSIX：父死后子进程重挂到 init/subreaper，
    getppid() 变化即死亡；Windows：ppid 不重挂，用句柄信号态探测（WAIT 失败
    一律按存活处理——探测不了不误杀）。"""
    if os.name != "posix":
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x00100000, False, ppid)   # SYNCHRONIZE
        if not h:
            return True
        try:
            return k32.WaitForSingleObject(h, 0) != 0  # 0=已终止
        finally:
            k32.CloseHandle(h)
    return os.getppid() == ppid


def _watch_parent(interval=2.0):
    """父进程（uvicorn/桌面宿主）死后引擎自动退出：宿主机直跑 uvicorn 被
    SIGKILL/崩溃/终端关闭时，带 API_KEY 的引擎不再以孤儿身份滞留宿主机
    （app.py 的 start_new_session 让引擎脱离进程组，killpg 够不到它；compose
    部署另有 init + cgroup 兜底，这里是直跑路径的保险）。"""
    try:
        ppid = os.getppid()
    except OSError:
        return
    if ppid <= 1:            # 已由 init/容器直接启动（无父可监视）
        return
    if os.name != "posix":
        import ctypes
        k32 = ctypes.windll.kernel32
        if not k32.OpenProcess(0x00100000, False, ppid):
            return                      # 句柄打不开（权限等）：不监视，优雅降级

    def loop():
        while True:
            time.sleep(interval)
            try:
                if not _parent_alive(ppid):
                    os._exit(1)         # 父已死，管道状态无意义，直接退出
            except OSError:
                os._exit(1)

    threading.Thread(target=loop, daemon=True).start()


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in ("agent", "team"):
        raise SystemExit("invalid engine")
    mode = sys.argv[1]
    os.environ["JM_WEB_ENGINE"] = "1"
    _watch_parent()
    import config
    config._load_dotenv = lambda _path: None
    sys.argv = [mode + ".py"] + sys.argv[2:]
    runpy.run_path(str(Path(__file__).with_name(mode + ".py")), run_name="__main__")


if __name__ == "__main__":
    main()
