"""智能体的工具集：读、写、精确编辑、执行命令、检索、仓库总览。

Toolset（工具集）按角色实例化，所有路径都被限制在该实例的根目录内，
这是子代理之间"互不干扰"的物理保证：
  main     主智能体：项目目录全部权限，危险操作需人工确认
  worker   子代理：只能访问自己的 workspace/worker-N，危险操作直接拦截
  readonly 只读：仅 read / glob / grep / repo_map

运行时防护：
  - 命令：独立进程组 + 超时杀整个进程树；网络开关与白名单；危险命令清单
    （rm -rf、任何 git push、curl|sh、chmod 777、写 /etc、动 ~/.ssh 等）；
    依赖变更（pip/npm install）main 角色需确认；
  - 编辑：.py 写入前语法校验（不合法不落盘）；二进制/超大文件拦截；
    修改已有测试文件需审批（防"改测试凑通过"）；换行符/BOM 保持
    （避免整文件被标记为改动）；mtime 冲突检测（外部修改后要求重读）；
    覆盖已存在文件前必须先 read_file；写入内容做密钥扫描告警；
  - REFUSAL_MARKERS：所有拒绝/审批记录的输出特征，compact.py 据此永不压缩。
"""
import ast
import contextlib
import difflib
import fnmatch
import html as _htmllib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from collections import deque
from pathlib import Path

import config
import journal
import snapshot
from redact import redact, scan_secrets

# glob/grep/repo_map 搜索时跳过的目录（含运行产物：会话/日志/快照，防噪音与误泄）
IGNORE_DIRS = {".git", ".hg", ".svn", "node_modules", "__pycache__",
               ".venv", "venv", ".idea", ".vscode", "dist", "build", ".pytest_cache",
               "sessions", "logs", "snapshots"}

# 只读工具白名单：这些工具无副作用（不写文件、不改状态），可在同一轮内并发执行。
# 写工具（write_file/edit_file/run_command/update_plan 等）不在此列，严格串行。
READONLY_TOOLS = frozenset({
    "read_file", "glob_files", "grep", "repo_map", "find_symbol", "web_fetch",
})


def _module_of(rel: str) -> str:
    """posix 相对路径（.py）→ 模块点分名。__init__.py 归并到其包。"""
    base = rel[:-3]
    if base.endswith("/__init__"):
        base = base[:-len("/__init__")]
    return base.replace("/", ".")


def _package_of(rel: str) -> str:
    """文件所在包的点分名（顶层模块返回空串）。"""
    parts = rel.split("/")
    return ".".join(parts[:-1])


def _resolve_imports(node, rel: str) -> list:
    """把一个顶层 Import/ImportFrom 节点解析为「绝对模块名」列表。

    相对导入（from . / from ..）按文件所在包折算。from X import y 同时记 X
    （包/父模块）与 X.y（子模块候选）——否则改动 myapp/utils.py 无法被测试文件
    里的 `from myapp import utils` 反向命中（此前只记 myapp，会漏掉 utils）。"""
    out = []
    if isinstance(node, ast.Import):
        out.extend(a.name for a in node.names)
        return out
    level = node.level
    if level == 0:                       # 绝对导入：from a.b import c
        if node.module:
            out.append(node.module)
            for a in node.names:
                if a.name != "*":
                    out.append(f"{node.module}.{a.name}")
        return out
    parts = _package_of(rel).split(".") if _package_of(rel) else []
    up = level - 1                       # level 1=当前包，2=上一级包…
    base_parts = parts[:max(0, len(parts) - up)]
    base = ".".join(base_parts)
    if node.module:
        full = f"{base}.{node.module}" if base else node.module
        out.append(full)
        for a in node.names:
            if a.name != "*":
                out.append(f"{full}.{a.name}")
    else:                                # from . import x：x 是当前包内的子模块
        for a in node.names:
            if a.name != "*":
                n = f"{base}.{a.name}" if base else a.name
                out.append(n)
                if base:                 # 包本身也记（from . import x 触发 __init__）
                    out.append(base)
    return out

# 需要确认（main）/拦截（worker）的危险命令。
# rm -rf 类用前瞻匹配"递归+强删"组合（开关任意顺序/合并/分离均可命中，
# 堵住 rm -fr / rm -r -f / -R -F 的旁路）；rd/del 的 /s /q 开关同理不要求相邻
DANGEROUS_CMD = re.compile(
    r"rm\s+-rf"
    r"|\brm\b(?=[^\n&|;]*\s-\w*r)(?=[^\n&|;]*\s-\w*f)"          # rm 同时带 -r/-f（任意形式）
    r"|\brm\b(?=[^\n&|;]*\s--recursive\b)(?=[^\n&|;]*\s--force\b)"
    r"|\b(?:rd|rmdir)\b(?=[^\n&|;]*\s/s\b)"
    r"|\bdel\b(?=[^\n&|;]*\s/[sq]\b)"
    r"|format\s+[a-z]:"
    r"|git\s+reset\s+--hard"
    r"|git\s+push\b"                                   # 任何 push 都需审批，不自动 push
    r"|git\s+(rebase|cherry-pick|filter-branch|stash\s+drop)\b"   # 不改写历史
    r"|Remove-Item\s+.*-Recurse"
    r"|(curl|wget)[^|]*\|\s*(ba)?sh\b"                  # 下载脚本直接执行
    r"|(iwr|invoke-webrequest)[^|;]*\|\s*iex\b|invoke-expression"
    r"|chmod\s+(-R\s+)?777"
    r"|>\s*/etc/|tee\s+/etc/"                          # 写系统配置
    r"|\.ssh[/\\]|id_rsa|authorized_keys"              # 动 SSH 密钥
    r"|>\s*\.git[/\\]"                                  # 重定向写 .git 内部
    r"|(?<![\w.\-])(type|cat|more|less)\s+\.env(?![\w.\-])"   # shell 读凭据文件
    r"|>\s*\.env(?![\w.\-])"                            # shell 写凭据文件
    r"|docker\s+(rm|rmi|volume\s+rm|volume\s+prune|container\s+prune|system\s+prune|network\s+rm)\b"
    r"|docker\s+(exec|run)\b[^&|]*\b(DROP\s+(DATABASE|TABLE)|TRUNCATE|DELETE\s+FROM|UPDATE\s+\S+\s+SET)\b"
    r"|\b(mysql|psql|sqlcmd|redis-cli)\b[^&|]*\b(DROP\s+(DATABASE|TABLE)|TRUNCATE|FLUSHALL|FLUSHDB)\b",
    re.IGNORECASE,
)

# git 全局选项前缀（git -C dir push 原本会绕过 \bgit\s+push\b 的相邻匹配）
_GIT_GLOBAL_OPTS = re.compile(
    r"(?i)\bgit\s+(?:-c\s+\S+\s+|-C\s+\S+\s+|--no-pager\s+)+")

# 独立出现的环境变量导出命令（dump 全部环境变量，可能带出密钥）。
# 锚定行首：避免误伤 "python -m venv env" 这类以 env 结尾的正常命令；
# 加 MULTILINE：多行命令（echo x\nset）里换行后的 set 也能命中，防绕过
_ENV_DUMP = re.compile(r"(?i)^\s*(set|env|printenv)\s*$", re.MULTILINE)

# 灾难性回溯（ReDoS）特征：连续量词（a++/a**）或「带量词的组/字符类后紧跟量词」
# （如 (a+)+、([a-z]+)*）。re 无超时参数，search_history 用它对用户正则做启发式拦截
_RE_DOS = re.compile(r"[+*{]\s*[+*]|\([^()]*[+*][^()]*\)\s*[+*{]|\[[^\]]*[+*][^\]]*\]\s*[+*{]")


def _glob_seg_rx(seg: str) -> str:
    """单个路径段（不含 /）的 glob → 正则：* ? 与 [...] 同 fnmatch，其余字面。"""
    buf = []
    i = 0
    while i < len(seg):
        c = seg[i]
        if c == "*":                       # 段内 ** 等价 *（同 pathlib < 3.13）
            buf.append("[^/]*")
            while i + 1 < len(seg) and seg[i + 1] == "*":
                i += 1
        elif c == "?":
            buf.append("[^/]")
        elif c == "[":
            j = seg.find("]", i + 1)
            if j > i + 1:                  # 非空字符类原样搬运（! → 否定），同 fnmatch.translate
                body = seg[i + 1:j]
                if body.startswith("!"):
                    body = "^" + body[1:]
                elif body.startswith("^"):
                    body = "\\" + body     # 字面 ^，防被当否定
                buf.append("[" + body + "]")
                i = j
            else:                          # 未闭合/空类按字面
                buf.append("\\[")
        else:
            buf.append(re.escape(c))
        i += 1
    return "".join(buf)


def _glob_to_rx(pattern: str):
    """glob 模式 → 从左侧锚定的编译正则；失败（如 [[ 未闭合吃掉后续段）返回 None。
    Path.match 是从右侧锚定，不能用于相对路径匹配——这里与 pathlib.glob 语义对齐：
    ** 独立成段时匹配零层或多层目录，段内 * ? 不跨 /。"""
    segs = pattern.replace("\\", "/").split("/")
    out, need_sep = [], False
    for k, seg in enumerate(segs):
        if need_sep:
            out.append("/")
        if seg == "**":
            if k == len(segs) - 1:
                out.append(".+")           # 尾段 **：其后任意深层
                need_sep = False
            else:
                out.append("(?:[^/]+/)*")  # 中段：零层或多层，已含尾分隔符
                need_sep = False
                continue
        else:
            try:
                out.append(_glob_seg_rx(seg))
            except re.error:
                return None
            need_sep = True
        if k == len(segs) - 1:
            need_sep = False
    return re.compile("".join(out))

# shell 删除命令（del/rd/rm/Remove-Item）：目标先整树备份，实现"先备份后删除"
_DELETE_RE = re.compile(
    r"(?i)(?:^|[\s&|])(?:del|erase|rm|rd|rmdir|remove-item)\s+([^&|]+)")

# 测试运行命令（触发改动摘要与 reward-hacking 检查）
_TEST_RUN_RE = re.compile(
    r"(?i)\b(pytest|unittest|python\s+-m\s+unittest|python\s+-m\s+pytest|npm\s+(run\s+)?test|"
    r"cargo\s+test|go\s+test|mvn\s+test|gradle\s+test)\b")

# 依赖变更（main 角色需确认；worker 在自己目录内装依赖是常规操作）
_INSTALL_CMD = re.compile(
    r"(?i)\b(pip3?|python\s+-m\s+pip|npm|yarn|pnpm|poetry|uv)\b[^\n]*\b(install|add)\b")

# 涉及网络的命令（ALLOW_NETWORK=0 时拦截，白名单除外）
NETWORK_CMD = re.compile(
    r"(?i)\b(curl|wget|ping|ssh|scp|sftp|ftp|telnet|nslookup|dig"
    r"|iwr|invoke-webrequest|invoke-restmethod)\b"
    r"|\bpip\s+(install|download)\b|\bpython\s+-m\s+pip\s+(install|download)\b"
    r"|\b(uv|poetry)\s+\w*\s*(install|add)\b"
    r"|\bnpm\s+(install|i|ci)\b|\b(yarn|pnpm)\s+(add|install)\b"
    r"|\bgit\s+(clone|pull|push|fetch)\b")

# 安装类命令与其默认源：默认源在 NET_ALLOW 白名单内则放行
_INSTALLERS = ((r"\bpip\b|\bpoetry\b|\buv\b", "pypi.org"),
               (r"\bnpm\b|\byarn\b|\bpnpm\b", "registry.npmjs.org"))

# 命令中出现的 URL（白名单按主机精确匹配，阻断 ?ref=pypi.org 这类子串穿透）
_URL_RE = re.compile(r"https?://([^/\s'\"<>]+)")

# 模型驱动的子进程要剔除的敏感环境变量（防 print(os.environ) 把密钥打进上下文）
_SENSITIVE_ENV = re.compile(r"(?i)(api.?key|secret|token|passwd|password"
                            r"|credential|private.?key)")

# shell 输出重定向目标（> / >>，含无空格形式如 echo x>f）：越界拒绝、界内先快照，
# 堵住绕过路径沙箱和快照的通道
_REDIRECT_RE = re.compile(r">{1,2}\s*([^\s|&<>()\"']+)")
_DEVICE_NAMES = {"NUL", "CON", "PRN", "AUX", "LPT1"}


def _child_env():
    """构造子进程环境：剔除名称含密钥特征的变量（ENV_ALLOW 可显式豁免）。"""
    keep = {s.strip().upper() for s in config.ENV_ALLOW if s.strip()}
    return {k: v for k, v in os.environ.items()
            if k.upper() in keep or not _SENSITIVE_ENV.search(k)}

# 测试文件特征：修改已有测试文件需审批（防"改测试凑通过"）
_TEST_FILE = re.compile(
    r"([\\/])(tests?|__tests__)([\\/])"
    r"|test_[^\\/]+\.py$|[^\\/]+_test\.py$|conftest\.py$"
    r"|\.(spec|test)\.(ts|tsx|jsx|js|mjs)$",
    re.IGNORECASE)

# 命令输出里的环境错误特征（区别于代码错误：前者不该让模型乱改源码）
_ENV_ERR = re.compile(
    r"ModuleNotFoundError|ImportError|No module named"
    r"|不是内部或外部命令|not recognized as (an? )?(internal|external)"
    r"|address already in use|EADDRINUSE|端口.*被占用"
    r"|Permission denied|拒绝访问|No such file or directory",
    re.IGNORECASE)

# 假成功特征：退出码 0 但输出含错误关键词（HTTP 200 ≠ 业务成功）
_FAKE_OK = re.compile(r"(?i)\b(error|failed|failure|traceback|exception|fatal)\b")

# 审批/拒绝/越权记录的输出特征：命中任意一条的工具结果永不压缩（compact.py 引用）
REFUSAL_MARKERS = (
    "用户拒绝了该命令",
    "已拦截：子代理无权执行危险命令",
    "已拦截：网络访问被禁用",
    "已拦截：子代理不得修改已有测试文件",
    "用户拒绝修改测试文件",
    "已被外部修改",                # mtime 冲突：安全拒绝，防止覆盖他人改动
    "受保护路径",                   # .git/sessions/logs/自身源码：不可变事实，禁止改写
    "凭据文件",                     # .env：读写都拦，防 API Key 进上下文
    "重定向目标越界",               # shell 重定向写出根目录：路径沙箱拒绝
    "被权限规则拦截",               # permissions.json deny/ask
    "已被钩子拦截",                 # 用户钩子 fail-closed 拦截
    "路径越界",
)

# 受保护路径（相对工具集根目录）：
# - .env 读写全拦（凭据独立存储：密钥应放系统环境变量，不放工作区）
# - .git/、sessions/、logs/ 禁写（不可变事实：版本库内部、会话记录、审计日志）
# - jm 自身源码禁写（防"自我解除防护"：改掉 tools.py 里的拦截规则）
_ENV_FILE = re.compile(r"(?<![\w.\-])\.env(?![\w.\-])")     # 不匹配 .env.example / x.env
_WRITE_BLOCKED = (re.compile(r"^\.git([/\\]|$)"),
                  re.compile(r"^sessions(/|$)"),
                  re.compile(r"^logs(/|$)"),
                  re.compile(r"^snapshots(/|$)"),
                  # 计划契约/交接笔记：引擎生成，工具不得改写（新旧目录都保护）
                  re.compile(r"^\.(jm|pi)/plan\.json$"),
                  re.compile(r"^\.(jm|pi)/handoff\.md$"))
_SELF_SOURCES = {"agent.py", "team.py", "tools.py", "compact.py", "config.py",
                 "session.py", "journal.py", "redact.py", "diagnose.py",
                 "snapshot.py", "trust.py", "hooks.py", "mcp.py", "review.py",
                 "handoff.py", "stdin_broker.py", "plan.py", "sandbox.py",
                 "app.py"}
# jm 自身安装目录（引擎源码所在目录）：requirements.txt 仅在此目录内受保护，
# 普通项目的依赖清单应可正常更新（避免反向误伤）
_ENGINE_DIR = Path(__file__).resolve().parent

_BOM = b"\xef\xbb\xbf"


def _guard_path(root: Path, p: Path, writing: bool):
    """受保护路径检查（模块级，Toolset 与 team.integrate 共用）：不可变事实
    （.git/会话/审计日志）与凭据（.env）。独立于模型输出的硬性规则。"""
    rel = p.relative_to(root).as_posix()
    if _ENV_FILE.search(rel):
        return ("凭据文件 .env 禁止通过工具读写（密钥应放系统环境变量，"
                "不放工作区），本次操作已拒绝")
    if writing:
        if any(rx.search(rel) for rx in _WRITE_BLOCKED):
            return f"受保护路径，禁止修改: {rel}（版本库内部/会话/审计日志是不可变事实）"
        if config.PROTECT_SELF:
            # 只在 jm 自身源码目录内保护：按文件名匹配会误伤用户项目里
            # 同名文件（app.py/config.py 是超常见文件名）
            if p.name in _SELF_SOURCES and root.resolve() == _ENGINE_DIR:
                return (f"受保护路径: {p.name} 是智能体自身源码，禁止修改"
                        f"（防止自我解除防护；确需改造本体时设 PROTECT_SELF=0）")
            if p.name == "requirements.txt" and root.resolve() == _ENGINE_DIR:
                return (f"受保护路径: requirements.txt 是智能体自身依赖清单，禁止修改"
                        f"（防止自我解除防护；确需改造本体时设 PROTECT_SELF=0）")
    return None


def split_hunks(diff_lines):
    """把 unified diff 按 @@ 分段拆成 hunk 列表。每个 hunk = {"header", "body"}。
    header 是 @@ ... @@ 行，body 是其后到下一个 @@ 前的所有行。"""
    hunks = []
    cur = None
    for line in diff_lines:
        if line.startswith("@@"):
            if cur:
                hunks.append(cur)
            cur = {"header": line, "body": []}
        elif cur is not None:
            cur["body"].append(line)
        # @@ 之前的 ---/+++ 文件头行忽略（不属任何 hunk）
    if cur:
        hunks.append(cur)
    return hunks


def _cap_hunks(hunks, max_lines=300):
    """截断 hunks 用于 GUI 展示：大文件重写时 diff 有几千行，若全量塞进
    @@PI-DIFF@@ 会打成一条超长 stdout 行（GUI 解析/渲染负担）。保留 hunk 结构
    （header + 前若干 body 行），超出预算的丢弃；仅用于展示，不影响 apply_hunks
    的完整 hunks。"""
    out, budget = [], max_lines
    for h in hunks:
        if budget <= 0:
            break
        body = h["body"][:budget]
        out.append({"header": h["header"], "body": body})
        budget -= len(body)
    return out


def apply_hunks(old_text: str, new_text: str, hunks: list, sel: str):
    """按用户选择应用部分 hunks：从 old_text 出发，只应用选中 hunk 的变更。

    用 hunk header 的 ``@@ -old_start,old_count @@`` 行号（1-based）精确重建：
    选中 hunk 用「context 行 + 新增行」替换原文件对应区间（删除行随之丢弃），
    未选中的 hunk 保持原样。这样行序天然正确——不再用「从 new_text 反推」的
    内容匹配（旧实现用首条 context 行当锚点，删除行会插错位置、打乱行序）。
    返回应用后的文本；sel 非法或 header 无法解析返回 None。"""
    try:
        s = sel.strip().lower()
        if s in ("", "all", "a", "y", "yes"):
            return new_text
        chosen = {int(x) - 1 for x in re.split(r"[,\s]+", s) if x}
    except ValueError:
        return None
    if not chosen or any(i < 0 or i >= len(hunks) for i in chosen):
        return None
    if chosen == set(range(len(hunks))):
        return new_text                       # 全选 = 原样
    result = (old_text or "").splitlines()
    # 解析每个 hunk 的 old 起始行与行数（unified diff 行号 1-based）
    parsed = []
    for idx, h in enumerate(hunks):
        m = re.match(r"@@ -(\d+)(?:,(\d+))? ", h["header"])
        if not m:
            return None                       # header 解析不了 → 放弃，宁可不写错
        old_start = int(m.group(1))
        old_count = int(m.group(2)) if m.group(2) else 1
        parsed.append((idx, old_start, old_count, h))
    # 从后往前（old_start 降序）处理，前面的改动不干扰后面 hunk 的行号
    for idx, old_start, old_count, h in sorted(parsed, key=lambda x: x[1],
                                               reverse=True):
        if idx not in chosen:
            continue
        # context(空格)与新增(+)行保留，删除(-)行丢弃；切片赋值长度可不等
        replacement = [l[1:] for l in h["body"] if l[:1] in (" ", "+")]
        start = old_start - 1
        result[start:start + old_count] = replacement
    return "\n".join(result)


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """禁自动重定向：web_fetch 必须手动逐跳复检 SSRF，不能靠 urlopen 静默跟随
    （否则公网白名单域一跳 302 到 169.254.169.254 / 内网就直通）。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _confirm(prompt: str) -> bool:
    """审批确认：yolo 自动批准；GUI 模式走 stdin_broker。

    非 TTY（GUI/管道）下必须打印含 [y/N] 的提示行——GUI 的审批横幅靠输出里的
    [y/N] 文本触发（app.py 的 _APPROVAL_MARK 检测）。旧版在这里置空 prompt
    （ask("")），导致 [y/N] 不出现、横幅永不亮、引擎静默阻塞看起来像卡死。"""
    if config.APPROVAL_MODE == "yolo":
        return True
    import stdin_broker
    if stdin_broker.active():
        if _is_tty():
            return stdin_broker.get().ask(prompt)
        # 非 TTY：只打印第一行（含 [y/N] 与必要说明），避免把多行说明和输入
        # 提示符 "> " 打进聊天流；第一行足以让 GUI 检测到 awaiting
        first = prompt.splitlines()[0] if prompt else ""
        return stdin_broker.get().ask(first + "\n")
    return input(prompt).strip().lower() in ("y", "yes")


def _is_tty() -> bool:
    """是否真实终端（决定事件用纯文本还是协议行）。"""
    try:
        import sys
        return bool(sys.stdout.isatty())
    except Exception:
        return False


def _kill_tree(pid: int) -> None:
    """杀掉整个进程树（shell=True 时 subprocess 只杀外层 shell，孙进程会残留）。"""
    try:
        if os.name == "nt":
            kwargs = {"capture_output": True}
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], **kwargs)
        else:
            import signal
            os.killpg(os.getpgid(pid), signal.SIGKILL)
    except Exception:
        pass


def _win_kernel32():
    """kernel32（显式声明 64 位 HANDLE 原型——windll 默认按 32 位 int 截断句柄）。"""
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    k32.SetInformationJobObject.restype = wintypes.BOOL
    k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                            wintypes.LPVOID, wintypes.DWORD]
    k32.AssignProcessToJobObject.restype = wintypes.BOOL
    k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    return k32


def _win_ntdll():
    import ctypes
    from ctypes import wintypes
    ntd = ctypes.WinDLL("ntdll")
    ntd.NtResumeProcess.restype = ctypes.c_long       # NTSTATUS
    ntd.NtResumeProcess.argtypes = [wintypes.HANDLE]
    return ntd


def _windows_job_handle(mem_bytes: int):
    """创建带 PROCESS_MEMORY_LIMIT 的 Job Object；失败返回 None（优雅降级为无限制）。
    附带 KILL_ON_JOB_CLOSE：宿主退出时残留子进程一并清理，不留孤儿。"""
    try:
        import ctypes
        from ctypes import wintypes

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [(n, ctypes.c_ulonglong) for n in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

        class BASIC_LIMIT(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong),
                        ("PerJobUserTimeLimit", ctypes.c_longlong),
                        ("LimitFlags", wintypes.DWORD),
                        ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t),
                        ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t),
                        ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class EXTENDED_LIMIT(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", BASIC_LIMIT),
                        ("IoInfo", IO_COUNTERS),
                        ("ProcessMemoryLimit", ctypes.c_size_t),
                        ("JobMemoryLimit", ctypes.c_size_t),
                        ("PeakProcessMemoryUsed", ctypes.c_size_t),
                        ("PeakJobMemoryUsed", ctypes.c_size_t)]

        job_limit_process_memory = 0x100
        job_limit_kill_on_close = 0x2000
        job_object_extended = 9

        k32 = _win_kernel32()
        h = k32.CreateJobObjectW(None, None)
        if not h:
            return None
        info = EXTENDED_LIMIT()
        info.BasicLimitInformation.LimitFlags = (
            job_limit_process_memory | job_limit_kill_on_close)
        info.ProcessMemoryLimit = mem_bytes
        if not k32.SetInformationJobObject(
                h, job_object_extended, ctypes.byref(info), ctypes.sizeof(info)):
            k32.CloseHandle(h)
            return None
        return h
    except Exception:
        return None


class Toolset:
    _PY_INDEX_CAP = 300          # 符号索引最多解析的 py 文件数
    _SYMS_PER_FILE = 12          # repo_map 每文件最多列出的符号数
    _SYM_FILE_CAP = 200_000      # 超大 py 文件不进符号索引（解析慢、信息密度低）

    def __init__(self, root, role: str = "main", name: str = "agent"):
        self.root = Path(root).resolve()
        self.role = role
        self.name = name
        self.file_changes = 0        # 成功的写/改文件次数（供预算与打转检测读取）
        self.successful_cmds = 0     # exit_code=0 的命令次数
        self.write_attempts = 0      # 写/改尝试次数（含失败：活跃度信号，防误杀修复流程）
        self.cmd_attempts = 0        # 命令执行尝试次数（含失败）
        self.read_keys = set()       # 已探索集合（读文件/搜索模式）：分析型任务的活跃信号
        self.refusal_log = []        # 被拒绝/被拦截的操作（交接笔记要记住，别再试）
        self.changed_paths = set()   # 本次会话成功写/改的文件（防 reward-hacking 可见性）
        self.reported_changes = set()  # 已在"测试运行摘要"里报告过的文件
        self._cmd_streak = None      # (命令, 连续次数)：重复副作用幂等警示依据
        self._seen = {}
        self._py_index_cache = {}    # rel -> {"mtime","symbols","imports"}（ast 符号索引）
        self._py_index_lock = threading.Lock()   # 只读并行下，_py_index 缓存写入串行化
        self._bg_tasks = {}          # task_id -> {"proc","cmd","out"}（后台任务）
        self._bg_lock = threading.Lock()
        self._bg_seq = 0
        self.verify_state = None     # {"framework","verified_at"}（惰性探测，见 verify）
        self._edit_snapshots = []    # 与 file_changes 对齐的快照名列表（回滚未验证编辑用）
        self._diag_state = {}        # rel_path -> 诊断文本（未解决诊断，收尾闸门兜底用）
        self._extra_ignores = self._load_gitignore()
        self._venv_names = None      # 含 pyvenv.cfg 的目录（相对 posix 路径），懒加载缓存
        self._walk_cache = None      # (monotonic 时间戳, [(Path, rel), ...])，见 _iter_files

    def _load_gitignore(self):
        """读取根目录 .gitignore（naive：不支持 ! 取反和 **，仅按模式匹配路径段）。"""
        gi = self.root / ".gitignore"
        pats = []
        if gi.exists():
            for line in gi.read_text(encoding="utf-8", errors="ignore").splitlines():
                line = line.strip()
                if line and not line.startswith(("#", "!")):
                    pats.append(line.rstrip("/"))
        return pats

    def _venv_dirnames(self):
        """含 pyvenv.cfg 标记的目录集合（相对 posix 路径）。懒加载一次并缓存：
        IGNORE_DIRS 只硬编码 venv/.venv 两个名字，而虚拟环境目录名任意
        （学生常用 env/、uv 用 .venv/）——本仓 venv 恰好叫 env/ 时，几千个
        site-packages 文件会混进 glob/grep 结果。rglob 全树找一次标记文件
        （一次 os 级遍历，之后走缓存）。"""
        if self._venv_names is None:
            found = set()
            try:
                for cfg in self.root.rglob("pyvenv.cfg"):
                    found.add(cfg.parent.relative_to(self.root).as_posix())
            except OSError:
                pass
            self._venv_names = found
        return self._venv_names

    # ---------- 内部辅助 ----------

    def _safe_path(self, path: str) -> Path:
        """把路径解析到本工具集的根目录内，拒绝越界访问（含符号链接逃逸）。"""
        p = Path(path)
        p = (self.root / p).resolve() if not p.is_absolute() else p.resolve()
        if p != self.root and self.root not in p.parents:
            raise PermissionError(
                f"路径越界（{self.name} 只能访问 {self.root} 内的文件）: {path}")
        return p

    @staticmethod
    def _truncate(text: str, limit: int = config.OUTPUT_LIMIT) -> str:
        if len(text) <= limit:
            return text
        half = limit // 2
        return (text[:half]
                + f"\n...[输出过长，中间已截断，原文共 {len(text)} 字符]...\n"
                + text[-half:])

    def _searchable(self, p: Path) -> bool:
        """glob/grep/repo_map 是否应扫描该路径（忽略目录 + .gitignore + venv + 凭据文件）。
        .env 在此排除：防 grep 把密钥原文搜进上下文（read_file 有更明确的拦截提示）。"""
        ignored = IGNORE_DIRS | ({"workspace"} if self.role == "main" else set())
        if set(p.parts) & ignored:
            return False
        rel = p.relative_to(self.root).as_posix()
        if _ENV_FILE.search(rel):
            return False
        for vdir in self._venv_dirnames():       # pyvenv.cfg 标记的虚拟环境（名字任意）
            if rel.startswith(vdir + "/"):
                return False
        for pat in self._extra_ignores:
            if (fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch(rel, pat + "/*")
                    or any(fnmatch.fnmatch(part, pat) for part in rel.split("/"))):
                return False
        return True

    def _check_glob_scope(self, pattern: str):
        """glob/grep 的搜索范围越界（如 ../*）给友好拒绝，避免 _searchable 的
        relative_to 抛出难懂的裸 ValueError。"""
        try:
            base = Path(pattern) if Path(pattern).is_absolute() else self.root / pattern
            norm = base.resolve()
        except OSError:
            return None
        if norm != self.root and self.root not in norm.parents:
            return f"搜索范围越界（只能在 {self.root} 内）: {pattern}"
        return None

    # ---------- 命令防护 ----------

    @staticmethod
    def _is_dangerous(cmd: str) -> bool:
        if DANGEROUS_CMD.search(cmd) or _ENV_DUMP.search(cmd):
            return True
        # git 全局选项归一后再匹配一次：git -C x push / git -c k=v push 不再绕过
        flat = _GIT_GLOBAL_OPTS.sub("git ", cmd)
        return flat != cmd and bool(DANGEROUS_CMD.search(flat))

    def _net_allowed(self, cmd: str) -> bool:
        hosts = [h.rsplit("@", 1)[-1].split(":")[0].lower()      # 去 user@ 与端口
                 for h in _URL_RE.findall(cmd)]
        if hosts:     # 出现 URL 时按主机匹配（等值或子域），不回退子串匹配
            return all(any(h == e.lower() or h.endswith("." + e.lower())
                           for e in config.NET_ALLOW if e) for h in hosts)
        for s in config.NET_ALLOW:
            if s and s in cmd:
                return True
        for rx, host in _INSTALLERS:     # 安装类命令：默认源在白名单内则放行
            if re.search(rx, cmd) and host in config.NET_ALLOW:
                return True
        return False

    def _network_guard(self, cmd: str):
        if config.ALLOW_NETWORK or not NETWORK_CMD.search(cmd):
            return None
        if self._net_allowed(cmd):
            return None
        return ("已拦截：网络访问被禁用（ALLOW_NETWORK=0）。如确需联网或安装依赖，"
                "请在 .env 配置 NET_ALLOW 白名单或设 ALLOW_NETWORK=1。")

    def _guard_test_file(self, p: Path):
        """修改已有测试文件：main 需人工确认，worker 直接拦截（防'改测试凑通过'）。"""
        if not p.exists() or not _TEST_FILE.search(str(p)):
            return None
        if self.role == "worker":
            return ("已拦截：子代理不得修改已有测试文件（防止'改测试凑通过'）。"
                    "请新建测试文件，或在报告中说明需要人工处理。")
        if not _confirm(f"⚠ 即将修改已有测试文件 {p.name}，确认？[y/N]\n> "):
            return "用户拒绝修改测试文件，未执行"
        return None

    def _mtime_conflict(self, p: Path):
        """读取之后文件被外部改过（用户手改/其他进程）就拒绝写入，避免覆盖。"""
        if p in self._seen and p.exists() and p.stat().st_mtime_ns != self._seen[p]:
            return (f"文件 {p.name} 自上次读取后已被外部修改。为避免覆盖他人改动，"
                    f"请重新 read_file 确认最新内容后再编辑")
        return None

    def _diff_review(self, p, old_text, new_text):
        """落盘前展示 diff 并要求主代理确认。非 main 角色自动通过。

        除整体确认外，支持「逐块接受/拒绝」：diff 按 hunk 拆分编号，用户在
        审批应答里输入要**接受**的 hunk 编号（如 `1,3` 或 `all` 或 `n`），
        引擎据此只应用选中的 hunks。返回 (status, partial_text)：
        status 为 "" 表示全量接受、非空字符串为拒绝原因、None 表示部分接受
        （partial_text 为应用选中 hunks 后的内容）。"""
        if self.role != "main":
            return "", new_text
        diff_lines = list(difflib.unified_diff(
            (old_text or "").splitlines(), new_text.splitlines(),
            fromfile="a/" + str(p.name), tofile="b/" + str(p.name)))
        if not diff_lines:
            return "", new_text
        na = sum(1 for l in diff_lines if l.startswith("+") and not l.startswith("+++"))
        nd = sum(1 for l in diff_lines if l.startswith("-") and not l.startswith("---"))
        summary = f"+{na}/-{nd}"
        hunks = split_hunks(diff_lines)
        full = "\n".join(diff_lines)
        if not _is_tty():
            payload = json.dumps({"file": str(p.name), "added": na,
                                  "deleted": nd, "preview": full[:2000],
                                  "hunks": _cap_hunks(hunks)},
                                 ensure_ascii=False)
            print("@@PI-DIFF@@" + payload, flush=True)
        else:
            body = "\n".join(f"[hunk {i}] {h['header']}\n" + "\n".join(h["body"])
                             for i, h in enumerate(hunks, 1))
            print(self._truncate(
                f"  [{self.name}] diff {p.name}: {summary}\n{body}"))
        # 多 hunk 时提示可逐块；单 hunk 直接整体确认
        if len(hunks) > 1:
            sel = self._ask_hunks(p, summary, len(hunks))
            if sel is None:
                self._note_refusal(f"用户拒绝 diff: {p.name}（{summary}）")
                return f"用户拒绝本次改动: {p.name}（{summary}；可调整后重试）", None
            if sel == "all":
                return "", new_text                # 全量接受
            partial = apply_hunks(old_text, new_text, hunks, sel)
            if partial is None:
                return f"无效的块号选择: {sel}（应为 1..{len(hunks)} 的数字，逗号分隔）", None
            return None, partial                   # 部分接受
        if not _confirm(f"⚠ 即将修改 {p.name}（{summary}），确认？[y/N]\n"):
            self._note_refusal(f"用户拒绝 diff: {p.name}（{summary}）")
            return f"用户拒绝本次改动: {p.name}（{summary}；可调整后重试）", None
        return "", new_text

    def _ask_hunks(self, p, summary, n_hunks):
        """多 hunk 的逐块审批：返回 "all"（全接受）、"1,3"（接受指定块）、
        None（拒绝）。yolo 模式自动全接受。

        非 TTY（GUI/管道）没有自由文本输入通道（GUI 只有 y/n 审批按钮），
        退化为**整体确认**：走 _confirm 打印 [y/N] 让 GUI 检测到 awaiting 并
        弹审批按钮，y=全接受、n=拒绝——否则引擎会阻塞在 ask_free 读 stdin、
        界面像卡死，用户发的消息还会被当成块号吃掉。TTY 下才支持逐块选择。"""
        if config.APPROVAL_MODE == "yolo":
            return "all"
        if not _is_tty():
            if _confirm(f"⚠ 即将修改 {p.name}（{summary}，{n_hunks} 块），确认？[y/N]\n"):
                return "all"
            return None
        prompt = (f"⚠ 修改 {p.name}（{summary}，{n_hunks} 块）："
                  f"输入要接受的块号（如 1,3），all/回车=全部，n=拒绝 [all]\n")
        import stdin_broker
        if stdin_broker.active():
            ans = stdin_broker.get().ask_free(prompt)
        else:
            ans = input(prompt)
        if ans is None:
            return None                        # EOF
        a = ans.strip().lower()
        if a in ("n", "no"):
            return None
        if a in ("", "all", "a", "y", "yes"):
            return "all"
        return a

    def _guard_paths(self, p: Path, writing: bool):
        """受保护路径：不可变事实（.git/会话/审计日志）与凭据（.env）。
        这是独立于模型输出的硬性规则，模型说什么都不能越过。"""
        return _guard_path(self.root, p, writing)

    # ---------- 文件读写（换行符/BOM/编码保持） ----------

    # 解码尝试顺序：UTF-8 严格解码失败再试 GBK（中文 Windows 的 GBK 源文件
    # 不再产生 U+FFFD 丢字）；都失败按 UTF-8 宽松解（二进制已被 _file_guard 拦截）
    _FALLBACK_ENCODINGS = ("utf-8", "gbk")

    @staticmethod
    def _read_text_meta(p: Path):
        """返回 (text, meta)：meta 记录 BOM/换行风格/原始编码，写回时原样保持——
        GBK 源文件被编辑后仍是 GBK，不会被静默写成 UTF-8 丢字。"""
        raw = p.read_bytes()
        bom = raw.startswith(_BOM)
        data = raw[3:] if bom else raw
        enc = None
        for candidate in Toolset._FALLBACK_ENCODINGS:
            try:
                text = data.decode(candidate)
                enc = candidate
                break
            except UnicodeDecodeError:
                continue
        if enc is None:
            text, enc = data.decode("utf-8", "replace"), "utf-8"
        return text, {"bom": bom, "crlf": "\r\n" in text, "enc": enc}

    @staticmethod
    def _write_text_meta(p: Path, text: str, meta: dict) -> None:
        """按原有 BOM/换行风格/编码写回；新文件统一 LF、无 BOM、UTF-8。
        新内容超出原编码表示范围（如 GBK 文件加入 emoji）→ 整文件升级为 UTF-8：
        宁可转码也不静默丢字，读回时自动识别。"""
        if meta.get("crlf"):
            text = text.replace("\r\n", "\n").replace("\n", "\r\n")
        enc = meta.get("enc") or "utf-8"
        try:
            data = text.encode(enc)
        except (UnicodeEncodeError, LookupError):
            data = text.encode("utf-8")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(_BOM + data if meta.get("bom") else data)

    @staticmethod
    def _py_check(p: Path, text: str) -> None:
        """写入前语法校验：不合法就不落盘，让模型改对了再写入。"""
        if p.suffix.lower() != ".py":
            return
        try:
            compile(text, str(p), "exec")
        except SyntaxError as e:
            raise ValueError(f"语法校验未通过（未写入）：第 {e.lineno} 行 {e.msg}；请修正后重试")

    @staticmethod
    def _closest_edit_hint(text: str, old: str) -> str:
        """old_string 未命中时，用首行探针在文件里找最接近的片段，附到报错里。
        省模型一次 read_file 往返（对长上下文任务是实打实的 token 节省）。
        阈值 0.6，命中才提示——避免噪声。"""
        try:
            probe = next((ln for ln in old.splitlines() if ln.strip()), "")
            if not probe:
                return ""
            lines = text.splitlines()
            match = difflib.get_close_matches(probe, lines, n=1, cutoff=0.6)
            if not match:
                return ""
            lineno = lines.index(match[0]) + 1
            return f"是否想编辑的是第 {lineno} 行附近（相似片段）？"
        except Exception:
            return ""

    def _file_guard(self, p: Path, for_edit: bool):
        """二进制一律拒；编辑时超大文件拒（读取由 read_file 自行提示分段）。"""
        if not p.exists():
            return None
        with open(p, "rb") as f:
            if b"\x00" in f.read(8192):
                return f"二进制文件，不支持文本工具处理: {p.name}"
        if for_edit and p.stat().st_size > 2_000_000:
            return (f"文件过大（{p.stat().st_size // 1024}KB），"
                    f"请用 grep 定位后小范围 edit_file，或分段处理")
        return None

    def _log_edit(self, path: Path, old: str, new: str) -> None:
        """编辑落盘后的两件事：journal 记 diff（脱敏、截断，供审查/回放）；
        非 TTY 时发 @@PI-EDIT@@ 协议行（GUI 渲染成「编辑 <文件> +N -N」紧凑列表）。"""
        full = list(difflib.unified_diff(
            old.splitlines(), new.splitlines(), lineterm="", n=1))
        journal.log_event(self.name, "edit", root=self.root, path=path.name,
                          diff="\n".join(full[:40]))
        if _is_tty():
            return                      # 终端已有工具调用行，不再重复刷一行
        added = sum(1 for l in full if l.startswith("+") and not l.startswith("+++"))
        deleted = sum(1 for l in full if l.startswith("-") and not l.startswith("---"))
        try:
            shown = path.relative_to(self.root).as_posix()
        except ValueError:
            shown = path.name
        payload = json.dumps({"file": shown, "added": added, "deleted": deleted},
                             ensure_ascii=False)
        print(config.EDIT_SENTINEL + payload, flush=True)

    def _diagnose_after_edit(self, p: Path) -> str:
        """编辑落盘后的静态诊断回灌（对标 LSP 诊断）：检测明显错误并附加到
        工具返回，让模型立刻看到「这里可能写错了」而不是等测试暴露。诊断只是
        增强——任何异常都不影响编辑主流程，也不阻断写入。诊断结果同时记入
        _diag_state，供收尾闸门兜底（模型在长任务里忽略诊断时再点名提醒）。"""
        try:
            import diagnose
            rel = p.relative_to(self.root).as_posix()
            diag = diagnose.diagnose_after_edit(self.root, rel)
        except Exception:
            return ""                       # 诊断失败静默跳过（主流程不受影响）
        if diag:
            self._diag_state[rel] = diag
        else:
            self._diag_state.pop(rel, None)  # 诊断消失（被修好/重写）→ 移出
        return diag

    def unresolved_diags(self) -> dict:
        """当前「未解决」的静态诊断（rel_path -> 诊断文本）。诊断随每次编辑
        重新计算，被修好的文件会自动移出；收尾闸门据此兜底提醒模型。"""
        return dict(self._diag_state)

    def _verify_on_edit(self, p: Path) -> str:
        """VERIFY_ON_EDIT=1 时，源码（非测试）编辑落盘后立刻跑受影响的测试，
        把结果附到工具返回——让错误反馈不滞后一整轮（收尾闸门才有测试太晚）。
        默认关（每编辑一次跑测试太慢，属显式 opt-in）。"""
        if not config.VERIFY_ON_EDIT:
            return ""
        if p.suffix.lower() != ".py" or _TEST_FILE.search(p.name):
            return ""
        if not self.ensure_verify_state()["framework"]:
            return ""
        try:
            return "\n[自动校验]\n" + self.verify()
        except Exception as e:
            return f"\n[自动校验] verify 运行失败: {type(e).__name__}: {e}"

    def _cmd_env(self) -> dict:
        """命令子进程环境：净化 + 强制 Python 子进程输出 UTF-8。"""
        env = dict(_child_env())
        # Python 子进程直接输出 UTF-8（Windows 默认跟随 locale）；其余程序按
        # utf-8 → 本地编码兜底解码（见 _decode_output）
        env.setdefault("PYTHONUTF8", "1")
        env.setdefault("PYTHONIOENCODING", "utf-8")
        return env

    def close_services(self):
        """引擎收尾：终止所有后台任务（进程树级），不留幽灵进程。"""
        with self._bg_lock:
            tasks = list(self._bg_tasks.items())
            self._bg_tasks.clear()
        for _tid, rec in tasks:
            try:
                if rec["proc"].poll() is None:
                    _kill_tree(rec["proc"].pid)
                    rec["proc"].wait(timeout=5)
            except Exception:
                pass

    def _start_bg_task(self, cmd: str) -> str:
        """后台启动（不等待）：输出进环形缓冲由 task_output 查看；
        引擎退出时 close_services 统一终止，不留幽灵进程。"""
        self._walk_cache = None      # 后台任务会陆续写盘，缓存只能靠 TTL 兜底——先清
        with self._bg_lock:
            self._bg_seq += 1
            tid = f"t{self._bg_seq}"
        kwargs = {"stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE,
                  "stderr": subprocess.STDOUT, "cwd": self.root,
                  "env": self._cmd_env(), "text": True,
                  "encoding": "utf-8", "errors": "replace"}
        if os.name == "nt":
            kwargs["creationflags"] = (subprocess.CREATE_NEW_PROCESS_GROUP
                                       | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
        else:
            kwargs["start_new_session"] = True
        try:
            proc = subprocess.Popen(cmd, shell=True, **kwargs)
        except OSError as e:
            return f"后台任务启动失败: {type(e).__name__}: {e}"
        with self._bg_lock:
            self._bg_tasks[tid] = {"proc": proc, "cmd": cmd[:200],
                                   "out": deque(maxlen=400)}
        threading.Thread(target=self._pump_bg, args=(tid, proc), daemon=True).start()
        journal.log_event(self.name, "cmd", root=self.root, cmd=cmd[:200],
                          result="background", task=tid)
        return (f"[后台任务 {tid}] 已启动（PID {proc.pid}）：{cmd[:160]}\n"
                f"用 task_output(task_id=\"{tid}\") 查看输出；引擎退出时会自动终止")

    def _pump_bg(self, tid: str, proc) -> None:
        rec = self._bg_tasks.get(tid)
        try:
            for line in iter(proc.stdout.readline, ""):
                if rec is not None:
                    rec["out"].append(line.rstrip("\r\n"))
        except Exception:
            pass
        finally:
            try:
                if proc.stdout:
                    proc.stdout.close()
            except Exception:
                pass

    def task_output(self, task_id: str, stop: bool = False) -> str:
        """查看后台任务输出（尾部 80 行）；stop=True 终止它（杀整个进程树）。"""
        tid = str(task_id or "").strip()
        with self._bg_lock:
            rec = self._bg_tasks.get(tid)
        if rec is None:
            known = ", ".join(sorted(self._bg_tasks)) or "（无）"
            return f"没有后台任务 {task_id}（现有: {known}）"
        proc = rec["proc"]
        if stop:
            if proc.poll() is None:
                _kill_tree(proc.pid)
                try:
                    proc.wait(timeout=5)
                except Exception:
                    pass
            journal.log_event(self.name, "cmd", root=self.root,
                              cmd=rec["cmd"], result="stopped", task=tid)
            return f"[后台任务 {tid}] 已终止: {rec['cmd']}"
        running = proc.poll() is None
        body = "\n".join(list(rec["out"])[-80:])
        status = "运行中" if running else f"已退出（exit_code={proc.returncode}）"
        out = (f"[后台任务 {tid}] {status}: {rec['cmd']}"
               + ("\n" + body if body else "\n（暂无输出）"))
        return self._truncate(out)

    def _note_change(self, p: Path, action: str = "edit"):
        """记录成功改动（相对路径），供 reward-hacking 可见性检查。"""
        self._walk_cache = None      # 写盘后走树缓存立即失效（TTL 只是外部改动兜底）
        try:
            self.changed_paths.add(p.resolve().relative_to(self.root).as_posix())
        except ValueError:
            pass
        if self.role == "main" and config.AUTO_COMMIT:
            self._auto_commit(p, action)

    def _record_snapshot(self, snap, p: Path) -> None:
        """把本次编辑的快照名记入列表（与 file_changes 对齐）。测试失败自动回滚
        依赖它：回退「验证点之后」的编辑 = 回退列表里对应位置的快照。"""
        if snap is not None:
            self._edit_snapshots.append(snap)
        else:
            # 未启用快照（SNAPSHOT_ENABLE=0）时 save() 返回 None：用 None 占位，
            # 保持 _edit_snapshots 与 file_changes 一一对应（否则回滚切片会错位）
            self._edit_snapshots.append(None)

    def _rollback_unverified(self) -> str:
        """测试失败时回退「上次验证点之后」的编辑，返回回滚摘要。

        依据：verified_at = 上次测试通过时的 file_changes 值，之后每次编辑 +1，
        _edit_snapshots 与 file_changes 一一对应（下标 k-1 是第 k 次编辑的快照名）。
        回退 = 精确恢复 _edit_snapshots[verified_at:] 里的快照（restore_names 只
        动这些快照，不碰 shell 操作产生的其它快照）。回滚后把 file_changes 与
        快照列表截回 verified_at，避免重复回滚。仅 main 角色可自动回滚。"""
        if self.role != "main":
            return ""
        st = self.ensure_verify_state()
        verified_at = st["verified_at"]
        n = self.file_changes - verified_at
        if n <= 0:
            return ""
        to_restore = self._edit_snapshots[verified_at:self.file_changes]
        names = [x for x in to_restore if x]
        if not names:
            return ""
        try:
            restored = snapshot.restore_names(self.root, names)
        except Exception as e:
            return f"\n[自动回滚] 回滚失败: {e}"
        self.file_changes = verified_at
        self._edit_snapshots = self._edit_snapshots[:verified_at]
        journal.log_event(self.name, "rollback", root=self.root,
                          files=len(names), verified_at=verified_at)
        detail = "；".join(restored[:5])
        return (f"\n[自动回滚] 测试失败，已回退验证点之后 {len(names)} 处编辑:"
                f"{detail}（如需保留改动可用 --undo 前重新评估）")

    def _auto_commit(self, p: Path, action: str) -> None:
        """AUTO_COMMIT=1 时把本次改动单独提交为 git 检查点（比快照更强的
        回滚粒度，也方便人审每一步）。只提交被改的文件（git commit -- <path>），
        不碰暂存区其他内容；非 git 仓库/未配身份/内容无变化 → 静默跳过。"""
        env = {**_child_env(), "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}
        kwargs = {"capture_output": True, "text": True, "encoding": "utf-8",
                  "errors": "replace", "timeout": 10, "cwd": str(self.root), "env": env}
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        try:
            rel = p.relative_to(self.root).as_posix()
            inside = subprocess.run(["git", "rev-parse", "--is-inside-work-tree"], **kwargs)
            if inside.returncode != 0 or inside.stdout.strip() != "true":
                return
            subprocess.run(["git", "add", "--", rel], **kwargs)
            r = subprocess.run(["git", "commit", "-m", f"jm: {action} {rel}", "--", rel],
                               **kwargs)
            journal.log_event(self.name, "auto_commit", root=self.root,
                              path=rel, ok=(r.returncode == 0))
        except Exception:
            pass                                  # 检查点是增强，任何失败不影响写入

    def _test_run_summary(self, cmd: str, result: str) -> str:
        """跑测试命令后输出改动摘要；若新增改动全是测试文件而源码未动 →
        大字警示（reward-hacking 防线二：可见性）。"""
        if not (_TEST_RUN_RE.search(cmd) and self.changed_paths):
            return ""
        new = self.changed_paths - self.reported_changes
        if not new:
            return ""
        self.reported_changes |= new
        src = sorted(p for p in new if not _TEST_FILE.search(p))
        tests = sorted(p for p in new if _TEST_FILE.search(p))
        parts = [f"[改动摘要] 本次测试运行前共修改 {len(new)} 个文件: "
                 + ("、".join(src + tests) if (src or tests) else "无")]
        if tests and not src:
            parts.append("⚠ 疑似 reward hacking：仅有测试文件被修改而源码未动——"
                         "请人工复核测试改动（必要时 --undo 回滚）")
        return "\n".join(parts)

    # ---------- 工具实现 ----------

    def _note_refusal(self, text: str) -> None:
        """记录一次拒绝/拦截（交接笔记据此提醒模型不要重试）。"""
        self.refusal_log.append(redact(str(text))[:160])

    def read_file(self, path: str, offset: int = 1, limit: int = 2000) -> str:
        """读取文本文件。offset 为起始行号（从 1 开始），limit 为最多返回的行数。"""
        p = self._safe_path(path)
        # 与 edit_file 同规则：同文件读写串行化——并行只读时，同轮 read+edit
        # 同文件不会读到写了一半的内容（读拿锁，写等读完成）
        with _file_lock(p):
            guard = self._guard_paths(p, writing=False)
            if guard:
                return guard
            guard = self._file_guard(p, for_edit=False)
            if guard:
                return guard
            if p.stat().st_size > 50_000_000:
                return f"文件过大（{p.stat().st_size // (1024 * 1024)}MB），拒绝读取；请用 grep 定位关键内容"
            # 钳制非法输入（模型可能传 0/负数，负切片会给出错误结果而不是报错）
            offset = max(1, int(offset or 1))
            limit = max(1, int(limit or 2000))
            text, _meta = self._read_text_meta(p)
            self._seen[p] = p.stat().st_mtime_ns
            self.read_keys.add(f"read:{p.as_posix()}:{offset}")   # 探索进度：新区域才算新
            lines = text.splitlines()
            selected = lines[offset - 1: offset - 1 + limit]
            header = f"[{p} 共 {len(lines)} 行，显示第 {offset}~{offset + len(selected) - 1} 行"
            if p.stat().st_size > 2_000_000:
                header += "；文件较大，建议 grep 定位后 offset/limit 分段读"
            header += "]\n"
            return self._truncate(header + "\n".join(selected))

    def write_file(self, path: str, content: str) -> str:
        """创建或整体覆盖一个文件（覆盖前必须先 read_file；.py 先过语法校验）。"""
        p = self._safe_path(path)
        self.write_attempts += 1
        guard = self._guard_paths(p, writing=True)
        if guard:
            return guard
        guard = self._guard_test_file(p)
        if guard:
            return guard
        if p.exists():
            conflict = self._mtime_conflict(p)
            if conflict:
                return conflict
            if p not in self._seen:
                return (f"{p.name} 已存在。覆盖前请先 read_file 确认现状，"
                        f"或改用 edit_file 做精确修改")
            guard = self._file_guard(p, for_edit=False)
            if guard:
                return guard
        self._py_check(p, content)
        existed = p.exists()
        meta = {"bom": False, "crlf": False, "enc": "utf-8"}
        old_bytes = p.read_bytes() if existed else None
        if existed:
            _, meta = self._read_text_meta(p)
        if self.role == "main":
            old_text = old_bytes.decode("utf-8", "replace") if old_bytes else ""
            status, partial = self._diff_review(p, old_text, content)
            if status:
                return status
            if partial is not None:
                content = partial                 # 逐块接受：只写入选中的 hunks
                self._py_check(p, content)        # 部分接受后的内容同样要语法复检
        if existed:
            # 审批可能长时间阻塞（GUI 等人点按钮），期间用户手改文件会被静默覆盖；
            # 写盘前最后复查一次 mtime，防竞态覆盖外部改动
            conflict = self._mtime_conflict(p)
            if conflict:
                return conflict
        with _file_lock(p):                   # 与 edit_file 同规则：同文件写入串行化
            snap = snapshot.save(self.root, p.relative_to(self.root).as_posix(), old_bytes)
            self._write_text_meta(p, content, meta)
            self._seen[p] = p.stat().st_mtime_ns
        self.file_changes += 1
        self._record_snapshot(snap, p)
        self._note_change(p, "write")
        self._log_edit(p, old_bytes.decode("utf-8", "replace") if old_bytes else "", content)
        note = ""
        hits = scan_secrets(content)
        if hits:
            note = f"\n⚠ 写入内容疑似包含敏感信息（{','.join(sorted(set(hits)))}），请确认是否必要"
        note += self._diagnose_after_edit(p)
        note += self._verify_on_edit(p)
        return f"已写入 {p}（{len(content)} 字符）{note}"

    def edit_file(self, path: str, old_string: str = None, new_string: str = None,
                  edits=None) -> str:
        """精确文本替换，两种用法（参考 pi.dev edit 工具）：
        - 单处：old_string + new_string；
        - 批量：edits=[{"old_string":..,"new_string":..},...] 一次完成多处修改。
        所有 old_string 对**原始文件**匹配（非增量）且各自唯一、互不重叠；
        全部校验通过后单次写入——任一失败则整批不应用（全有或全无）。"""
        p = self._safe_path(path)
        self.write_attempts += 1
        # 三段式：持锁准备 → 锁外人工审批 → 持锁提交。审批（GUI 下等人点按钮，
        # 可能几分钟）在锁内会把同文件的并发 read_file 卡到审批结束；审批期间
        # 的外部改动由 _edit_commit 的 mtime 复查兜底拒绝。
        prepared = self._edit_prepare(p, old_string, new_string, edits)
        if isinstance(prepared, str):
            return prepared
        text, meta, candidate, n_matches, new_news = prepared
        if self.role == "main":
            status, partial = self._diff_review(p, text, candidate)
            if status:
                return status
            if partial is not None:
                candidate = partial             # 逐块接受：只写入选中的 hunks
                self._py_check(p, candidate)    # 部分接受后的内容同样要语法复检
        return self._edit_commit(p, text, meta, candidate, n_matches, new_news)

    def _edit_prepare(self, p: Path, old_string, new_string, edits):
        """阶段一（持锁）：守卫 + 读原文 + 校验 + 算出 candidate。返回 str = 拒绝，
        元组 = 就绪。校验失败照旧抛 ValueError（整批不应用）。"""
        with _file_lock(p):
            guard = self._guard_paths(p, writing=True)
            if guard:
                return guard
            guard = self._guard_test_file(p)
            if guard:
                return guard
            guard = self._file_guard(p, for_edit=True)
            if guard:
                return guard
            conflict = self._mtime_conflict(p)
            if conflict:
                return conflict
            text, meta = self._read_text_meta(p)
            norm = text.replace("\r\n", "\n")

            # 输入容错（对齐正版 prepareEditArguments：模型可能把 edits 发成
            # JSON 字符串或单个对象；top-level old/new 是单处编辑的兼容写法）
            if isinstance(edits, str):
                try:
                    edits = json.loads(edits)
                except ValueError:
                    raise ValueError('edits 应为 [{"old_string":..,"new_string":..},...] 数组')
            if isinstance(edits, dict):
                edits = [edits]
            batch = list(edits or [])
            if old_string is not None:
                batch.append({"old_string": old_string, "new_string": new_string})
            if not batch:
                raise ValueError("缺少编辑内容：提供 old_string/new_string，或 edits 批量数组")

            norm_edits = []
            for i, e in enumerate(batch):
                if not isinstance(e, dict):
                    raise ValueError(f"edits[{i}] 应为含 old_string/new_string 的对象")
                o, n = e.get("old_string"), e.get("new_string")
                if not isinstance(o, str) or not o:
                    raise ValueError(f"edits[{i}].old_string 不能为空")
                if not isinstance(n, str):
                    raise ValueError(f"edits[{i}].new_string 必须是字符串")
                norm_edits.append((o.replace("\r\n", "\n"), n.replace("\r\n", "\n"), i))

            # 全部对原始内容匹配并校验唯一性（任何失败 → 整批不应用）
            matches = []
            for o, n, i in norm_edits:
                c = norm.count(o)
                if c == 0:
                    raise ValueError(f"edits[{i}].old_string 未在文件中找到"
                                     f"（{len(norm_edits)} 处编辑全部未应用）。"
                                     f"{self._closest_edit_hint(norm, o)}"
                                     f"请先 read_file 确认原文（注意缩进和空格）")
                if c > 1:
                    raise ValueError(f"edits[{i}].old_string 出现 {c} 次"
                                     f"（{len(norm_edits)} 处编辑全部未应用）。"
                                     f"请补充上下文使其唯一")
                matches.append((norm.find(o), len(o), n, i))

            # 重叠检查（按位置排序后相邻比较，对齐正版 applyEditsToNormalizedContent）
            matches.sort(key=lambda m: m[0])
            for a, b in zip(matches, matches[1:]):
                if a[0] + a[1] > b[0]:
                    raise ValueError(f"edits[{a[3]}] 与 edits[{b[3]}] 的匹配区域重叠，"
                                     f"请合并为一处编辑或改选不相交的区域")

            pieces, pos = [], 0
            for start, ln, n, _ in matches:
                pieces.append(norm[pos:start])
                pieces.append(n)
                pos = start + ln
            pieces.append(norm[pos:])
            candidate = "".join(pieces)
            if candidate == norm:
                raise ValueError("没有任何实际变更（old_string 与 new_string 相同）")

            self._py_check(p, candidate)
            return text, meta, candidate, len(matches), [n for _, n, _ in norm_edits]

    def _edit_commit(self, p: Path, text: str, meta, candidate: str,
                     n_matches: int, new_news) -> str:
        """阶段二（持锁）：mtime 复查 + 单次原子写入 + 记账 + 诊断/验证回灌。"""
        with _file_lock(p):
            # 审批已在锁外进行（GUI 等人点按钮可能几分钟），期间外部改动会被
            # 静默覆盖；写盘前复查一次 mtime，防竞态覆盖
            conflict = self._mtime_conflict(p)
            if conflict:
                return conflict
            snap = snapshot.save(self.root, p.relative_to(self.root).as_posix(), p.read_bytes())
            self._write_text_meta(p, candidate, meta)
            self._seen[p] = p.stat().st_mtime_ns
            self.file_changes += 1
            self._record_snapshot(snap, p)
            self._note_change(p)
            self._log_edit(p, text, candidate)
            note = ""
            hits = scan_secrets("\n".join(new_news))
            if hits:
                note = (f"\n⚠ 新增内容疑似包含敏感信息"
                        f"（{','.join(sorted(set(hits)))}），请确认是否必要")
            note += self._diagnose_after_edit(p)
            note += self._verify_on_edit(p)
            return f"已在 {p} 替换 {n_matches} 处（单次原子写入）{note}"

    @staticmethod
    def _delete_targets(cmd: str):
        """从删除命令中提取界内目标（剥离引号与 /s /q /f -r 等开关）。
        用 shlex 解析：按空白 split 会把 `del "a b.txt"` 拆成两个错误目标——
        实际删除了却没有备份、没有确认。"""
        import shlex
        targets = []
        for m in _DELETE_RE.finditer(cmd):
            try:
                toks = shlex.split(m.group(1), posix=False)
            except ValueError:
                toks = m.group(1).split()
            for tok in toks:
                tok = tok.strip('"').strip("'")
                if not tok or tok.startswith(("/", "-")) or tok.upper() in _DEVICE_NAMES:
                    continue
                targets.append(tok)
        return targets

    def _backup_delete_targets(self, cmd: str):
        """删除类命令：先备份根目录内的既有目标（文件或整目录），实现
        「没成功之前先备份，随时可 --undo 回滚」。越界与含未展开环境变量的
        目标直接拒绝（cmd 执行时才展开 %VAR%，实际位置无法校验或备份）。"""
        for t in self._delete_targets(cmd):
            if "%" in t:
                return (f"已拦截：删除目标含未展开的环境变量，实际位置无法校验: {t}")
            # 通配符：Path 不展开 *?[，del *.py 会被 shell 展开后真删，但这里
            # 若不展开则零快照、--undo 救不回。需 glob 展开后逐实体备份。
            if any(ch in t for ch in "*?["):
                expanded = self._expand_delete_glob(t)
                if expanded is None:
                    return (f"已拦截：删除通配符目标展开失败或越界（{self.name} 只能删除 "
                            f"{self.root} 内的文件）: {t}")
                for gtp in expanded:
                    rel = gtp.relative_to(self.root).as_posix()
                    if gtp.is_dir():
                        snapshot.save_dir(self.root, rel)
                    elif gtp.is_file():
                        snapshot.save(self.root, rel, gtp.read_bytes())
                continue
            tp = Path(t)
            tp = (self.root / tp).resolve() if not tp.is_absolute() else tp.resolve()
            if tp == self.root or self.root not in tp.parents:
                return (f"已拦截：删除目标越界（{self.name} 只能删除 "
                        f"{self.root} 内的文件）: {t}")
            rel = tp.relative_to(self.root).as_posix()
            if tp.is_dir():
                snapshot.save_dir(self.root, rel)
            elif tp.is_file():
                snapshot.save(self.root, rel, tp.read_bytes())
        return None

    def _expand_delete_glob(self, t: str):
        """展开通配符删除目标并逐个校验界内。返回界内绝对路径列表；
        展开为空或含越界项返回 None（fail-closed 拒绝，宁可不删不备份）。"""
        try:
            matches = sorted(self.root.glob(t))
        except (ValueError, NotImplementedError, OSError):
            return None
        out = []
        for m in matches:
            m = m.resolve()
            if m == self.root or self.root not in m.parents:
                return None
            out.append(m)
        return out if out else None

    def _guard_redirects(self, cmd: str):
        """shell 重定向目标：写出根目录的拒绝；界内目标执行前先快照（含新建，
        --undo 可回滚 shell 写入）。返回拒绝消息或 None。"""
        for m in _REDIRECT_RE.finditer(cmd):
            t = m.group(1).strip('"')
            if not t or t.upper() in _DEVICE_NAMES:
                continue
            if "%" in t:
                # %VAR% 在 cmd 执行时才展开：按字面路径判界是假的——
                # echo x > %APPDATA%\pwn.txt 实际写出沙箱，且快照落空
                return (f"已拦截：重定向目标含未展开的环境变量"
                        f"（执行时才展开，无法校验边界）: {t}")
            tp = Path(t)
            tp = (self.root / tp).resolve() if not tp.is_absolute() else tp.resolve()
            if tp != self.root and self.root not in tp.parents:
                return (f"已拦截：重定向目标越界（{self.name} 只能在 {self.root} "
                        f"内写文件）: {t}")
            if tp != self.root:
                snapshot.save(self.root, tp.relative_to(self.root).as_posix(),
                              tp.read_bytes() if (tp.exists() and tp.is_file()) else None)
        return None

    @staticmethod
    def _decode_output(data) -> str:
        """命令输出解码：UTF-8 优先，失败回退系统本地编码。中文 Windows 的
        cmd 内建命令/本地化编译器输出 GBK(cp936)，按 UTF-8 硬解会全部变 U+FFFD，
        模型只能基于乱码做诊断。"""
        if not data:
            return ""
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            import locale
            try:
                return data.decode(locale.getpreferredencoding(False) or "utf-8",
                                   "replace")
            except (LookupError, UnicodeDecodeError):
                return data.decode("utf-8", "replace")

    def run_command(self, cmd: str, timeout: int = 120,
                    background: bool = False) -> str:
        """在根目录执行 shell 命令。独立进程组运行，超时杀整个进程树；
        background=True 时不等待（dev server/watch 构建），输出用 task_output
        查看，引擎退出时自动终止。"""
        cmd = cmd.strip()
        self.cmd_attempts += 1
        timeout = min(max(5, int(timeout or 120)), 600)   # 钳制到 [5, 600] 秒
        guard = self._network_guard(cmd)
        if guard:
            journal.log_event(self.name, "cmd", root=self.root,
                              cmd=cmd[:200], result="refused")
            return guard
        guard = self._backup_delete_targets(cmd)
        if guard:
            journal.log_event(self.name, "cmd", root=self.root,
                              cmd=cmd[:200], result="refused")
            return guard
        guard = self._guard_redirects(cmd)
        if guard:
            journal.log_event(self.name, "cmd", root=self.root,
                              cmd=cmd[:200], result="refused")
            return guard
        if _INSTALL_CMD.search(cmd) and self.role == "main":
            if not _confirm(f"⚠ 变更依赖，确认执行？[y/N] {cmd}\n> "):
                journal.log_event(self.name, "cmd", root=self.root,
                              cmd=cmd[:200], result="refused")
                self._note_refusal("用户拒绝了依赖变更: " + cmd[:80])
                return "用户拒绝了该命令，未执行"
        if self._is_dangerous(cmd):
            if self.role == "worker":
                journal.log_event(self.name, "cmd", root=self.root,
                              cmd=cmd[:200], result="refused")
                self._note_refusal("子代理被拦截的危险命令: " + cmd[:80])
                return "已拦截：子代理无权执行危险命令。请用安全的方式完成任务。"
            if not _confirm(f"⚠ 危险命令，确认执行？[y/N] {cmd}\n> "):
                journal.log_event(self.name, "cmd", root=self.root,
                              cmd=cmd[:200], result="refused")
                self._note_refusal("用户拒绝了危险命令: " + cmd[:80])
                return "用户拒绝了该命令，未执行"
        if background:                        # 防护检查全部通过后才允许后台启动
            return self._start_bg_task(cmd)
        env = self._cmd_env()
        # stdin=DEVNULL：子进程绝不能继承引擎 stdin——否则 input() 类命令会
        # 吃掉 GUI 管道里的任务协议行（对齐 Codex StdioPolicy::RedirectForShellTool）
        kwargs = {"stdout": subprocess.PIPE, "stderr": subprocess.PIPE,
                  "stdin": subprocess.DEVNULL, "cwd": self.root, "env": env}
        mem_bytes = max(0, config.CMD_MEM_LIMIT_MB) * 1024 * 1024
        job = suspended = None
        if os.name == "nt":
            flags = subprocess.CREATE_NEW_PROCESS_GROUP | getattr(
                subprocess, "CREATE_NO_WINDOW", 0x08000000)
            if mem_bytes:
                job = _windows_job_handle(mem_bytes)
                if job is not None:
                    # 挂起启动：先入 Job 再恢复，避免 cmd 抢先把子进程拉出 Job（竞态）
                    flags |= getattr(subprocess, "CREATE_SUSPENDED", 0x4)
                    suspended = True
            kwargs["creationflags"] = flags
        else:
            kwargs["start_new_session"] = True
            if mem_bytes:
                try:
                    import resource
                    kwargs["preexec_fn"] = lambda: resource.setrlimit(
                        resource.RLIMIT_AS, (mem_bytes, mem_bytes))
                except Exception:
                    pass
        p = subprocess.Popen(cmd, shell=True, **kwargs)
        if job is not None:
            try:
                _win_kernel32().AssignProcessToJobObject(job, p._handle)
            except Exception:
                job = None
            if suspended:
                try:
                    _win_ntdll().NtResumeProcess(p._handle)
                except Exception:
                    p.kill()             # 恢复失败宁可杀掉，不能留一个永远挂起的进程
                    job = None
        try:
            out, err = p.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_tree(p.pid)
            try:
                p.kill()
            except OSError:
                pass
            try:
                out, err = p.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                out, err = b"", b""
            out, err = self._decode_output(out), self._decode_output(err)
            result = self._truncate(
                f"exit_code={p.returncode}\n命令超时（>{timeout}s），已终止整个进程树\n"
                f"{(out or '') + (err or '')}".rstrip())
            if job is not None:
                # 超时路径也要关句柄：否则泄漏，且 KILL_ON_JOB_CLOSE 对残留
                # 子进程的兜底清理被推迟到引擎进程退出
                try:
                    _win_kernel32().CloseHandle(job)
                except Exception:
                    pass
            journal.log_event(self.name, "cmd", root=self.root, cmd=cmd[:200],
                              exit_code=p.returncode, result="timeout")
            self._walk_cache = None      # 命令可能已改树（git checkout/构建产物）
            return result
        except Exception:
            if job is not None:
                try:
                    _win_kernel32().CloseHandle(job)
                except Exception:
                    pass
            raise
        if p.returncode == 0:
            self.successful_cmds += 1
        out, err = self._decode_output(out), self._decode_output(err)
        out_full = f"exit_code={p.returncode}\n{(out or '') + (err or '')}".rstrip()
        result = self._truncate(out_full) if out_full else "exit_code=0（无输出）"
        if _TEST_RUN_RE.search(cmd):
            # 测试通过 = 新的验证点（收尾闸门据此判断"有编辑未验证"）
            st = self.ensure_verify_state()
            if st["framework"] and p.returncode == 0:
                st["verified_at"] = self.file_changes
            result += self._test_run_summary(cmd, result)   # 改动摘要 + reward-hacking 警示
            # 测试失败自动回滚（AUTO_ROLLBACK=1 且是代码错误而非环境错误时）：
            # 把验证点之后的编辑回退，让模型在干净基线上重新分析失败原因
            if (config.AUTO_ROLLBACK and p.returncode != 0
                    and not _ENV_ERR.search(out_full)
                    and self.role == "main"):
                result += self._rollback_unverified()
        fake_ok = bool(p.returncode == 0 and _FAKE_OK.search(out_full))
        if fake_ok:
            result += ("\n⚠ 疑似假成功：退出码为 0，但输出含错误特征"
                       "（HTTP 200/退出码 0 不等于业务成功），请核实业务结果")
        prev, n = self._cmd_streak or (None, 0)
        self._cmd_streak = (cmd, n + 1) if prev == cmd else (cmd, 1)
        streak = self._cmd_streak[1] if self._cmd_streak[1] >= 3 else 0
        if streak:
            result += (f"\n⚠ 幂等警示：该命令已连续执行 {streak} 次。"
                       f"若含副作用（写入/删除/发送），请确认不是重复执行")
        outcome = ("ok" if p.returncode == 0
                   else ("env" if _ENV_ERR.search(out_full) else "code"))
        cmd_event = {"cmd": cmd[:200], "exit_code": p.returncode, "result": outcome}
        if fake_ok:
            cmd_event["fake_ok"] = True                 # 过程级失败信号，供 analyze 聚合
        if streak:
            cmd_event["streak"] = streak
        journal.log_event(self.name, "cmd", root=self.root, **cmd_event)
        if job is not None:
            try:
                _win_kernel32().CloseHandle(job)   # 关闭 Job：残留后台子进程一并清理
            except Exception:
                pass
        self._walk_cache = None          # 命令可能已改树（含 _rollback_unverified 的恢复）
        return result

    _WALK_TTL = 3.0    # 走树缓存有效期（秒）：同一轮内串行的 glob/grep/repo_map 复用

    def _iter_files(self, limit: int = 20000):
        """遍历根目录内可搜索的文件：(Path, 相对posix路径)。
        os.walk + 目录剪枝（node_modules/.git/venv 等不进入）——替代
        root.glob("**/*") 先物化整棵树、连忽略目录也 stat 一遍的行为。
        结果缓存 _WALK_TTL 秒：同一轮对话的 glob/grep/repo_map/find_symbol
        每次都全量 os.walk（大仓库每次数百 ms，一轮几十次调用）。工具写入
        （_note_change）与 run_command 结束时主动失效；TTL 兜底外部改动
        （测试产物/编辑器保存/后台任务写盘）。"""
        now = time.monotonic()
        cached = self._walk_cache
        if cached is not None and now - cached[0] < self._WALK_TTL:
            yield from cached[1]
            return
        ignored = IGNORE_DIRS | ({"workspace"} if self.role == "main" else set())
        fresh = []
        for dirpath, dirnames, filenames in os.walk(self.root):
            # 含 pyvenv.cfg 的目录是虚拟环境（名字任意：env/venv/.venv……）。
            # IGNORE_DIRS 只硬编码了 venv/.venv 两个名字：本仓 venv 恰好叫 env/
            # 时，几千个 site-packages 文件会混进 glob/grep/repo_map 结果，
            # 大一些的环境还能顶满 limit 把真正的项目文件挤出去
            dirnames[:] = sorted(
                d for d in dirnames
                if d not in ignored
                and not (Path(dirpath) / d / "pyvenv.cfg").exists()
                and not any(fnmatch.fnmatch(d, pat) for pat in self._extra_ignores))
            rel_dir = Path(dirpath).relative_to(self.root)
            for name in sorted(filenames):
                p = Path(dirpath) / name
                if self._searchable(p):
                    if len(fresh) >= limit:      # 与原语义一致：最多 limit 条
                        return                   # 超限不缓存——部分结果会让下次少扫
                    rel = (rel_dir / name).as_posix()
                    fresh.append((p, rel))
                    yield p, rel
        self._walk_cache = (now, fresh)

    def _py_index(self):
        """Python 符号与导入索引（stdlib ast，零依赖），按 mtime 增量缓存。
        返回 {rel: {"mtime", "symbols": [(行号, 类型, 名称), ...], "imports": [模块名]}}。
        imports 是「解析后的绝对模块名」（相对导入已折算），供反向 import 图使用。"""
        with self._py_index_lock:          # 只读并行下，缓存写入串行化
            idx = self._py_index_cache
            out, scanned = {}, 0
            for p, rel in self._iter_files():
                if p.suffix != ".py":
                    continue
                if scanned >= self._PY_INDEX_CAP:
                    break
                try:
                    st = p.stat()
                except OSError:
                    continue
                if st.st_size > self._SYM_FILE_CAP:
                    continue
                cached = idx.get(rel)
                if cached and cached["mtime"] == st.st_mtime_ns:
                    out[rel] = cached
                    scanned += 1
                    continue
                try:
                    tree = ast.parse(p.read_text(encoding="utf-8", errors="replace"),
                                     filename=rel)
                except (SyntaxError, ValueError, OSError):
                    continue             # 语法错误/非 UTF-8 可忽略文件：不进索引
                symbols, imports = [], []
                for node in tree.body:   # 顶层符号（够导航；方法用 grep）
                    if isinstance(node, ast.ClassDef):
                        symbols.append((node.lineno, "class", node.name))
                    elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        sig = ", ".join(a.arg for a in node.args.args)
                        kind = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
                        symbols.append((node.lineno, kind, f"{node.name}({sig})"))
                    elif isinstance(node, (ast.Import, ast.ImportFrom)):
                        imports.extend(_resolve_imports(node, rel))
                rec = {"mtime": st.st_mtime_ns, "symbols": symbols[:40], "imports": imports}
                idx[rel] = rec
                out[rel] = rec
                scanned += 1
            # 修剪已消失的文件（删除/改名）：引擎是长寿进程，不剪只会单调增长。
            # out 就是本次调用返回的索引，缓存只保留 out 的键即可——超出
            # _PY_INDEX_CAP 的文件本来也不在本轮索引里。
            for gone in [k for k in idx if k not in out]:
                del idx[gone]
            return out

    def repo_map(self) -> str:
        """仓库总览：文件树（含大小）+ Python 符号索引（按被引用热度排序）。
        规划检索时先用这个；查符号定义/引用用 find_symbol，非 Python 仓库看文件树。"""
        rows, py_rels = [], []
        for p, rel in self._iter_files():
            try:
                size = p.stat().st_size
            except OSError:
                continue
            rows.append(f"{rel} ({size // 1024}KB)" if size >= 1024 else f"{rel} ({size}B)")
            if p.suffix == ".py":
                py_rels.append(rel)
            if len(rows) >= 200:
                rows.append("[文件过多，仅显示前 200 个；请用 glob_files/grep/find_symbol 缩小范围]")
                break
        idx = self._py_index()
        # 被引用热度：谁被项目里其他文件 import 得越多越靠前（PageRank 的廉价近似）
        mod_map = {}
        for rel in idx:
            mod_map.setdefault(_module_of(rel), rel)
        indeg = {rel: 0 for rel in idx}
        for rel, rec in idx.items():
            for m in rec["imports"]:
                target = mod_map.get(m) or mod_map.get(m.rsplit(".", 1)[-1])
                if target and target != rel:
                    indeg[target] += 1
        sym_lines = []
        for rel, deg in sorted(indeg.items(), key=lambda kv: (-kv[1], kv[0]))[:40]:
            syms = [f"{k} {name}" for _, k, name in idx[rel]["symbols"][:self._SYMS_PER_FILE]]
            sym_lines.append(f"{rel}（被引用 {deg}）" + (": " + ", ".join(syms) if syms else ""))
        self.read_keys.add("repo_map")                   # 探索进度：首次总览算活跃
        return self._truncate("== 文件 ==\n" + "\n".join(rows)
                              + "\n\n== Python 符号（按被引用热度） ==\n"
                              + ("\n".join(sym_lines) or "（无 Python 符号——非 Python 仓库请看文件树）"))

    def find_symbol(self, query: str) -> str:
        """按名称查 Python 类/函数：定义（文件:行号 签名）+ 引用（文件:行号）。
        ast 实现零依赖。跨文件改代码前先查引用，避免改漏调用方。"""
        q = (query or "").strip().rstrip("()")
        if not q:
            raise ValueError("query 不能为空（如 find_symbol(\"build\")）")
        self.read_keys.add(f"sym:{q}")
        idx = self._py_index()
        defs = [(rel, lineno, kind, name)
                for rel, rec in idx.items()
                for lineno, kind, name in rec["symbols"]
                if name.split("(")[0] == q]
        if not defs:                          # 精确未命中：子串兜底
            defs = [(rel, lineno, kind, name)
                    for rel, rec in idx.items()
                    for lineno, kind, name in rec["symbols"]
                    if q.lower() in name.lower()]
        if not defs:
            return (f"未找到符号 {q}（只索引各文件的顶层 class/def；"
                    f"方法/变量请用 grep 定位）")
        lines = [f"[定义] {rel}:{lineno} {kind} {name}"
                 for rel, lineno, kind, name in defs[:10]]
        rx = re.compile(r"\b" + re.escape(q) + r"\b")
        refs = []
        for p, rel in self._iter_files():
            if p.suffix != ".py":
                continue
            try:
                if p.stat().st_size > self._SYM_FILE_CAP:
                    continue
                text = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for n, line in enumerate(text.splitlines(), 1):
                if rx.search(line):
                    refs.append(f"{rel}:{n}: {line.strip()[:160]}")
                    if len(refs) >= 40:
                        break
            if len(refs) >= 40:
                break
        out = "\n".join(lines)
        if refs:
            out += "\n[引用]\n" + "\n".join(refs) + (
                "\n[引用已达 40 条上限]" if len(refs) >= 40 else "")
        return self._truncate(out)

    def glob_files(self, pattern: str) -> str:
        """按通配符查找文件名，如 *.py、src/**/*.ts。"""
        self.read_keys.add(f"glob:{pattern}")
        bad = self._check_glob_scope(pattern)
        if bad:
            return bad
        # 走 _iter_files（os.walk 剪枝 node_modules/.git 等，不做全量物化），
        # 用锚定正则保持 glob 语义（* 不跨 /，** 独立成段时跨零层或多层目录）；
        # Path.match 是从右锚定（*.py 会命中任意深度的同名段），不能用于相对路径
        rx = _glob_to_rx(pattern)
        if rx is None:
            return f"无效的 glob 模式: {pattern}"
        matches = sorted(p for p, rel in self._iter_files()
                         if rx.fullmatch(rel))
        if not matches:
            return "没有匹配的文件"
        rel = "\n".join(str(p.relative_to(self.root)) for p in matches[:200])
        return self._truncate(rel + (f"\n[共 {len(matches)} 个，仅显示前 200 个]"
                                     if len(matches) > 200 else ""))

    # ---------- 验证闭环（verify）与研究子代理 ----------

    _AGENT_TASK_PROMPT = """你是 jm 的研究子代理（只读）：在项目里调研并回答主代理的问题，不写任何文件。
纪律：用 repo_map/grep/find_symbol/read_file 定位，基于真实代码回答，不凭空假设；
结论按「结论 → 证据（文件:行号）→ 风险与注意」组织；控制轮数，够用即止。"""

    def agent_task(self, task: str, max_turns: int = 10) -> str:
        """派一个短命**只读**研究子代理（强模型）调研并返回结论摘要。
        大范围探索（理清模块关系、找所有调用点）用，避免撑爆主对话上下文；
        结果经脱敏返回。仅主代理可用（readonly 没有、worker 不注册，防套娃）。"""
        if self.role != "main":
            return "已拦截：只有主代理可以派研究子代理。"
        from agent import CodingAgent            # 懒加载：避免循环导入
        try:
            max_turns = min(max(3, int(max_turns or 10)), 30)
        except (TypeError, ValueError):
            max_turns = 10
        sub = CodingAgent(
            system_prompt=self._AGENT_TASK_PROMPT,
            toolset=Toolset(self.root, "readonly", name=f"研究子代理[{self.name}]"),
            model=config.PLANNER_MODEL,
            name=f"研究子代理[{self.name}]")
        sub._no_guidance = True   # 在主代理工具调用内嵌套运行：打断指令留给主代理消化
        try:
            result = sub.run(task, max_turns=max_turns)
        finally:
            sub.close()
        journal.log_event(self.name, "agent_task", root=self.root,
                          task=task[:200], turns=int(getattr(sub, "last_turns", 0) or 0))
        return redact(result or "（研究子代理未给出结论——可能达到轮数上限，"
                                "可拆小问题重试或直接自己查）")

    def ensure_verify_state(self) -> dict:
        """惰性探测测试框架（结果缓存）。verify_state：
        framework = pytest/npm/""；verified_at = 上次成功测试运行时的 file_changes
        （大于它的 file_changes = 存在未验证编辑）。"""
        st = getattr(self, "verify_state", None)
        if st is None:
            st = {"framework": self._detect_test_framework(), "verified_at": 0}
            self.verify_state = st
        return st

    def _detect_test_framework(self) -> str:
        if any((self.root / f).exists() for f in
               ("pytest.ini", "pyproject.toml", "setup.cfg", "tox.ini")) \
                or (self.root / "tests").is_dir() or (self.root / "test").is_dir():
            return "pytest"
        if (self.root / "package.json").is_file():
            return "npm"
        return ""

    def _affected_tests(self) -> list:
        """改动模块 → 测试文件的映射。优先用反向 import 图（精度高、能过滤
        "改了没人 import 的死代码"）；命中为空时回退子串匹配（覆盖动态导入/
        字符串模块名等 import 图看不见的场景）。映射为空返回 []（verify 退回全量）。

        反向图**独立解析测试文件的 imports**（≤60 个），不复用 _py_index——
        后者受 _PY_INDEX_CAP 限制只索引字母序前 N 个 py 文件，tests/ 目录字母序
        靠后会被排除，导致大仓库静默漏跑受影响测试。"""
        changed = sorted(self.changed_paths)
        if not changed:
            return []
        out = []
        # 1) 反向 import 图：改动模块 → 导入它的测试文件
        changed_mods = {_module_of(rel) for rel in changed if rel.endswith(".py")}
        if changed_mods:
            importers = {}
            tests = []
            for p, rel in self._iter_files():
                if p.suffix == ".py" and _TEST_FILE.search(rel):
                    tests.append((p, rel))
                    if len(tests) >= 60:
                        break
            for p, rel in tests:
                try:
                    if p.stat().st_size > self._SYM_FILE_CAP:
                        continue
                    tree = ast.parse(p.read_text(encoding="utf-8", errors="replace"),
                                     filename=rel)
                except (SyntaxError, ValueError, OSError):
                    continue
                for node in tree.body:
                    if isinstance(node, (ast.Import, ast.ImportFrom)):
                        for m in _resolve_imports(node, rel):
                            importers.setdefault(m, []).append(rel)
            graph_hits = set()
            for m in changed_mods:
                for rel in importers.get(m, []):
                    graph_hits.add(rel)
            # 改动本身就是测试文件 → 直接跑它（import 图里没人 import 测试）
            for rel in changed:
                if rel.endswith(".py") and _TEST_FILE.search(rel):
                    graph_hits.add(rel)
            if graph_hits:
                for rel in sorted(graph_hits):
                    out.append(self.root / rel)
                    if len(out) >= 20:
                        break
                return out
        # 2) 兜底：子串匹配（测试文件文本里出现改动模块名/路径）
        needles = set()
        for rel in changed:
            base = rel.rsplit(".", 1)[0]
            needles.add(Path(rel).stem)
            needles.add(base)
            needles.add(base.replace("/", "."))
        candidates = []
        for p, rel in self._iter_files():
            if p.suffix == ".py" and _TEST_FILE.search(rel):
                candidates.append(p)
                if len(candidates) >= 60:
                    break
        for p in candidates:
            try:
                if p.stat().st_size > self._SYM_FILE_CAP:
                    continue
                text = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if any(s in text for s in needles):
                out.append(p)
        return out[:20]

    def _python_cmd(self) -> str:
        """跑 pytest 用的 Python 解释器（检测优先，避免裸 python 用到系统解释器）。

        顺序：项目 env/ 或 .venv/ 虚拟环境（依赖装在这里）→ 当前运行 jm 的解释器。
        返回未加引号的路径；相对路径由 run_command 以 self.root 为 cwd 解析，
        兜底的 sys.executable 是绝对路径（调用方加双引号容忍空格）。
        """
        for rel in ("env/Scripts/python.exe", "env/bin/python",
                    ".venv/Scripts/python.exe", ".venv/bin/python"):
            if (self.root / rel).is_file():
                return rel
        import sys
        return sys.executable

    def verify(self, paths=None) -> str:
        """运行受当前改动影响的测试并返回输出。映射规则：反向 import 图定位
        「改动模块 → 导入它的测试文件」，映射为空跑全量。测试通过会推进"验证点"——
        收尾闸门据此判断是否存在未验证的编辑。
        pytest 用 -x --tb=short -q：失败即停 + 短栈，失败段落在输出尾部，
        _truncate 保尾即保留精准失败点，不被几千行 passed 噪声淹没。"""
        st = self.ensure_verify_state()
        if not st["framework"]:
            return ("未检测到测试框架（pytest/npm）。有测试就建 tests/ 目录或 "
                    "pytest.ini，或直接用 run_command 跑你的测试命令。")
        targets = []
        if isinstance(paths, str):
            paths = [paths]
        for rel in paths or []:
            targets.append(self._safe_path(str(rel)))
        if not targets and st["framework"] == "pytest":
            targets = self._affected_tests()
        py = self._python_cmd()
        if st["framework"] == "npm":
            cmd = "npm test"
        elif targets:
            quoted = " ".join(f'"{t.relative_to(self.root).as_posix()}"' for t in targets)
            cmd = f'"{py}" -m pytest {quoted} -q -x --tb=short'
        else:
            cmd = f'"{py}" -m pytest -q -x --tb=short'
        # 走 run_command：防护/日志/超时/测试运行摘要/验证点更新全部复用
        return f"[verify] {cmd}\n" + self.run_command(cmd)

    def update_plan(self, steps, goal: str = None) -> str:
        """提交**完整**的计划列表（不是增量）。每步含 step 与 status
        （pending/in_progress/completed/blocked）。计划是受保护契约，只有本工具能写。"""
        import plan as PLAN
        try:
            p = PLAN.update(self.root, steps, goal=goal)
        except PLAN.PlanError as e:
            return f"计划被拒绝：{e}"
        self._plan_event(p)
        out = PLAN.render(p)
        blocked = PLAN.blocked_steps(p)
        if blocked:                       # 显式报告：模型必须看到"需要人工介入"
            out += "\n⛔ 已标记阻塞：" + "；".join(
                f"第 {s['id']} 步（{s.get('reason', '')}）" for s in blocked)
        return out

    def _plan_event(self, plan) -> None:
        """通知界面刷新计划卡片（TTY 打印紧凑进度，管道发结构化事件）。"""
        import plan as PLAN
        if _is_tty():
            print(PLAN.render(plan, marks=False))
        else:
            print(config.PLAN_SENTINEL
                  + json.dumps({"plan": plan, "text": PLAN.render(plan)}, ensure_ascii=False),
                  flush=True)

    def search_history(self, query: str, limit: int = 8) -> str:
        """检索**历史会话记录**（含所有轮的用户原话、助手文本、工具输出）。

        何时用：想不起早前讨论/否决过的方案、需要找回原始报错或用户原话时
        （这些细节在上下文压缩后可能已不在当前对话里）。
        只读 sessions/ 目录、结果脱敏并限量；同一内容在多轮/多角色重复出现时
        只留一条（用户原话优先），单会话限额——不被一个会话刷屏。"""
        rx = re.compile(query, re.IGNORECASE) if query else None
        if rx is None:
            raise ValueError("query 不能为空（支持正则）")
        # ReDoS 防护：re 模块无超时参数，灾难性回溯（如 (a+)+、a++）会卡死引擎。
        # 限长 + 拒绝嵌套量词两个明显特征，误伤率低（连续量词几乎必是笔误或恶意）
        if len(query) > 200:
            raise ValueError("query 过长（>200 字符），请缩小搜索范围")
        if _RE_DOS.search(query):
            raise ValueError("query 疑似含嵌套量词（ReDoS 风险），请简化后重试")
        base = self.root / config.SESSION_DIR
        if not base.is_dir():
            return "没有历史会话记录"
        limit = max(1, int(limit))
        per_cap = max(2, limit // 4)      # 单会话限额：会话足够多时不被一个刷屏
        files = sorted(base.glob("session-*.jsonl"),
                       key=lambda p: p.stat().st_mtime, reverse=True)[:30]
        best = {}                         # text -> (角色优先级, 文件, 行号, 片段)
        order = []                        # 首次发现的 text 顺序（稳定去重）
        scanned = 0
        for f in files:
            try:
                fh = open(f, encoding="utf-8", errors="replace")
            except OSError:
                continue
            with fh:                      # 逐行流式读：单个会话文件可能很大
                for idx, raw in enumerate(fh, 1):
                    raw = raw.rstrip("\n")
                    scanned += 1
                    if not rx.search(raw):
                        continue
                    snippet = self._history_snippet(raw)
                    if not snippet:
                        continue
                    role = snippet[1:snippet.find("]")] if snippet.startswith("[") else "?"
                    text = snippet.split("] ", 1)[-1]
                    rank = {"user": 0, "assistant": 1}.get(role, 2)
                    if text not in best:
                        best[text] = (rank, f.name, idx, snippet)
                        order.append(text)
                    elif rank < best[text][0]:
                        best[text] = (rank, f.name, idx, snippet)   # 用户原话优先
        if not order:
            return f"未找到匹配（已检索 {len(files)} 个会话文件、{scanned} 条记录）"
        candidates = sorted((best[t] for t in order), key=lambda e: e[0])
        hits, counts = [], {}
        for _rank, fname, idx, snippet in candidates:
            if counts.get(fname, 0) >= per_cap:
                continue
            counts[fname] = counts.get(fname, 0) + 1
            hits.append(f"[{fname} 第{idx}条] {snippet}")
            if len(hits) >= limit:
                break
        return ("[历史档案] query=" + query + "\n" + "\n".join(hits)
                + f"\n（共 {len(files)} 个会话文件、{scanned} 条记录；"
                  f"重复内容已去重、单会话限 {per_cap} 条；如需更多可调整 query）")

    @staticmethod
    def _history_snippet(raw: str, width: int = 180) -> str:
        """从会话 JSONL 行里提取可读片段（用户/助手文本、工具输出），并脱敏。"""
        try:
            ev = json.loads(raw)
        except ValueError:
            return ""
        m = ev.get("msg") or {}
        role = m.get("role") or ev.get("type") or "?"
        c = m.get("content")
        text = ""
        if isinstance(c, str):
            text = c
        elif isinstance(c, list):
            text = " ".join(p.get("text", "") for p in c
                            if isinstance(p, dict) and p.get("type") == "text")
        if not text and m.get("tool_calls"):
            text = "调用工具: " + ",".join(
                tc.get("function", {}).get("name", "?") for tc in m["tool_calls"])
        text = " ".join(text.split())
        if not text:
            return ""
        # 档案里可能有历史工具输出带出的密钥/PII → 一律脱敏后再进上下文
        text = redact(text)
        return f"[{role}] " + (text[:width] + "…" if len(text) > width else text)

    def _rg_exe(self):
        """定位 ripgrep：RG_PATH 环境变量 > 随包分发目录 > PATH。
        有 rg 用 rg（快 10-100×，天然遵守 .gitignore）；没有回退纯 Python 扫描——
        不引入硬依赖。随包分发的 rg 在 exe 同目录或 PyInstaller 解包目录（_MEIPASS）。"""
        exe = os.environ.get("RG_PATH")
        if exe and Path(exe).is_file():
            return exe
        name = "rg.exe" if os.name == "nt" else "rg"
        bases = []
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            bases.append(Path(meipass))
        if getattr(sys, "frozen", False):
            bases.append(Path(sys.executable).parent)
        for base in bases:
            cand = base / name
            if cand.is_file():
                return str(cand)
        return shutil.which("rg")

    def grep(self, pattern: str, glob: str = "**/*") -> str:
        """用正则搜索文件内容，返回 文件:行号:该行内容。本机装有 ripgrep 时
        自动用 rg 加速（回退纯 Python；两者结果格式一致）。"""
        self.read_keys.add(f"grep:{pattern}")
        bad = self._check_glob_scope(glob)
        if bad:
            return bad
        rg = self._rg_exe()
        if rg:
            out = self._grep_rg(rg, pattern, glob)
            if out is not None:
                return out
        return self._grep_py(pattern, glob)

    def _grep_rg(self, rg: str, pattern: str, glob: str):
        """ripgrep 路径。pattern 用了 rust regex 不支持的语法（环视/反向引用等）
        或 rg 失败时返回 None → 回退 Python 实现。"""
        cmd = [rg, "--line-number", "--no-heading", "--color", "never",
               "--hidden", "--max-filesize", "2M", "--max-columns", "300",
               "--glob", glob]
        for d in sorted(IGNORE_DIRS):
            cmd += ["--glob", f"!**/{d}/**"]
        for vdir in sorted(self._venv_dirnames()):  # rg 只认 .gitignore：临时目录/
            cmd += ["--glob", f"!{vdir}/**"]        # 无 gitignore 的项目里 venv 也别扫
        cmd += ["-e", pattern, "."]
        try:
            kwargs = {"capture_output": True, "text": True, "encoding": "utf-8",
                      "errors": "replace", "timeout": 30, "cwd": self.root,
                      "env": _child_env()}
            if os.name == "nt":           # GUI 进程里不能闪控制台窗口
                kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            proc = subprocess.run(cmd, **kwargs)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if proc.returncode not in (0, 1):     # 0=有匹配 1=无匹配 2+=错误
            return None
        if proc.returncode == 1:
            return "没有匹配"
        hits = []
        for line in (proc.stdout or "").splitlines():
            parts = line.split(":", 2)
            if len(parts) < 3:
                continue
            rel, n, content = parts[0], parts[1], parts[2]
            try:                              # rg 已遵守 .gitignore，这里再过一遍
                if not self._searchable(self.root / rel):  # 工具级忽略（.env 等）
                    continue
            except (ValueError, OSError):
                continue
            hits.append((rel, n, content))
        hits.sort(key=lambda t: (t[0], t[1]))  # 与 Python 路径的 文件序+行序 对齐
        results = [f"{rel}:{n}: {c.strip()[:200]}" for rel, n, c in hits[:100]]
        if not results:
            return "没有匹配"
        return self._truncate("\n".join(results)
                              + ("\n[结果已达 100 条上限]" if len(hits) > 100 else ""))

    def _grep_py(self, pattern: str, glob: str) -> str:
        """纯 Python 扫描兜底（无 ripgrep 时）。"""
        rx = re.compile(pattern)
        results = []
        for p in sorted(self.root.glob(glob)):
            try:
                if (not p.is_file() or not self._searchable(p)
                        or p.stat().st_size > 2_000_000):
                    continue
                for n, line in enumerate(
                        p.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                    if rx.search(line):
                        results.append(f"{p.relative_to(self.root)}:{n}: {line.strip()[:200]}")
                        if len(results) >= 100:
                            return self._truncate("\n".join(results) + "\n[结果已达 100 条上限]")
            except OSError:
                continue
        return self._truncate("\n".join(results)) if results else "没有匹配"

    # ---------- web_fetch（查文档：只读 GET，白名单 + SSRF 防护） ----------

    _PRIVATE_HOST = re.compile(
        r"^(localhost$|0\.0\.0\.0$|127\.|10\.|192\.168\.|169\.254\.|"
        r"172\.(1[6-9]|2\d|3[01])\.|\[?::1\]?$)", re.IGNORECASE)

    def _web_allowed_host(self, host: str):
        """返回 None=放行（公网且在白名单体系内），否则返回拒绝原因。
        解析后的 IP 再查一遍私网/环回/链路本地——防 DNS 指向内网（SSRF）。"""
        import ipaddress as _ip
        host = (host or "").lower().strip()
        if not host or self._PRIVATE_HOST.match(host):
            return f"拒绝访问私网/环回地址（SSRF 防护）: {host}"
        try:
            infos = socket.getaddrinfo(host, None)
        except OSError:
            return f"域名解析失败: {host}"
        for info in infos:
            try:
                ip = _ip.ip_address(info[4][0])
            except ValueError:
                continue
            if (ip.is_private or ip.is_loopback or ip.is_link_local
                    or ip.is_reserved or ip.is_multicast):
                return f"拒绝访问私网地址（SSRF 防护）: {host} → {ip}"
        if config.ALLOW_NETWORK:
            return None
        allow = [s.lower() for s in (config.WEB_ALLOW + config.NET_ALLOW) if s]
        if not allow:
            return ("联网白名单未配置：在 .env 设 WEB_ALLOW=docs.python.org,github.com"
                    "（或 ALLOW_NETWORK=1 放开全部公网）")
        if any(host == a or host.endswith("." + a) for a in allow):
            return None
        return f"域名不在白名单（WEB_ALLOW/NET_ALLOW）: {host}"

    @staticmethod
    def _strip_html(html_text: str) -> str:
        """粗粒度 HTML → 纯文本：去 script/style、块级标签转换行、实体反转义。
        专门为喂给模型（查文档）服务，不做完整 DOM 解析。"""
        html_text = re.sub(r"(?is)<(script|style|noscript|svg|head)[^>]*>.*?</\1>", " ", html_text)
        html_text = re.sub(r"(?is)<br\s*/?>|</(p|div|li|h[1-6]|tr|table|pre|section|article)>",
                           "\n", html_text)
        html_text = re.sub(r"(?s)<[^>]+>", " ", html_text)
        html_text = _htmllib.unescape(html_text)
        out, blank = [], 0
        for ln in html_text.splitlines():
            ln = ln.strip()
            blank = blank + 1 if not ln else 0
            if blank > 1:
                continue
            out.append(ln)
        return "\n".join(out).strip()

    def web_fetch(self, url: str, max_chars: int = None) -> str:
        """抓取网页/接口转纯文本（只读 GET）。查官方文档/库用法/报错页用；
        域名受 WEB_ALLOW/NET_ALLOW 白名单与 SSRF 防护约束，结果脱敏并截断。"""
        url = (url or "").strip()
        if not re.match(r"^https?://", url):
            return "URL 必须以 http:// 或 https:// 开头"
        host = urllib.parse.urlsplit(url).hostname or ""
        deny = self._web_allowed_host(host)
        if deny:
            journal.log_event(self.name, "web_fetch", root=self.root,
                              url=url[:200], result="refused")
            return deny
        limit = min(max(500, int(max_chars or config.OUTPUT_LIMIT)), 50_000)
        opener = urllib.request.build_opener(_NoRedirectHandler)
        try:
            current = url
            ctype = ""
            text = ""
            for _hop in range(6):                  # 最多 5 跳，防重定向环
                req = urllib.request.Request(current,
                                             headers={"User-Agent": "jm", "Accept": "*/*"})
                try:
                    resp = opener.open(req, timeout=20)
                except urllib.request.HTTPError as e:
                    if e.code in (301, 302, 303, 307, 308):
                        loc = e.headers.get("Location") or ""
                        if not loc:
                            return "抓取失败: 重定向缺少 Location 头"
                        current = urllib.parse.urljoin(current, loc)
                        nh = urllib.parse.urlsplit(current).hostname or ""
                        deny = self._web_allowed_host(nh)   # SSRF 逐跳复检
                        if deny:
                            journal.log_event(self.name, "web_fetch", root=self.root,
                                              url=url[:200], result="refused",
                                              redirect=current[:200])
                            return f"重定向目标被拒（SSRF 防护）: {deny}"
                        continue
                    raise                               # 其他 HTTP 错误交给外层兜底
                ctype = (resp.headers.get("Content-Type") or "").lower()
                raw = resp.read(2_000_000)            # 硬上限 2MB，防超大响应
                m = re.search(r"charset=([\w-]+)", ctype)
                text = raw.decode(m.group(1) if m else "utf-8", "replace")
                break
            else:
                return "抓取失败: 重定向次数过多"
        except Exception as e:
            journal.log_event(self.name, "web_fetch", root=self.root,
                              url=url[:200], ok=False, error=str(e)[:120])
            return f"抓取失败: {type(e).__name__}: {str(e)[:160]}"
        if "html" in ctype or text.lstrip()[:1] == "<":
            text = self._strip_html(text)
        out = redact(text)
        self.read_keys.add(f"web_fetch:{url[:120]}")  # 探索进度
        journal.log_event(self.name, "web_fetch", root=self.root,
                          url=url[:200], out_chars=min(len(out), limit))
        note = "" if len(out) <= limit else f"\n…（已截断，原文约 {len(out)} 字符）"
        return f"[{url[:120]}]\n" + out[:limit] + note

    # ---------- 注册表 ----------

    def build(self):
        """返回 (registry, schemas)。registry: 名称 -> (描述, 参数 schema, 绑定方法)。"""
        all_tools = {
            "repo_map": (
                "仓库总览（文件树+大小+Python符号）。何时用：任务开始时先看全局、"
                "决定读哪些文件；何时不用：已经知道目标文件路径时直接 read_file",
                {},
                self.repo_map),
            "read_file": (
                "读取文本文件内容，支持 offset/limit 分段读。何时用：编辑前确认原文、"
                "查看具体实现；何时不用：大文件先 grep/repo_map 定位，别整文件读",
                {"path": {"type": "string"}, "offset": {"type": "integer"},
                 "limit": {"type": "integer"}},
                self.read_file),
            "write_file": (
                "创建新文件（.py 先过语法校验；覆盖已存在文件必须先 read_file）。"
                "何时用：新建文件；何时不用：修改已有代码请用 edit_file",
                {"path": {"type": "string"}, "content": {"type": "string"}},
                self.write_file),
            "edit_file": (
                "精确文本替换，支持一次调用批量修改（edits=[{old_string,new_string},...]）。"
                "何时用：修改已有代码；同一文件多处修改用 edits[] 批量完成（原子生效，"
                "任一处匹配失败则整批不应用）；old_string 必须对原始文件唯一，"
                "尽量短但保证唯一。何时不用：整文件重写或新建",
                {"path": {"type": "string"},
                 "edits": {"type": "array", "description": "批量编辑数组，与 old_string 二选一",
                           "items": {"type": "object",
                                     "properties": {"old_string": {"type": "string"},
                                                    "new_string": {"type": "string"}}}},
                 "old_string": {"type": "string", "description": "单处编辑：原文片段"},
                 "new_string": {"type": "string", "description": "单处编辑：替换文本"}},
                self.edit_file),
            "run_command": (
                "在根目录执行 shell 命令（跑测试/编译/查看目录）。注意：网络、依赖"
                "安装和危险命令受策略管控；不要用它代替文件工具读写文件。"
                "长驻进程（dev server/watch 构建）用 background=true 启动，"
                "配 task_output 查看输出",
                {"cmd": {"type": "string"}, "timeout": {"type": "integer"},
                 "background": {"type": "boolean"}},
                self.run_command),
            "verify": (
                "运行受当前改动影响的测试并返回输出（自动把改动的模块映射到引用它的"
                "测试文件；映射不到就跑全量）。何时用：一批编辑完成后、给出总结前"
                "（有未验证编辑时引擎会在收尾时提醒）；何时不用：纯只读分析任务",
                {"paths": {"type": "array",
                           "description": "可选：显式指定要跑的测试文件/目录（相对路径）",
                           "items": {"type": "string"}}},
                self.verify),
            "task_output": (
                "查看/终止后台任务（run_command 的 background=true 启动）。"
                "何时用：dev server、watch 构建、长测试启动后查看输出或需要停止时；"
                "引擎退出时后台任务会被自动终止",
                {"task_id": {"type": "string"}, "stop": {"type": "boolean"}},
                self.task_output),
            "agent_task": (
                "派一个短命只读研究子代理（强模型）调研并返回结论摘要，不写文件、"
                "不污染主对话。何时用：大范围调研（理清模块关系/找所有调用点/评估"
                "改动影响面）这类会消耗大量上下文的探索；何时不用：明确知道要看"
                "哪个文件（直接 read_file）",
                {"task": {"type": "string"}, "max_turns": {"type": "integer"}},
                self.agent_task),
            "glob_files": (
                "按通配符查找文件名。何时用：知道文件名特征（如 *_test.py）；"
                "何时不用：按内容找用 grep",
                {"pattern": {"type": "string"}},
                self.glob_files),
            "grep": (
                "用正则搜索文件内容。何时用：知道代码内容特征、定位报错符号；"
                "何时不用：按文件名找用 glob_files",
                {"pattern": {"type": "string"}, "glob": {"type": "string"}},
                self.grep),
            "find_symbol": (
                "按名称查 Python 类/函数的定义与引用（文件:行号 签名）。"
                "何时用：跨文件修改前确认影响面、找调用方/被调方；"
                "何时不用：按内容模糊搜用 grep；方法名也走 grep",
                {"query": {"type": "string"}},
                self.find_symbol),
            "web_fetch": (
                "抓取网页/文档为纯文本（只读 GET）。何时用：查官方文档、库用法、"
                "报错页；域名须在 WEB_ALLOW/NET_ALLOW 白名单内，私网地址一律拒绝；"
                "何时不用：代码库内的问题（用 grep/find_symbol）",
                {"url": {"type": "string"}, "max_chars": {"type": "integer"}},
                self.web_fetch),
            "update_plan": (
                "提交完整计划列表（每次都必须给全部步骤，不是增量）。"
                "每步 {step, status}，status ∈ pending/in_progress/completed，"
                "最多一个 in_progress。何时用：规划阶段建立计划、执行阶段推进状态；"
                "何时不用：闲聊/单步小任务无需计划",
                {"steps": {"type": "array",
                           "items": {"type": "object",
                                     "properties": {"step": {"type": "string"},
                                                    "status": {"type": "string"}}}},
                 "goal": {"type": "string"}},
                self.update_plan),
            "search_history": (
                "检索历史会话档案（历轮用户原话、助手文本、工具输出）。"
                "何时用：想不起以前讨论/否决过什么方案、要找原始报错或用户原话"
                "（这些细节在上下文压缩后可能已不在当前对话里）；"
                "何时不用：查代码用 grep（本工具只搜 sessions/）",
                {"query": {"type": "string"}, "limit": {"type": "integer"}},
                self.search_history),
        }
        # readonly（含计划模式）：只读工具 + update_plan（计划文件是状态不是代码）；
        # worker 不带 agent_task（防止子代理套子代理层层放大）
        if self.role == "readonly":
            names = ["read_file", "glob_files", "grep", "repo_map", "find_symbol",
                     "web_fetch", "update_plan"]
        elif self.role == "worker":
            names = [n for n in all_tools if n != "agent_task"]
        else:
            names = list(all_tools)
        registry = {n: all_tools[n] for n in names}
        schemas = [{
            "type": "function",
            "function": {
                "name": n,
                "description": registry[n][0],
                "parameters": {
                    "type": "object",
                    "properties": registry[n][1],
                    "required": [k for k in registry[n][1]
                                 if k not in _OPTIONAL_PARAMS],
                },
            },
        } for n in registry]
        return registry, schemas


# schema 中有默认值的可选参数（不必出现在 required 里）
_OPTIONAL_PARAMS = {"offset", "limit", "timeout", "glob", "background", "stop",
                    "old_string", "new_string", "edits", "max_chars", "paths",
                    "max_turns"}

# 同文件写入串行化（对齐 pi.dev file-mutation-queue：同文件排队，不同文件并行）
# 引用计数：最后一个持有者退出时删条目，避免长寿进程（Web 常驻引擎）按文件数无限增长
_file_locks: dict = {}
_file_locks_guard = threading.Lock()


@contextlib.contextmanager
def _file_lock(p: Path):
    key = str(p).lower()
    with _file_locks_guard:
        entry = _file_locks.get(key)
        if entry is None:
            entry = _file_locks[key] = [threading.Lock(), 0]
        entry[1] += 1
    try:
        with entry[0]:
            yield
    finally:
        with _file_locks_guard:
            entry[1] -= 1
            if entry[1] <= 0 and _file_locks.get(key) is entry:
                del _file_locks[key]