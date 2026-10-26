"""R55：检索与记忆质量。

  ① search_history：同一内容在 user/assistant/tool 三条记录里只留一条；
     用户原话优先；单会话限额（会话足够多时不被一个会话刷屏）。
  ② handoff 自动摘要：任务正常结束时把最终回答前 300 字写进标记块，
     幂等替换，绝不覆盖手写内容（纯规则、零额外模型调用）。
"""
import handoff
import session as S
from tools import Toolset


def _write_session(root, name, events, mtime=None):
    f = root / "sessions" / f"session-{name}.jsonl"
    f.parent.mkdir(parents=True, exist_ok=True)
    S.append_event(f, {"v": 1, "type": "meta", "name": name, "model": "m"})
    for ev in events:
        S.append_event(f, ev)
    if mtime is not None:
        import os
        os.utime(f, (mtime, mtime))
    return f


def _msg(role, content, **extra):
    m = {"role": role, "content": content}
    m.update(extra)
    return {"type": "msg", "msg": m}


def _hit_lines(out):
    return [l for l in out.splitlines() if l.startswith("[session-")]


def test_search_history_dedups_repeated_content(tmp_path):
    dup = "方案B 被否决：因为需要新增服务端依赖，与零部署的目标冲突"
    events = [_msg("user", "讨论方案B")]
    for i in range(6):                       # 同一个错误/结论在多轮里重复出现
        events.append(_msg("tool", dup))
    events.append(_msg("assistant", "结论：改用方案A，方案B 被否决，理由见上"))
    _write_session(tmp_path, "a", events)

    ws = Toolset(tmp_path, "main", name="m")
    out = ws.search_history("方案B")
    hits = _hit_lines(out)
    assert len(hits) <= 8
    assert "[user]" in hits[0]                       # 用户原话排在最前
    texts = [h.split("] ", 2)[-1] for h in hits]
    assert len(texts) == len(set(texts))             # 没有重复片段
    assert "去重" in out


def test_search_history_per_session_cap(tmp_path):
    import os
    for s in range(5):                       # 5 个会话各 4 条唯一命中
        _write_session(tmp_path, f"s{s}", [
            _msg("user", f"会话{s} 的配置错误 {i}") for i in range(4)
        ], mtime=1000 + s)
    ws = Toolset(tmp_path, "main", name="m")
    out = ws.search_history("配置错误", limit=8)
    hits = _hit_lines(out)
    assert len(hits) == 8
    counts = {}
    for h in hits:
        name = h.split(" 第", 1)[0].strip("[")
        counts[name] = counts.get(name, 0) + 1
    assert max(counts.values()) <= 2                 # 第一轮限流：单会话最多 2 条


def test_auto_summary_is_idempotent_and_preserves_manual(tmp_path):
    import re
    notes = tmp_path / ".jm" / "handoff-notes.md"
    notes.parent.mkdir(parents=True)
    notes.write_text("## 我的手写结论\n不要覆盖这段\n", encoding="utf-8")

    body1 = "第一版结论：" + "缓存必须按模型前缀复用，否则切换模型会让前缀缓存全部失效。" * 12
    handoff.append_auto_summary(tmp_path, body1)
    text = notes.read_text(encoding="utf-8")
    assert "不要覆盖这段" in text
    assert text.count(handoff.AUTO_BEGIN) == 1
    m = re.search(re.escape(handoff.AUTO_BEGIN) + r"\n## [^\n]*\n(.*?)\n"
                  + re.escape(handoff.AUTO_END), text, re.S)
    assert m and len(m.group(1)) <= 300               # 只截 300 字

    body2 = "第二版结论：改用任务级路由，同一任务内模型不变。"
    handoff.append_auto_summary(tmp_path, body2)
    text2 = notes.read_text(encoding="utf-8")
    assert text2.count(handoff.AUTO_BEGIN) == 1       # 替换而不是追加
    assert "第一版结论" not in text2 and "第二版结论" in text2
    assert "不要覆盖这段" in text2


def test_auto_summary_skips_empty_and_surrogates(tmp_path):
    assert handoff.append_auto_summary(tmp_path, "") is None
    assert not (tmp_path / ".jm" / "handoff-notes.md").exists()
    handoff.append_auto_summary(tmp_path, "修复登录" + chr(0xD800) + "完成")
    text = (tmp_path / ".jm" / "handoff-notes.md").read_text(encoding="utf-8")
    assert "修复登录" in text and "完成" in text


def test_engine_writes_auto_summary_on_completion(tmp_path, monkeypatch, config_module):
    from types import SimpleNamespace
    import trust
    from agent import CodingAgent

    monkeypatch.chdir(tmp_path)
    config_module.SESSION_AUTOSAVE = False
    trust.set_trust(tmp_path, True)
    a = CodingAgent(toolset=Toolset(tmp_path, "main", name="m"))
    a.close()
    final = "完成：修好了登录页。关键决策：复用现有会话机制而不是新增表；" \
            "未完成：没有补充 E2E 测试。"
    a._chat = lambda: SimpleNamespace(
        pi_streamed=True,
        choices=[SimpleNamespace(message=SimpleNamespace(content=final, tool_calls=None))])
    a.run("修复登录")
    notes = (tmp_path / ".jm" / "handoff-notes.md").read_text(encoding="utf-8")
    assert "复用现有会话机制" in notes and handoff.AUTO_BEGIN in notes
