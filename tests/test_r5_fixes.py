"""R5 修复的回归用例：重定向沙箱逃逸/快照绕过、AGENTS.md 热加载（均有修复前证据）。"""
import snapshot
from tools import Toolset


def test_redirect_escape_blocked(tmp_path):
    """修复前：echo x> ..\\escape.txt 在根目录外创建文件成功。"""
    ws = Toolset(tmp_path, "worker", name="w")
    out = ws.run_command("echo leaked> ..\\outside_escape.txt")
    assert "重定向目标越界" in out
    assert not (tmp_path.parent / "outside_escape.txt").exists()
    # 越界记录受压缩保护
    from tools import REFUSAL_MARKERS
    assert "重定向目标越界" in REFUSAL_MARKERS


def test_redirect_snapshotted_and_undoable(tmp_path):
    """修复前：重定向覆盖文件不留快照（快照数 0，不可回滚）。"""
    ws = Toolset(tmp_path, "worker", name="w")
    (tmp_path / "victim.txt").write_text("ORIGINAL 不可丢失", encoding="utf-8")
    assert "exit_code=0" in ws.run_command("echo replaced> victim.txt")
    assert (tmp_path / "victim.txt").read_text(encoding="utf-8").startswith("replaced")
    snapshot.restore(tmp_path, 1)                       # shell 写入也能撤销
    assert (tmp_path / "victim.txt").read_text(encoding="utf-8") == "ORIGINAL 不可丢失"
    # 新建文件的重定向：撤销即删除
    assert "exit_code=0" in ws.run_command("echo brand> brand_new.txt")
    assert (tmp_path / "brand_new.txt").exists()
    snapshot.restore(tmp_path, 1)
    assert not (tmp_path / "brand_new.txt").exists()


def test_redirect_nul_not_snapshotted(tmp_path):
    ws = Toolset(tmp_path, "worker", name="w")
    out = ws.run_command("echo x> NUL")
    assert "重定向目标越界" not in out and "exit_code=0" in out
    assert not list((tmp_path / "NUL").glob("*")) if (tmp_path / "NUL").exists() else True


def test_agents_md_hot_reload(tmp_path, config_module):
    """修复前：AGENTS.md 会话中途修改永不进入系统提示。"""
    import trust
    trust.set_trust(tmp_path, True)                # 只读实例走注入路径需先信任
    from agent import CodingAgent
    a = CodingAgent(system_prompt="base", toolset=Toolset(tmp_path, "readonly", name="m"))
    try:
        a.messages[0]["content"] = a._system_base      # 模拟未注入状态
        (tmp_path / "AGENTS.md").write_text("新规则：禁止使用全局变量。", encoding="utf-8")
        a._refresh_system_prompt()                      # 每次 run() 开头都会调用
        assert "新规则" in a.messages[0]["content"]
        assert a.messages[0]["content"].startswith(a._system_base)  # 基础提示不被覆盖
    finally:
        a.close()
