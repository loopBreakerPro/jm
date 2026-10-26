"""R65：编程能力升级——符号索引与引用热度、find_symbol、web_fetch 安全、
GBK 编码保持、ripgrep 加速与 Python 兜底。"""
import subprocess
from types import SimpleNamespace

import pytest

import config
import tools as _tmod
from tools import Toolset


def _ts(tmp_path, role="main"):
    config.CMD_MEM_LIMIT_MB = 0
    return Toolset(tmp_path, role, name="t")


def _repo(tmp_path):
    (tmp_path / "core.py").write_text(
        '"""核心模块。"""\n'
        "class Engine:\n"
        "    def start(self):\n"
        "        return 1\n\n"
        "def run(name):\n"
        "    return name\n", encoding="utf-8")
    (tmp_path / "app.py").write_text(
        "import core\n"
        "from core import Engine\n\n"
        "def main():\n"
        "    e = core.Engine()\n"
        "    return core.run('y')\n", encoding="utf-8")
    (tmp_path / "broken.py").write_text("def oops(:\n", encoding="utf-8")


# ===== ① repo_map：符号索引 + 被引用热度 =====

def test_repo_map_ranks_by_references(tmp_path):
    _repo(tmp_path)
    m = _ts(tmp_path).repo_map()
    assert "core.py（被引用 2）" in m            # import core + from core import
    assert "class Engine" in m and "def run(name)" in m
    assert "app.py" in m and "def main()" in m
    assert "按被引用热度" in m


def test_repo_map_survives_syntax_error(tmp_path):
    _repo(tmp_path)
    m = _ts(tmp_path).repo_map()
    assert "broken.py" in m                      # 坏文件在文件树里
    assert "oops" not in m                       # 但不进符号索引、不崩


# ===== ② find_symbol：定义 + 引用 =====

def test_find_symbol_defs_and_refs(tmp_path):
    _repo(tmp_path)
    ts = _ts(tmp_path)
    out = ts.find_symbol("Engine")
    assert "[定义] core.py:2 class Engine" in out
    assert "app.py:5" in out or "app.py:6" in out    # 引用行
    assert "core.py:2" in out                    # 定义行本身也命中 \bEngine\b
    out2 = ts.find_symbol("run")
    assert "[定义] core.py:6 def run(name)" in out2
    assert "app.py:6" in out2


def test_find_symbol_missing_and_methods(tmp_path):
    _repo(tmp_path)
    ts = _ts(tmp_path)
    out = ts.find_symbol("no_such_sym")
    assert "未找到符号" in out
    out2 = ts.find_symbol("start")               # 方法不在顶层索引
    assert "未找到符号" in out2 and "grep" in out2
    with pytest.raises(ValueError):
        ts.find_symbol("")


# ===== ③ web_fetch：白名单 + SSRF 防护 + 纯文本转换 =====

def test_web_fetch_refusals(tmp_path, monkeypatch, config_module):
    ts = _ts(tmp_path)
    assert "http" in ts.web_fetch("ftp://example.com")       # 协议
    assert "SSRF" in ts.web_fetch("http://127.0.0.1/x")
    assert "SSRF" in ts.web_fetch("http://localhost/x")
    assert "SSRF" in ts.web_fetch("http://192.168.1.5/x")
    monkeypatch.setattr(config_module, "ALLOW_NETWORK", False)
    monkeypatch.setattr(config_module, "WEB_ALLOW", ["docs.python.org"])
    monkeypatch.setattr(config_module, "NET_ALLOW", [])
    out = ts.web_fetch("https://example.com/guide")
    assert "不在白名单" in out
    assert "WEB_ALLOW" in ts.web_fetch("https://other.org/")   # 白名单未覆盖


def test_strip_html():
    html = ("<html><head><style>x{}</style></head><body>"
            "<p>a&amp;b</p><script>evil()</script><div>c</div></body></html>")
    out = Toolset._strip_html(html)
    assert "a&b" in out and "c" in out
    assert "evil" not in out and "<p>" not in out and "style" not in out


# ===== ④ GBK 编码保持 =====

def test_gbk_file_survives_edit(tmp_path, monkeypatch):
    monkeypatch.setattr(_tmod, "_confirm", lambda prompt: True)
    ts = _ts(tmp_path)
    p = tmp_path / "g.py"
    p.write_bytes("X = '中文'\n".encode("gbk"))
    ts.read_file("g.py")
    ts.edit_file("g.py", "中文", "中文2")
    assert p.read_bytes() == "X = '中文2'\n".encode("gbk")   # 仍是 GBK，不丢字


def test_gbk_upgrades_to_utf8_when_needed(tmp_path, monkeypatch):
    monkeypatch.setattr(_tmod, "_confirm", lambda prompt: True)
    ts = _ts(tmp_path)
    p = tmp_path / "g.py"
    p.write_bytes("X = '中文2'\n".encode("gbk"))
    ts.edit_file("g.py", "中文2", "中文3 🎉")          # GBK 表示不了 emoji
    raw = p.read_bytes()
    assert "中文3 🎉".encode("utf-8") in raw           # 整文件升级 UTF-8，不静默丢字


# ===== ⑤ grep：rg 加速与 Python 兜底 =====

def test_grep_python_fallback_forced(tmp_path, monkeypatch):
    _repo(tmp_path)
    ts = _ts(tmp_path)
    monkeypatch.setattr(ts, "_rg_exe", lambda: None)
    out = ts.grep("Engine")
    assert "app.py:5: " in out or "app.py:6: " in out
    assert "core.py:2" in out


def test_grep_rg_output_format(tmp_path, monkeypatch):
    _repo(tmp_path)
    ts = _ts(tmp_path)
    monkeypatch.setattr(ts, "_rg_exe", lambda: "rg")

    def fake_run(cmd, **kwargs):
        assert "rg" in cmd and "-e" in cmd
        return SimpleNamespace(returncode=0, stdout="app.py:5:    e = core.Engine()\n",
                               stderr="")

    monkeypatch.setattr(_tmod.subprocess, "run", fake_run)
    out = ts.grep("Engine")
    assert "app.py:5: " in out


def test_grep_rg_error_falls_back_to_python(tmp_path, monkeypatch):
    _repo(tmp_path)
    ts = _ts(tmp_path)
    monkeypatch.setattr(ts, "_rg_exe", lambda: "rg")

    def fake_run(cmd, **kwargs):
        return SimpleNamespace(returncode=2, stdout="", stderr="regex parse error")

    monkeypatch.setattr(_tmod.subprocess, "run", fake_run)
    out = ts.grep("Engine")                      # rg 失败 → Python 兜底仍有结果
    assert "app.py" in out or "core.py" in out


def test_grep_no_match_with_rg(tmp_path, monkeypatch):
    _repo(tmp_path)
    ts = _ts(tmp_path)
    monkeypatch.setattr(ts, "_rg_exe", lambda: "rg")

    def fake_run(cmd, **kwargs):
        return SimpleNamespace(returncode=1, stdout="", stderr="")

    monkeypatch.setattr(_tmod.subprocess, "run", fake_run)
    assert ts.grep("nothing_here") == "没有匹配"


def test_real_grep_matches_python_format(tmp_path, monkeypatch):
    """本机装了 rg 时走真 rg：结果格式与 Python 兜底一致（文件:行号: 内容）。"""
    _repo(tmp_path)
    ts = _ts(tmp_path)
    if not ts._rg_exe():
        pytest.skip("本机无 ripgrep")
    monkeypatch.setattr(_tmod, "_confirm", lambda prompt: True)
    out = ts.grep("core.Engine")
    assert "app.py" in out and ":1: " in out or ":5: " in out or ":6: " in out
    assert ".env" not in out
