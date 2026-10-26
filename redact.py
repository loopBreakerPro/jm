"""敏感信息脱敏与扫描：用于压缩占位符、子代理报告、日志、屏幕输出。

只做规则级（正则）脱敏，不调用第三方 LLM——压缩链路本身不应扩大外泄面。
注意：脱敏 ≠ 匿名化。路径 + 时间 + 项目名等组合仍可能重识别，
严格场景应在调用方减少保留的字段（见 README「安全与隐私」一节）。
"""
import re

# (标签, 正则, 替换) —— redact() 与 scan_secrets() 共用
_RULES = [
    ("私钥块", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?"
                          r"-----END [A-Z ]*PRIVATE KEY-----"), "-----PRIVATE KEY***-----"),
    ("api_key", re.compile(r"sk-[A-Za-z0-9_-]{8,}"), "sk-***"),
    ("aws_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "AKIA***"),
    ("github_token", re.compile(r"\b(?:ghp|gho|ghs|ghu|ghr)_[A-Za-z0-9]{36}\b"), "gh***"),
    ("github_pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{22,}\b"), "github_pat***"),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"), "AIza***"),
    ("slack_token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b"), "xox***"),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]*"), "JWT***"),
    # 凭据值允许"带引号的完整串"（引号内可含空格），否则 token: "abc def" 只遮住前半段
    ("凭据", re.compile(r"(?i)\b(password|passwd|pwd|token|secret|api[_-]?key|auth)"
                        r"(\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|[^\s\"',;]+)"), r"\1\2***"),
    ("bearer", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._-]{10,}"), "Bearer ***"),
    ("url凭据", re.compile(r"(://[^/\s:@]+):[^/\s@]+@"), r"\1:***@"),
    ("邮箱", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "***@***"),
    ("长哈希", re.compile(r"\b[A-Fa-f0-9]{32,}\b"), "<hex32+>"),
]

# 仅用于扫描告警、不参与 redact 替换的模式（避免过度掩盖日志里需要的路径/地址）
_SCAN_ONLY = [
    ("内网地址", re.compile(r"\b(10\.\d{1,3}\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}"
                            r"|172\.(1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3})\b")),
]


def redact(text: str) -> str:
    """对文本做规则级脱敏，返回新字符串；无匹配时原样返回。"""
    for _, rx, rep in _RULES:
        text = rx.sub(rep, text)
    return text


def scan_secrets(text: str):
    """扫描文本中的敏感信息，返回命中的标签列表（用于写入告警，不阻断）。"""
    hits = [name for name, rx, _ in _RULES if rx.search(text)]
    hits += [name for name, rx in _SCAN_ONLY if rx.search(text)]
    return hits


def strip_surrogates(obj):
    """递归剥离字符串中的未配对代理字符（\\ud800-\\udfff）。

    模型偶发输出 lone surrogate（如 \\udc80），json.dumps(ensure_ascii=False) 不报错，
    但写入 UTF-8 文件时抛 UnicodeEncodeError: surrogates not allowed——曾导致引擎
    在会话持久化时崩溃（已取证）。encode('utf-8','ignore') 对合法字符无损。"""
    if isinstance(obj, str):
        return obj.encode("utf-8", "ignore").decode("utf-8")
    if isinstance(obj, dict):
        # key 也可能带 lone surrogate（模型输出的 JSON 对象），一并剥离
        return {strip_surrogates(k): strip_surrogates(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [strip_surrogates(v) for v in obj]
    return obj
