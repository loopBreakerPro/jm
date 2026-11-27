"""tools.py 模块级常量与辅助函数（从 tools.py 迁出）：正则防护表、glob 翻译、
文件锁、Windows Job Object、进程树清理、diff hunk 工具等。tools.py 显式
re-export 全部名字，外部 `from tools import X` 用法不受影响。"""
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
import stat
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
# jm 自身安装目录（引擎源码所在目录）：requirements.txt 仅在此目录内受保护，
# 普通项目的依赖清单应可正常更新（避免反向误伤）

def scan_links(src: Path):
    """枚举 src 树内的符号链接/目录联接（junction）条目，返回相对 posix 路径。
    Windows 目录联接 is_symlink() 返回 False，须查 reparse 属性；shutil.copytree
    （symlinks=False）会走进联接把链接目标的内容照单全收——worker 目录集成、
    删除前备份等"复制不可信树"的场景必须先过这里。"""
    out = []
    root_posix = Path(src)
    for dirpath, dirnames, filenames in os.walk(src, followlinks=False):
        rel_dir = Path(dirpath).relative_to(root_posix).as_posix()
        entries = [(d, True) for d in dirnames] + [(f, False) for f in filenames]
        for name, is_dir in entries:
            p = Path(dirpath) / name
            linked = p.is_symlink()
            if not linked and is_dir and os.name == "nt":
                try:
                    linked = bool(os.lstat(p).st_file_attributes
                                  & stat.FILE_ATTRIBUTE_REPARSE_POINT)
                except OSError:
                    linked = False
            if linked:
                out.append((rel_dir + "/" + name) if rel_dir != "." else name)
                if is_dir:
                    dirnames.remove(name)      # 链接目录不深入（目标内容不枚举）
    return out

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


_OPTIONAL_PARAMS = {"offset", "limit", "timeout", "glob", "background", "stop",
                    "old_string", "new_string", "edits", "max_chars", "paths",
                    "max_turns"}

# 同文件写入串行化（对齐 pi.dev file-mutation-queue：同文件排队，不同文件并行）
# 引用计数：最后一个持有者退出时删条目，避免长寿进程（Web 常驻引擎）按文件数无限增长
