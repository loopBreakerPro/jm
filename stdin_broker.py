"""stdin 分发器：单一读取线程，把输入分派给「任务」或「审批」或「追加指令」。

问题（已取证）：引擎只在任务结束后才读 stdin，所以运行中用户发的话会被**排队**，
等当前任务跑完才变成下一个任务——任务栈因此失控（用户"帮我运行起来啊"→"就行了"
→"能用 java 吗"，排成三个任务，每个都带着膨胀的历史继续跑）。

解决：一个后台线程独占读 stdin，按语义分派：
  · 审批等待中（_confirm 在阻塞）→ y/n 交给审批；
  · 任务运行中 → 作为「追加指令」注入当前对话（提示模型调整而不是重开任务）；
  · 空闲 → 作为下一个任务。

安全要点：只允许**一个**读者（避免 input() 与线程抢 stdin 造成丢输入）；
审批优先（y/n 永远当答案，不当任务文本）。
"""
import queue
import sys
import threading

_lock = threading.Lock()
_broker = None


class Broker:
    def __init__(self, stream=None):
        self.stream = stream if stream is not None else sys.stdin
        self.lines = queue.Queue()
        self._guidance = queue.Queue()
        self._closed = False
        self._t = threading.Thread(target=self._pump, daemon=True)
        self._t.start()

    # ---------- 读线程 ----------

    def _pump(self):
        try:
            for line in self.stream:
                self.lines.put(line.rstrip("\r\n"))
        except Exception:
            pass
        finally:
            self._closed = True

    # ---------- 对外接口 ----------

    def next_task(self, prompt: str = "\n任务> "):
        """取下一行作为任务（空闲时使用）。EOF 返回 None。"""
        print(prompt, end="", flush=True)
        line = self._get()
        return line

    def ask(self, prompt: str) -> bool:
        """审批询问：等一行 y/n。非 y/n 的行视为「追加指令」暂存，不当作答案。"""
        print(prompt, end="", flush=True)
        while True:
            line = self._get()
            if line is None:
                return False                      # EOF：安全默认（拒绝）
            ans = line.strip().lower()
            if ans in ("y", "yes"):
                return True
            if ans in ("n", "no", ""):
                return False
            self._guidance.put(line)              # 不是答案 → 留作追加指令

    def ask_free(self, prompt: str) -> str:
        """自由文本审批（逐块接受/拒绝用）：读一行，返回原始文本（不含换行）。
        EOF 返回 None；空行返回 ""（调用方按默认处理）。"""
        print(prompt, end="", flush=True)
        line = self._get()
        if line is None:
            return None
        return line.strip()

    def drain_guidance(self):
        """取出任务运行期间用户追加的指令（非审批答案）。"""
        out = []
        while True:
            try:
                out.append(self._guidance.get_nowait())
            except queue.Empty:
                break
        while True:                               # 直接排队进来的行也可能是追加指令
            try:
                line = self.lines.get_nowait()
            except queue.Empty:
                break
            ans = line.strip().lower()
            if ans in ("y", "yes", "n", "no"):
                continue                          # 孤立的审批答案：忽略
            out.append(line)
        return out

    def poll_guidance(self):
        """非阻塞取出一条运行中指令（工具执行期间「打断」用）。先 _guidance 再
        lines，只取一条、不一次性清空——剩余留给收尾的 drain_guidance 当 follow-up。
        无指令返回 None；孤立审批答案忽略并返回 None。"""
        try:
            return self._guidance.get_nowait()
        except queue.Empty:
            pass
        try:
            line = self.lines.get_nowait()
        except queue.Empty:
            return None
        ans = line.strip().lower()
        if not ans or ans in ("y", "yes", "n", "no"):
            return None     # 空行（误按回车）与孤立审批答案一样不算打断指令：
        return line         # 返回非 None 即有真实指令，两个消费方口径才一致

    def _get(self):
        while True:
            try:
                return self.lines.get(timeout=0.2)
            except queue.Empty:
                if self._closed:
                    try:
                        return self.lines.get_nowait()
                    except queue.Empty:
                        return None


def start(stream=None):
    """启动（幂等）。仅由 CLI 入口调用——库用法/测试不自动启动。"""
    global _broker
    with _lock:
        if _broker is None:
            _broker = Broker(stream)
        return _broker


def active() -> bool:
    return _broker is not None


def get():
    return _broker
