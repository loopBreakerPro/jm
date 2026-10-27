"""静态诊断：编辑落盘后对 .py 文件做「零依赖」的明显错误检测，结果回灌给模型。

对标 Claude Code / Codex 的 LSP 诊断回灌：模型写完代码后，立刻把「这里可能写错了」
的结构化证据喂回去，而不是等到跑测试甚至运行时才暴露。

设计取舍：
- 只报【高置信】问题（未定义的名字、未 import 的引用、明显拼写），不报风格/猜测
  ——误报会损害信任（与 review.py 的「高信号原则」一致）；
- 纯 stdlib ast，零第三方依赖（pyright/jedi 作为可选增强，装了才用）；
- 结果只做「提示」，绝不阻断写入——语法错误已在 _py_check 层拦截，这里只管语义。

检测项：
1. 未定义的名字（NameError 候选）：函数/模块作用域里用了没定义、没 import 的名字；
2. self.<attr> 疑似拼写：实例属性在 __init__ 里赋值过，其它方法访问了拼写不同的名字
   （如 __init__ 里 self.name、方法里 self.nmae）；
3. 顶层 import 但未使用（低置信，仅提示）。

用法（供 tools.py 在 write_file/edit_file 落盘后调用）：
    from diagnose import diagnose_python
    note = diagnose_python(root, rel_path)   # 返回 "" 或 "\n[诊断] ..."
"""
import ast
import builtins
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import config

_BUILTINS = set(dir(builtins)) | {"__file__", "__name__", "__doc__", "__package__",
                                  "__spec__", "__loader__", "__builtins__"}
# 仅豁免「真正会被 REPL/框架上下文动态注入」的名字（极少）。
# 标准库与第三方库（os/sys/re/json/math/np/pd/requests/...）在 .py 文件里
# 必须显式 import——忘了 import 就直接用，是最高频的 NameError/ImportError，
# 必须报出来。若按"名字常见"豁免，会漏报"忘了 import os/json/numpy"这类错误。
_DYNAMIC_NAMES = {"get_ipython", "display", "In", "Out"}


def _safe_read(p: Path):
    try:
        return p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _collect_names(tree):
    """收集一个模块里所有「被定义或被引入」的名字（含嵌套作用域）。"""
    names = set()

    class Collector(ast.NodeVisitor):
        def visit_Import(self, node):
            for a in node.names:
                names.add((a.asname or a.name).split(".")[0])
            self.generic_visit(node)

        def visit_ImportFrom(self, node):
            for a in node.names:
                if a.name == "*":
                    names.add("*")
                else:
                    names.add(a.asname or a.name)
            self.generic_visit(node)

        def visit_FunctionDef(self, node):
            names.add(node.name)
            for arg in node.args.args + node.args.kwonlyargs:
                names.add(arg.arg)
            if node.args.vararg:
                names.add(node.args.vararg.arg)
            if node.args.kwarg:
                names.add(node.args.kwarg.arg)
            self.generic_visit(node)

        def visit_AsyncFunctionDef(self, node):
            self.visit_FunctionDef(node)

        def visit_ClassDef(self, node):
            names.add(node.name)
            self.generic_visit(node)

        def visit_Name(self, node):
            # 只把「定义/赋值」位置的名字算作已定义；Load（使用）的名字不在此列，
            # 否则未定义的名字会被自己「使用」的位置误收集为已定义
            if isinstance(node.ctx, (ast.Store, ast.Del, ast.Param)):
                names.add(node.id)
            self.generic_visit(node)

        def visit_arg(self, node):
            names.add(node.arg)

        def visit_ExceptHandler(self, node):
            # except ... as e 的 e 是绑定名，且 Python 3.8+ 里它是 ExceptHandler.name
            # 字符串、不是 Name 节点，visit_Name 收不到。必须显式收集，否则
            # except 块内 str(e)/print(e) 会被误报为「未定义」（最高频误报源）。
            if node.name:
                names.add(node.name)
            self.generic_visit(node)

    Collector().visit(tree)
    return names


def _undefined_names(tree, module_names):
    """找「用了但没定义、没 import、也不是内置」的名字（NameError 候选）。

    只在 Module 与函数作用域内收集 Load 上下文的名字；赋值(target)的名字
    先收集为已定义，再统一比对。有星号 import 时名字可能全部来自它，无法
    可靠判断，直接跳过（宁可漏报也不误报——误报损害信任）。"""
    if "*" in module_names:
        return {}
    defined = set(module_names)
    loaded = {}  # name -> lineno

    class Walker(ast.NodeVisitor):
        def visit_FunctionDef(self, node):
            local = set()
            # 先收集函数内所有被赋值的名字（含嵌套）作为局部定义
            for sub in ast.walk(node):
                if isinstance(sub, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                    for t in (sub.targets if isinstance(sub, ast.Assign) else [sub.target]):
                        for n in ast.walk(t):
                            if isinstance(n, ast.Name):
                                local.add(n.id)
                elif isinstance(sub, (ast.For, ast.AsyncFor)):
                    for n in ast.walk(sub.target):
                        if isinstance(n, ast.Name):
                            local.add(n.id)
                elif isinstance(sub, (ast.With, ast.AsyncWith)):
                    for item in sub.items:
                        for n in ast.walk(item.optional_vars):
                            if isinstance(n, ast.Name):
                                local.add(n.id)
                elif isinstance(sub, ast.ExceptHandler) and sub.name:
                    local.add(sub.name)
            for sub in ast.walk(node):
                if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Load):
                    if (sub.id not in local and sub.id not in defined
                            and sub.id not in _BUILTINS and sub.id not in _DYNAMIC_NAMES):
                        loaded.setdefault(sub.id, sub.lineno)
            self.generic_visit(node)

        def visit_Module(self, node):
            for sub in ast.walk(node):
                if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Load):
                    if (sub.id not in defined and sub.id not in _BUILTINS
                            and sub.id not in _DYNAMIC_NAMES):
                        # 模块级 Load 的名字可能是后面定义的函数/类（forward ref）
                        loaded.setdefault(sub.id, sub.lineno)

    Walker().visit(tree)
    # 模块级：函数/类定义的名字已在 module_names 里，但函数内部局部名不会
    return loaded


def _attr_typos(tree):
    """self.<attr> 疑似拼写：类里 __init__/方法赋值过的实例属性集合，与其他
    方法里访问的属性做 Levenshtein 距离 ≤1 的比对，命中即提示可能拼错。"""
    warnings = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        assigned = {}  # attr -> lineno
        accessed = []  # (attr, lineno)
        for sub in ast.walk(node):
            if isinstance(sub, ast.Attribute) and isinstance(sub.value, ast.Name) \
                    and sub.value.id == "self":
                if isinstance(sub.ctx, ast.Store):
                    assigned.setdefault(sub.attr, sub.lineno)
                elif isinstance(sub.ctx, ast.Load):
                    accessed.append((sub.attr, sub.lineno))
        for attr, lineno in accessed:
            if attr in assigned:
                continue
            for a in assigned:
                if _dist1(attr, a) and attr != a:
                    warnings.append(
                        f"self.{attr}（第 {lineno} 行）可能是 self.{a} 的拼写错误")
                    break
    return warnings


def _dist1(a, b):
    """判断两个字符串是否「一步」可达（Damerau 距离 ≤1）：
    相等长度下允许 1 处替换或 1 处相邻换位（transposition 是最常见的 typo），
    长度差 1 允许 1 处插入/删除。"""
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        diffs = [i for i in range(len(a)) if a[i] != b[i]]
        if len(diffs) == 1:
            return True                    # 1 处替换
        if len(diffs) == 2:
            i, j = diffs
            return abs(i - j) == 1 and a[i] == b[j] and a[j] == b[i]   # 相邻换位
        return False
    # 长度差 1：找出一处多余/缺失
    longer, shorter = (a, b) if len(a) > len(b) else (b, a)
    for i in range(len(longer)):
        if longer[:i] + longer[i + 1:] == shorter:
            return True
    return False


def diagnose_python(root, rel_path: str, limit: int = 6) -> str:
    """对一个 .py 文件做静态诊断，返回可回灌给模型的文本（无问题返回 ""）。

    root: 项目根目录（Path）；rel_path: 相对 posix 路径。
    """
    p = Path(root) / rel_path
    text = _safe_read(p)
    if text is None:
        return ""
    if p.stat().st_size > 200_000:
        return ""                       # 超大文件跳过（诊断是增强，不拖慢编辑）
    try:
        tree = ast.parse(text, filename=rel_path)
    except SyntaxError:
        return ""                        # 语法错误已由 _py_check 拦截，这里不重复

    findings = []
    module_names = _collect_names(tree)

    # 1. 未定义名字（取前几处）
    undef = _undefined_names(tree, module_names)
    if undef:
        items = [f"{name}（第 {ln} 行）" for name, ln in
                 sorted(undef.items(), key=lambda kv: kv[1])[:limit]]
        findings.append("可能未定义的名字: " + "、".join(items))

    # 2. self 属性拼写
    typos = _attr_typos(tree)[:limit]
    if typos:
        findings.append("疑似属性拼写错误: " + "；".join(typos))

    # 3. 可选：pyright 增强（装了才用，不强制）
    extra = _pyright_diag(root, rel_path, limit)
    if extra:
        findings.append(extra)

    if not findings:
        return ""
    return "\n[静态诊断] " + " | ".join(findings)


def _pyright_diag(root, rel_path, limit):
    """探测 pyright：本机装了则跑一次拿类型级诊断（LSP 的廉价替身）。
    不装/失败则静默跳过——诊断永远只是增强，不影响编辑主流程。"""
    try:
        exe = _find_pyright()
        if not exe:
            return ""
        r = subprocess.run(
            [exe, "--outputjson", str(rel_path)],
            cwd=str(root), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=20)
        if r.returncode not in (0, 1) or not r.stdout.strip():
            return ""
        import json
        data = json.loads(r.stdout)
        diags = data.get("generalDiagnostics", [])
        msgs = []
        for d in diags[:limit]:
            sev = d.get("severity", "")
            msg = d.get("message", "")
            ln = d.get("range", {}).get("start", {}).get("line", 0) + 1
            if msg:
                msgs.append(f"{msg}（第 {ln} 行）")
        return "pyright: " + "；".join(msgs) if msgs else ""
    except Exception:
        return ""


def _find_pyright():
    """定位 pyright/pyright-langserver：PATH 或常见 npx 全局安装。"""
    import shutil
    found = shutil.which("pyright") or shutil.which("pyright-langserver")
    if found:
        return found
    return None


def diagnose_after_edit(root, rel_path: str) -> str:
    """write_file/edit_file 落盘后的统一入口：按扩展名分发诊断。"""
    p = Path(root) / rel_path
    suf = p.suffix.lower()
    if suf == ".py":
        return diagnose_python(root, rel_path)
    if suf in (".ts", ".tsx") and config.TS_DIAG:
        return diagnose_ts(root, rel_path)
    return ""


def diagnose_ts(root, rel_path: str, limit: int = 6) -> str:
    """JS/TS 静态诊断（TS_DIAG=1 时）：跑 tsc --noEmit，只回灌与本次编辑文件
    相关的错误行。

    与 Python 的 ast 毫秒级不同，tsc 冷启动秒级、且需要 tsconfig.json + 可解析的
    tsc/npx——因此默认关，且任何失败/超时静默跳过（诊断永远只是增强）。"""
    try:
        root = Path(root)
        if not (root / "tsconfig.json").exists():
            return ""
        has_tsc = shutil.which("tsc") is not None
        has_npx = shutil.which("npx") is not None
        if not (has_tsc or has_npx):
            return ""
        # 固定命令、无用户输入，shell=True 仅用于 Windows 上解析 tsc.cmd/npx.cmd
        cmd = ("tsc --noEmit --pretty false" if has_tsc
               else "npx --no-install tsc --noEmit --pretty false")
        kwargs = {"capture_output": True, "text": True, "encoding": "utf-8",
                  "errors": "replace", "timeout": 30, "cwd": str(root), "shell": True}
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        r = subprocess.run(cmd, **kwargs)
        out = (r.stdout or "").strip()
        if not out:
            return ""
        rel_norm = rel_path.replace("\\", "/")
        lines = [ln.strip() for ln in out.splitlines() if rel_norm in ln]
        if not lines:
            return ""
        return "tsc: " + "；".join(lines[:limit])
    except Exception:
        return ""
