"""确定性 stub 引擎：循环读行（任务/哨兵 JSON 均可），回显收到的内容。

循环结构模拟真实引擎的交互式会话（读一行答一行，持续存活）。

任务行形如 `@@PI-TASK@@<json>`；必须解析出 json 再回显，不能回显行尾字符——
否则断言 `GOT:task-aaa` 只会命中 AgentProcess.send 自己追加的 `> task-aaa`
本地回显行，永远验证不到引擎是否真的收到并处理了任务。
"""
import json
import sys

SENTINEL = "@@PI-TASK@@"

for line in sys.stdin:
    line = line.strip()
    if line.startswith(SENTINEL):
        raw = line[len(SENTINEL):]
        try:
            task = json.loads(raw)
        except ValueError:
            task = raw
        if isinstance(task, dict):
            task = task.get("task", "")
        print("[agent] GOT:" + str(task), flush=True)
    elif line:
        print("[agent] GOT:" + line[-6:], flush=True)
    else:
        print("[agent] GOT:EMPTY", flush=True)
