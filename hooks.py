"""用户钩子与权限规则（设计参考 Claude Code 的 hooks / permissions，见其开源仓库
examples/hooks 与 examples/settings）。

两个配置文件都放在 jm 安装目录（不随项目走，避免"恶意仓库带配置"的注入面）：

permissions.json（可选）——按工具名+参数正则的权限规则：
  {"deny": ["\\brm\\b"], "ask": ["run_command:.*git.*"]}
  deny = 一律拦截；ask = 主智能体需人工确认，子代理等同拒绝。
  匹配对象是「工具名 空格 参数JSON」拼接串（如 run_command {"cmd": "dir"}），
  正则按此书写。

hooks.json（可选）——外部命令钩子：
  {"before_tool_call": ["python my_check.py"]}
  钩子从 stdin 读 JSON（agent/tool/args），**退出码 2 = 拦截**（stdout 为原因），
  0 = 放行，其他退出码/超时/启动失败 = **fail-closed 拦截**——Claude Code 的
  CHANGELOG 记录了多次"钩子失败反而放行"的缺陷，这里从第一天就定为 fail-closed。

文件不存在时零开销（不产生任何子进程）。
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import config
from tools import _child_env

# 按 mtime 缓存：每次工具调用都重读盘解析纯属浪费（每次 run 有几十次工具调用）
_cache = {"perm": None, "perm_mtime": None, "hooks": None, "hooks_mtime": None}


def _policy_path() -> Path:
    return Path(config.PI_DIR) / "permissions.json"


def _hooks_path() -> Path:
    return Path(config.PI_DIR) / "hooks.json"


def load_permissions():
    """读取权限规则；文件缺失 = 无规则；JSON 坏 = 忽略并告警
    （permissions 只会增加限制，基线安全由代码层防线兜底，见模块注释）。"""
    f = _policy_path()
    if not f.exists():
        return {"deny": [], "ask": [], "warn": ""}
    try:
        m = f.stat().st_mtime_ns
    except OSError:
        m = None
    if m is not None and _cache["perm_mtime"] == m:
        return _cache["perm"]
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
        pol = {"deny": [str(p) for p in d.get("deny") or []],
               "ask": [str(p) for p in d.get("ask") or []],
               "warn": ""}
    except Exception as e:
        pol = {"deny": [], "ask": [],
               "warn": f"permissions.json 解析失败已忽略（内建防护不受影响）: {e}"}
    _cache["perm"], _cache["perm_mtime"] = pol, m
    return pol


def check_permissions(tool: str, args_str: str):
    """返回 None（放行）或 ("deny"|"ask", 说明)。坏正则跳过该条并附告警。"""
    pol = load_permissions()
    hay = f"{tool} {args_str}"
    for pat in pol["deny"]:
        try:
            if re.search(pat, hay):
                return ("deny", f"匹配 deny 规则: {pat}")
        except re.error:
            continue                      # 坏正则跳过，下方汇总告警
    for pat in pol["ask"]:
        try:
            if re.search(pat, hay):
                return ("ask", pat)
        except re.error:
            continue
    return None


def policy_warning() -> str:
    return load_permissions().get("warn", "")


def load_hooks():
    f = _hooks_path()
    if not f.exists():
        return {}
    try:
        m = f.stat().st_mtime_ns
    except OSError:
        m = None
    if m is not None and _cache["hooks_mtime"] == m:
        return _cache["hooks"]
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
        hooks_cfg = {"before_tool_call": [str(c) for c in d.get("before_tool_call") or []]}
    except Exception:
        hooks_cfg = {}                    # 钩子配置坏 = 当作没有钩子（内建防线仍在）
    _cache["hooks"], _cache["hooks_mtime"] = hooks_cfg, m
    return hooks_cfg


def run_before_tool_call(agent_name: str, tool: str, args_str: str, timeout: int = 10):
    """执行 before_tool_call 钩子。返回 None（放行）或拦截说明字符串。
    fail-closed：非 0 退出码、超时、启动失败一律拦截（见模块注释）。"""
    cmds = load_hooks().get("before_tool_call") or []
    if not cmds:
        return None                       # 无钩子：零开销
    payload = json.dumps({"hook": "before_tool_call", "agent": agent_name,
                          "tool": tool, "args": args_str})
    for cmd in cmds:
        try:
            # 强制 UTF-8：钩子脚本在 cp1252 等非 UTF-8 locale 的机器上
            # print 中文会 UnicodeEncodeError → 退出码非 0 → 被 fail-closed 误拦
            r_kwargs = {"shell": True, "input": payload, "capture_output": True,
                        "text": True, "encoding": "utf-8", "errors": "replace",
                        "timeout": timeout,
                        "env": {**_child_env(), "PYTHONUTF8": "1",
                                "PYTHONIOENCODING": "utf-8"}}
            if sys.platform == "win32":
                r_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            r = subprocess.run(cmd, **r_kwargs)
        except subprocess.TimeoutExpired:
            return f"已被钩子拦截（钩子超时>{timeout}s，fail-closed）: {cmd[:80]}"
        except Exception as e:
            return f"已被钩子拦截（钩子启动失败，fail-closed）: {type(e).__name__}: {e}"
        if r.returncode == 2:
            msg = (r.stdout or "").strip() or "钩子未说明原因"
            return f"已被钩子拦截: {msg[:200]}"
        if r.returncode != 0:
            detail = ((r.stdout or "") + (r.stderr or "")).strip()[:120]
            return (f"已被钩子拦截（钩子退出码 {r.returncode}，fail-closed）: "
                    f"{cmd[:60]} | {detail}")
    return None
