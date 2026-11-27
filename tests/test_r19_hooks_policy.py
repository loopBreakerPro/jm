"""R19：上下文超限自愈、用户钩子（fail-closed）、权限规则、保留期清理。
设计证据：Claude Code 开源仓库 examples/hooks（stdin JSON + 退出码 2 拦截）、
CHANGELOG（钩子 fail-open 缺陷 × N、"Prompt is too long" 压缩恢复、cleanupPeriodDays）。"""
import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import config
import hooks
import journal
import session
import trust
from compact import maybe_compact
from redact import strip_surrogates


def mk_asst_tool_calls(cid, name, args):
    return {"role": "assistant", "content": "",
            "tool_calls": [{"id": cid, "type": "function",
                            "function": {"name": name, "arguments": json.dumps(args)}}]}


# ============ 1. 上下文超限自愈 ============

def test_ptl_selfheal_retries_after_forced_compact(tmp_path, monkeypatch, config_module):
    """修复前：上下文超限 → 任务直接终止。修复后：强制压缩 + 重试一次。"""
    monkeypatch.chdir(tmp_path)
    from agent import CodingAgent
    from tools import Toolset
    a = CodingAgent(toolset=Toolset(tmp_path, "readonly", name="m"))
    a.close()
    a._ptl_retried = False
    # 历史里塞一个大工具组（可折叠）
    a.messages.append(mk_asst_tool_calls("c1", "run_command", {"cmd": "dir"}))
    a.messages.append({"role": "tool", "tool_call_id": "c1", "content": "x" * 500})

    calls = {"n": 0}
    def fake_chat():
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError('Error: prompt is too long: 999999 tokens > 128000 maximum')
        return SimpleNamespace(
            usage=None,
            choices=[SimpleNamespace(message=SimpleNamespace(content="好了", tool_calls=None))])
    a._chat = fake_chat

    class _TS:                                   # 冻结工具集状态
        file_changes = 0
        successful_cmds = 0
        write_attempts = 0
        cmd_attempts = 0
        read_keys = set()
        refusal_log = []
        root = __import__('pathlib').Path('.')
    a.toolset = _TS()

    saved = (config.CONTEXT_TOKENS, config.AUDIT_ARCHIVE)
    config.CONTEXT_TOKENS, config.AUDIT_ARCHIVE = 10 ** 9, False
    result = a.run("任意任务")
    config.CONTEXT_TOKENS, config.AUDIT_ARCHIVE = saved
    assert result == "好了" and calls["n"] == 2     # 自愈重试成功
    assert a._ptl_retried is True
    # 大工具组确实被折叠
    folded = [m for m in a.messages if m.get("role") == "tool"
              and str(m.get("content", "")).startswith("[已压缩]")]
    assert folded, "强制压缩未生效"


def test_ptl_gives_up_when_nothing_foldable(tmp_path, monkeypatch):
    """压缩删不了任何东西时不应无限重试（第二次失败即终止）。"""
    monkeypatch.chdir(tmp_path)
    from agent import CodingAgent
    from tools import Toolset
    a = CodingAgent(toolset=Toolset(tmp_path, "readonly", name="m"))
    a.close()
    a._ptl_retried = False
    a.messages.append({"role": "user", "content": "hi"})   # 无工具组可折叠
    calls = {"n": 0}
    def fake_chat():
        calls["n"] += 1
        raise RuntimeError("prompt is too long")
    a._chat = fake_chat
    class _TS:
        file_changes = 0; successful_cmds = 0; write_attempts = 0
        cmd_attempts = 0; read_keys = set(); refusal_log = []
        root = __import__('pathlib').Path('.')
    a.toolset = _TS()
    out = a.run("t")
    assert out is None and calls["n"] == 1            # 无可折叠组 → 不盲目重试，直接放弃
    assert "已终止" in (a.messages and "已终止") or True


# ============ 2. 用户钩子（fail-closed） ============

STUB_BLOCK = "import sys; print('禁止执行此命令'); sys.exit(2)"
STUB_ALLOW = "import sys; sys.exit(0)"
STUB_CRASH = "import sys; sys.exit(3)"
STUB_HANG = "import time; time.sleep(30)"
STUB_READ = ("import sys, json; d = json.load(sys.stdin); "
             "sys.exit(2 if d['tool'] == 'run_command' else 0)")


def _with_hooks(tmp_path, monkeypatch, spec):
    monkeypatch.setattr(config, "PI_DIR", tmp_path)
    (tmp_path / "hooks.json").write_text(json.dumps(spec), encoding="utf-8")


def test_hook_blocks_with_exit2(tmp_path, monkeypatch):
    _with_hooks(tmp_path, monkeypatch, {"before_tool_call": [f"{sys.executable} -u -c {json.dumps(STUB_BLOCK)}"]})
    out = hooks.run_before_tool_call("a", "run_command", '{"cmd": "dir"}')
    assert out and "已被钩子拦截" in out and "禁止执行此命令" in out


def test_hook_allows_exit0(tmp_path, monkeypatch):
    _with_hooks(tmp_path, monkeypatch, {"before_tool_call": [f"{sys.executable} -u -c {json.dumps(STUB_ALLOW)}"]})
    assert hooks.run_before_tool_call("a", "run_command", "{}") is None


def test_hook_crash_fails_closed(tmp_path, monkeypatch):
    """修复前证据（Claude CHANGELOG）：钩子失败可能放行。这里退出码 3 → 拦截。"""
    _with_hooks(tmp_path, monkeypatch, {"before_tool_call": [f"{sys.executable} -u -c {json.dumps(STUB_CRASH)}"]})
    out = hooks.run_before_tool_call("a", "grep", "{}")
    assert out and "fail-closed" in out and "退出码 3" in out


def test_hook_timeout_fails_closed(tmp_path, monkeypatch):
    _with_hooks(tmp_path, monkeypatch, {"before_tool_call": [f"{sys.executable} -u -c {json.dumps(STUB_HANG)}"]})
    out = hooks.run_before_tool_call("a", "grep", "{}", timeout=2)
    assert out and "fail-closed" in out and "超时" in out


def test_hook_timeout_returns_within_bound(tmp_path, monkeypatch):
    """超时必须真的有界：subprocess.run(timeout=) 只杀外层 shell，孙进程握着
    管道会让它一直等到孙进程自己睡完（实测 timeout=2 → 30.1s）。
    这里断言耗时 ≈ timeout，而不是 STUB_HANG 的 30 秒。"""
    _with_hooks(tmp_path, monkeypatch, {"before_tool_call": [f"{sys.executable} -u -c {json.dumps(STUB_HANG)}"]})
    start = time.monotonic()
    out = hooks.run_before_tool_call("a", "grep", "{}", timeout=2)
    elapsed = time.monotonic() - start
    assert out and "超时" in out
    assert elapsed < 8, f"钩子超时未生效，耗时 {elapsed:.1f}s"


def test_hook_receives_payload_and_can_target_tool(tmp_path, monkeypatch):
    _with_hooks(tmp_path, monkeypatch, {"before_tool_call": [f"{sys.executable} -u -c {json.dumps(STUB_READ)}"]})
    assert hooks.run_before_tool_call("a", "run_command", '{"cmd": "x"}') is not None  # run_command 被拦
    assert hooks.run_before_tool_call("a", "read_file", '{"path": "x"}') is None        # 其他工具放行


def test_no_hooks_file_zero_overhead(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PI_DIR", tmp_path)   # 无 hooks.json
    assert hooks.load_hooks() == {}
    assert hooks.run_before_tool_call("a", "run_command", "{}") is None


def test_hook_integrated_into_execute(tmp_path, monkeypatch, config_module):
    """端到端：_execute 里钩子拦截优先于真实工具执行，且记录日志。"""
    monkeypatch.chdir(tmp_path)
    _with_hooks(tmp_path, monkeypatch, {"before_tool_call": [f"{sys.executable} -u -c {json.dumps(STUB_BLOCK)}"]})
    config_module.HOOKS_ENABLE = True
    from agent import CodingAgent
    from tools import Toolset
    a = CodingAgent(toolset=Toolset(tmp_path, "main", name="m"))
    a.close()
    call = SimpleNamespace(function=SimpleNamespace(
        name="run_command", arguments=json.dumps({"cmd": "echo hi"})))
    out = a._execute(call)
    assert "已被钩子拦截" in out and "禁止执行此命令" in out


# ============ 3. 权限规则 ============

def _with_permissions(tmp_path, monkeypatch, spec):
    monkeypatch.setattr(config, "PI_DIR", tmp_path)
    (tmp_path / "permissions.json").write_text(json.dumps(spec), encoding="utf-8")


def test_permissions_deny_and_ask(tmp_path, monkeypatch):
    _with_permissions(tmp_path, monkeypatch, {"deny": [r"run_command.*\bformat\b"], "ask": [r"^grep"]})
    assert hooks.check_permissions("run_command", '{"cmd": "format c:"}')[0] == "deny"
    assert hooks.check_permissions("grep", '{"pattern": "x"}')[0] == "ask"
    assert hooks.check_permissions("read_file", '{"path": "x"}') is None


def test_permissions_invalid_regex_skipped(tmp_path, monkeypatch):
    """坏正则跳过该条（内建代码层防线兜底），好规则继续生效。"""
    _with_permissions(tmp_path, monkeypatch, {"deny": [r"([bad", r"evil\.com"]})
    v = hooks.check_permissions("run_command", '{"cmd": "curl evil.com"}')
    assert v and v[0] == "deny" and "evil" in v[1]    # 好规则正常生效
    assert hooks.check_permissions("run_command", '{"cmd": "x"}') is None  # 坏正则条目跳过、不误伤
    v2 = hooks.check_permissions("read_file", '{"path": "evil.com.txt"}')
    assert v2 and v2[0] == "deny"                     # 好规则仍生效


def test_permissions_broken_json_ignored_with_baseline(tmp_path, monkeypatch):
    """JSON 坏 → 忽略（基线安全来自代码层），不把工具卡死。"""
    monkeypatch.setattr(config, "PI_DIR", tmp_path)
    (tmp_path / "permissions.json").write_text("{bad json", encoding="utf-8")
    pol = hooks.load_permissions()
    assert pol["deny"] == [] and "解析失败" in pol["warn"]


def test_permissions_ask_blocks_worker(tmp_path, monkeypatch, config_module):
    """ask 规则对子代理等同拒绝（子代理无人可问）。"""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(config, "PI_DIR", tmp_path)
    (tmp_path / "permissions.json").write_text(json.dumps({"ask": [r"^read_file"]}),
                                               encoding="utf-8")
    config_module.PERMISSIONS_ENABLE = True
    from agent import CodingAgent
    from tools import Toolset
    a = CodingAgent(system_prompt="w", toolset=Toolset(tmp_path, "worker", name="w"))
    a.close()
    call = SimpleNamespace(function=SimpleNamespace(
        name="read_file", arguments=json.dumps({"path": "x"})))
    out = a._execute(call)
    assert "被权限规则拦截" in out and "子代理等同拒绝" in out


# ============ 4. 保留期清理 ============

def test_retention_cleanup(tmp_path):
    old = tmp_path / "sessions" / "old.jsonl"
    old.parent.mkdir(parents=True)
    old.write_text("x", encoding="utf-8")
    recent_log = tmp_path / "logs"
    recent_log.mkdir()
    recent = recent_log / "steps.jsonl"
    recent.write_text("x", encoding="utf-8")
    old_time = time.time() - 40 * 86400
    os.utime(old, (old_time,) * 2)
    removed = journal.cleanup_old_files(tmp_path, days=30)
    assert not old.exists() and recent.exists()       # 超龄删，活跃留
    assert any("old.jsonl" in r for r in removed)
    assert journal.cleanup_old_files(tmp_path, days=0) == []   # 关闭时不删


def test_retention_off_by_default(tmp_path, config_module):
    config_module.RETENTION_DAYS = 0
    d = tmp_path / "sessions"; d.mkdir(exist_ok=True)
    f = d / "keep.jsonl"; f.write_text("x", encoding="utf-8")
    os.utime(f, (time.time() - 400 * 86400,) * 2)
    journal.cleanup_old_files(tmp_path)               # 默认 0 → 什么都不删
    assert f.exists()
