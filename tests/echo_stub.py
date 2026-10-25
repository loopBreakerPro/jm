"""确定性 stub 引擎：循环读行（任务/哨兵 JSON 均可），逐行回显末 6 字符。
循环结构模拟真实引擎的交互式会话（读一行答一行，持续存活）。"""
import sys

for line in sys.stdin:
    line = line.strip()
    tail = line[-6:] if line else "EMPTY"
    print("[agent] GOT:" + tail, flush=True)
