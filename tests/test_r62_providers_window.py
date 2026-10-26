"""R62：提供商不应被误覆盖 + 引擎子进程不弹终端。

事故①：「＋ 添加」用索引 -1，而 Python 的 list[-1] 是最后一个元素，
导致新增覆盖已有提供商；showForm 也用了 -1 作"新建"标记。
事故②：引擎子进程继承 GUI 的控制台标志，Windows 创建子进程时弹出黑窗。
"""
import sys

import app as A
import pytest


class FakeApi(A.Api):
    def __init__(self, data=None):
        super().__init__()
        self._mem = data or {"providers": [], "active": -1}

    def _load_settings(self):
        return self._mem

    def _save_settings(self, data):
        self._mem = data


def test_save_minus_one_appends_not_overwrites(tmp_path):
    api = FakeApi({"providers": [{"name": "DeepSeek", "base_url": "https://api.deepseek.com",
                                  "api_key": "sk-old", "model": "deepseek-chat"}], "active": 0})
    api.save_provider(-1, {"name": "ai", "base_url": "https://input.codes",
                           "api_key": "sk-new", "model": "gpt-6"})
    assert len(api._mem["providers"]) == 2
    assert api._mem["providers"][0]["name"] == "DeepSeek"


@pytest.mark.parametrize("bad", [None, "", -1, True, 99])
def test_save_bad_index_appends(bad):
    api = FakeApi({"providers": [], "active": -1})
    api.save_provider(bad, {"name": "x", "base_url": "u", "api_key": "k", "model": "m"})
    assert len(api._mem["providers"]) == 1


def test_save_valid_index_replaces():
    api = FakeApi({"providers": [{"name": "a", "base_url": "u", "api_key": "k", "model": "m"}], "active": 0})
    api.save_provider(0, {"name": "b", "base_url": "u2", "api_key": "k2", "model": "m2"})
    assert api._mem["providers"][0]["name"] == "b"
    assert len(api._mem["providers"]) == 1


def test_no_console_window_in_popen():
    src = open(A.__file__, encoding="utf-8").read()
    assert "CREATE_NO_WINDOW" in src
    assert "STARTF_USESHOWWINDOW" in src
    assert "DETACHED_PROCESS" in src or "0x00000008" in src


def test_showform_new_uses_empty_string():
    html = A.HTML
    assert "(p ? index : '')" in html


def test_js_blocks_parse():
    blocks = [b.split("</script>")[0] for b in A.HTML.split("<script>")[1:]]
    for i, block in enumerate(blocks):
        state = None
        escape = False
        for ch in block:
            if state:
                if escape: escape = False
                elif ch == "\\": escape = True
                elif ch == state: state = None
            elif ch in ("'", '"', "`"): state = ch
        assert state is None, f"脚本块 {i} 字符串未闭合"