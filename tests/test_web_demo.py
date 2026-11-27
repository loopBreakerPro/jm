"""Web 演示回归：独立目录、离线引擎，不调用真实模型。"""
import json
import os
import sys
import time
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")
from fastapi.testclient import TestClient
from web_app import create_app
from web_config import WebSettings
from app import AgentProcess


@pytest.fixture
def site(tmp_path):
    settings = WebSettings("teacher", "offline-test-password-123", data_dir=tmp_path)
    app = create_app(settings)
    with TestClient(app, base_url=settings.origin) as client:
        yield client, settings, app


def login(client, settings):
    h = {"Origin": settings.origin}
    response = client.post("/auth/login", headers=h, json={
        "username": settings.username, "password": settings.password})
    assert response.status_code == 200
    h["X-CSRF-Token"] = client.get("/auth/me").json()["csrf"]
    return h


def call(client, headers, method, args=None):
    return client.post("/api/" + method, headers=headers, json={"args": args or []})


def test_secret_file_indirection(tmp_path, monkeypatch):
    """密钥经 *_FILE 间接读取（compose secrets 挂载）：密码与 API_KEY 均生效；
    空文件回退环境变量；文件缺失明确报错而非静默回退。"""
    from web_config import WebSettings
    pw = tmp_path / "jm_web_password"
    pw.write_text("from-file-password-123\n", encoding="utf-8")   # 尾部换行应被 strip
    key = tmp_path / "jm_api_key"
    key.write_text("sk-from-file", encoding="utf-8")
    for var in ("JM_WEB_PASSWORD", "API_KEY", "JM_WEB_PASSWORD_FILE",
                "API_KEY_FILE", "JM_WEB_USER", "JM_WEB_ORIGIN", "JM_WEB_DATA"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("JM_WEB_USER", "teacher")
    monkeypatch.setenv("JM_WEB_PASSWORD_FILE", str(pw))
    monkeypatch.setenv("API_KEY_FILE", str(key))
    s = WebSettings.from_env()
    assert s.password == "from-file-password-123"
    assert s.engine_env["API_KEY"] == "sk-from-file"
    key.write_text("", encoding="utf-8")
    s2 = WebSettings.from_env()
    assert "API_KEY" not in s2.engine_env          # 空文件回退 env（无 → 不注入）
    monkeypatch.setenv("JM_WEB_PASSWORD_FILE", str(tmp_path / "missing"))
    with pytest.raises(ValueError):
        WebSettings.from_env()


def test_login_required(site):
    c, s, _ = site
    assert c.get("/", follow_redirects=False).status_code == 303
    assert call(c, {"Origin": s.origin}, "poll").status_code == 401


def test_security_headers_on_early_exits(site):
    """早退分支（401/403/415/413）也必须带全套安全头；登录页零内联脚本，
    上严格 CSP（无 unsafe-inline）。"""
    c, s, _ = site
    cross = call(c, {"Origin": "https://evil.example"}, "poll")
    for h in ("x-frame-options", "x-content-type-options", "referrer-policy",
              "content-security-policy", "cache-control"):
        assert h in cross.headers
    assert cross.headers["x-frame-options"] == "DENY"
    csp = c.get("/login").headers["content-security-policy"]
    assert "script-src 'self';" in csp and "unsafe-inline" not in csp


def test_concurrent_ensure_creates_one_engine(site):
    """惰性创建持会话锁：两个线程并发 ensure 只能建一个引擎进程——
    修复前都看到 None、各建一个，后者覆盖前者（孤儿引擎 + 名额浪费）。"""
    import threading
    c, s, app = site
    h = login(c, s)
    assert call(c, h, "create_session", ["agent"]).status_code == 200
    session = next(iter(app.state.auth.logins.values()))
    api = session.api
    s.engine_env = {"API_KEY": "offline-key"}    # site fixture 默认无密钥：ensure 会拒
    created = []
    import app as _appmod

    def factory(*args, **kwargs):
        created.append(1)
        ap = AgentProcess(*args, **kwargs)
        ap._argv = lambda: [__import__("sys").executable, "-c", "print('x')"]
        return ap
    api.factory = factory
    threads = [threading.Thread(target=lambda: call(c, h, "ensure")) for _ in range(4)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(timeout=20)
    assert len(created) == 1, f"factory 被调 {len(created)} 次（并发竞态）"
    assert sum(1 for v in api.sessions.values() if v is not None) == 1


def test_main_page_script_nonce(site):
    """主页面 CSP 硬化：script-src 无 unsafe-inline，两个内联脚本块经每请求
    nonce 放行（script 标签与 CSP 头中的 nonce 一致且每次请求轮换）。"""
    c, s, _ = site
    h = login(c, s)
    r1 = c.get("/")
    script_directive = next(d for d in r1.headers["content-security-policy"].split(";")
                            if d.strip().startswith("script-src"))
    assert "unsafe-inline" not in script_directive          # 脚本无内联放行
    m = __import__("re").search(r"nonce-([A-Za-z0-9_-]+)",
                                r1.headers["content-security-policy"])
    assert m, "主页面 CSP 缺 nonce 指令"
    nonce = m.group(1)
    assert f'<script nonce="{nonce}">' in r1.text            # 两个内联块都带本请求 nonce
    assert r1.text.count(f'nonce="{nonce}"') == 3            # 2 内联块 + bridge.js
    r2 = c.get("/")
    m2 = __import__("re").search(r"nonce-([A-Za-z0-9_-]+)",
                                 r2.headers["content-security-policy"])
    assert m2.group(1) != nonce                              # nonce 每请求轮换



def test_bad_password(site):
    c, s, _ = site
    assert c.post("/auth/login", headers={"Origin": s.origin}, json={
        "username": s.username, "password": "incorrect"}).status_code == 401


def test_login_rate_limit_counts_only_failures(site):
    """失败窗口只记失败：成功登录不占惩罚窗口（修复前成功也 append，
    公网背景噪声每分钟 10 个请求即可无限期锁死账号）。"""
    c, s, _ = site
    h = {"Origin": s.origin}
    for _ in range(9):
        assert c.post("/auth/login", headers=h, json={
            "username": s.username, "password": "incorrect"}).status_code == 401
    # 第 10 次：成功——修复前这里 append 后窗口满，紧接着就被 429
    assert c.post("/auth/login", headers=h, json={
        "username": s.username, "password": s.password}).status_code == 200
    # 失败窗口仍剩 1 个名额：这次失败入窗
    assert c.post("/auth/login", headers=h, json={
        "username": s.username, "password": "incorrect"}).status_code == 401
    # 窗口满：正确密码也被 429（防爆破语义保留）
    assert c.post("/auth/login", headers=h, json={
        "username": s.username, "password": s.password}).status_code == 429


def test_login_cookie_logout(site):
    c, s, _ = site
    h = login(c, s)
    assert call(c, h, "poll").status_code == 200
    assert c.post("/auth/logout", headers=h, json={}).status_code == 200
    assert call(c, h, "poll").status_code == 401


def test_csrf_and_origin(site):
    c, s, _ = site
    h = login(c, s)
    assert call(c, {"Origin": s.origin}, "poll").status_code == 403
    h["Origin"] = "https://wrong.example"
    assert call(c, h, "poll").status_code == 403


def _proc_alive(pid):
    if os.name != "posix":
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x00100000, False, pid)
        if not h:
            return False
        try:
            return k32.WaitForSingleObject(h, 0) != 0
        finally:
            k32.CloseHandle(h)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except OSError:
        return True                     # 权限等噪声按存活处理（不误判）


def test_engine_exits_when_parent_dies(tmp_path):
    """孤儿防护端到端：web_engine._watch_parent——中间父进程被杀后，
    引擎子进程在数秒内自行退出，不以孤儿身份滞留宿主机。"""
    import subprocess
    repo = Path(__file__).resolve().parents[1]
    child_stub = tmp_path / "child_stub.py"
    parent_stub = tmp_path / "parent_stub.py"
    pid_file = tmp_path / "child.pid"
    child_stub.write_text(
        "import os, sys, time\n"
        "from pathlib import Path\n"
        "sys.path.insert(0, sys.argv[2])\n"        # 子进程 argv: [child, pid_file, repo]
        "import web_engine\n"
        "web_engine._watch_parent(0.2)\n"          # 测试用 0.2s 轮询间隔
        "Path(sys.argv[1]).write_text(str(os.getpid()), encoding='utf-8')\n"
        "time.sleep(60)\n", encoding="utf-8")
    parent_stub.write_text(
        "import subprocess, sys, time\n"
        "subprocess.Popen([sys.executable, sys.argv[1],"
        " sys.argv[2], sys.argv[3]])\n"
        "time.sleep(60)\n", encoding="utf-8")
    m = subprocess.Popen([sys.executable, str(parent_stub), str(child_stub),
                          str(pid_file), str(repo)])
    try:
        deadline = time.time() + 10
        while time.time() < deadline and not pid_file.exists():
            assert m.poll() is None, "父桩提前退出"
            time.sleep(0.05)
        assert pid_file.exists(), "子引擎未启动（监视线程未就绪）"
        child_pid = int(pid_file.read_text(encoding="utf-8"))
        m.kill()                                # 父死：引擎应在几秒内自动退出
        m.wait(timeout=5)
        deadline = time.time() + 15
        while time.time() < deadline and _proc_alive(child_pid):
            time.sleep(0.2)
        assert not _proc_alive(child_pid), "父死后引擎未退出（孤儿滞留）"
    finally:
        if m.poll() is None:
            m.kill()


def test_two_tabs_independent_poll_cursors(site, tmp_path):
    """两个标签页各持游标非消费 poll：都能看到全部输出。修复前全局 drain
    游标先到先得，两个标签页各自只见一半聊天流。"""
    from app import AgentProcess
    c, s, app = site
    h = login(c, s)
    assert call(c, h, "create_session", ["agent"]).status_code == 200
    session = next(iter(app.state.auth.logins.values()))
    api = session.api
    ap = AgentProcess("agent", tmp_path)          # 离线桩：不启动真实引擎
    api.sessions[api.active] = ap
    for i in range(4):
        with ap.lock:
            ap.lines.append(f"out-{i}")
            ap.total += 1
    # 标签页 A 首帧：消费式标定（无游标 → drain），拿到全部 4 行
    ra = call(c, h, "poll").json()
    assert ra["lines"] == [f"out-{i}" for i in range(4)]
    assert ra["total"] == 4
    with ap.lock:
        ap.lines.append("out-4")
        ap.total += 1
    # 标签页 B 游标 0：仍读到全部 5 行——修复前被 A 的 drain 抢走只剩 out-4
    rb = call(c, h, "poll", [0]).json()
    assert rb["lines"] == [f"out-{i}" for i in range(5)]
    assert rb["total"] == 5
    # A 用自己的游标 4 续读增量；B 再读 0 不变（非消费）
    ra2 = call(c, h, "poll", [4]).json()
    assert ra2["lines"] == ["out-4"] and ra2["total"] == 5
    assert call(c, h, "poll", [0]).json()["lines"] == rb["lines"]
    # 环形覆盖：游标落后缓冲太多 → 返回缓冲整体 + 真实总数（客户端据缺口重建）
    ap.lines.clear()
    with ap.lock:
        ap.lines.append("late-0")
        ap.total += 1
    rg = call(c, h, "poll", [0]).json()
    assert rg["lines"] == ["late-0"] and rg["total"] == 6


def test_host_and_body_limits(site):
    c, s, _ = site
    assert c.get("/healthz", headers={"Host": "other.example"}).status_code == 400
    assert c.post("/auth/login", headers={"Origin": s.origin,
        "Content-Type": "application/json"}, content=b"x" * 131073).status_code == 413


def test_demos_and_assets(site):
    c, s, _ = site
    h = login(c, s)
    projects = call(c, h, "list_projects").json()
    assert {p["name"] for p in projects} == {"bugfix", "tdd-fib", "refactor-dedup"}
    assert c.get("/static/bridge.js").status_code == 200
    assert "/static/bridge.js" in c.get("/").text


@pytest.mark.parametrize("method,args", [
    ("get_provider_key", [0]), ("save_provider", [0, {}]),
    ("fetch_models", ["http://127.0.0.1", "key"]),
    ("select_project", ["../../etc"]),
    ("load_session", ["../../secret.jsonl"]),
    ("create_session", ["agent", "yolo"]),
])
def test_restricted_calls(site, method, args):
    c, s, _ = site
    assert call(c, login(c, s), method, args).status_code == 400


def test_workspace_create_reset(site):
    c, s, _ = site
    h = login(c, s)
    assert call(c, h, "create_project", ["student-demo"]).status_code == 200
    assert call(c, h, "reset_project", ["student-demo", "student-demo"]).status_code == 400
    assert call(c, h, "select_project", ["bugfix"]).status_code == 200
    assert call(c, h, "reset_project", ["bugfix", "wrong"]).status_code == 400
    assert call(c, h, "reset_project", ["bugfix", "bugfix"]).status_code == 200


def test_login_expiry(site):
    c, s, app = site
    h = login(c, s)
    session = next(iter(app.state.auth.logins.values()))
    session.expires = time.monotonic() - 1
    assert call(c, h, "poll").status_code == 401
    app.state.auth.sweep()
    assert not app.state.auth.logins


def test_symlink_rejected(site, tmp_path):
    _, _, app = site
    link = app.state.workspaces.root / "escape"
    try:
        link.symlink_to(tmp_path, target_is_directory=True)
    except OSError:
        pytest.skip("当前账户无符号链接创建权限")
    with pytest.raises(ValueError):
        app.state.workspaces.project("escape")


def test_dotenv_disabled_for_web_engine(tmp_path, monkeypatch):
    import config
    f = tmp_path / ".env"
    f.write_text("JM_TEST_INJECT=unsafe\n", encoding="utf-8")
    monkeypatch.setenv("JM_WEB_ENGINE", "1")
    monkeypatch.delenv("JM_TEST_INJECT", raising=False)
    config._load_dotenv(f)
    assert "JM_TEST_INJECT" not in os.environ


def test_task_approval_stop_offline(tmp_path):
    stub = tmp_path / "engine_stub.py"
    stub.write_text(
        "import sys,json\n"
        "print('READY',flush=True)\n"
        "for line in sys.stdin:\n"
        " if line.startswith('@@PI-TASK@@'):\n"
        "  print('确认执行？[y/N]',flush=True)\n"
        " else:\n"
        "  print('RESULT:'+line.strip(),flush=True)\n", encoding="utf-8")
    def factory(*args, **kwargs):
        ap = AgentProcess(*args, **kwargs)
        ap._argv = lambda: [sys.executable, "-u", str(stub)]
        return ap
    s = WebSettings("teacher", "offline-test-password-123", data_dir=tmp_path / "data",
                    engine_env={"API_KEY": "offline-fake-key"})
    with TestClient(create_app(s, factory), base_url=s.origin) as c:
        h = login(c, s)
        assert call(c, h, "ensure").json() is True
        assert call(c, h, "send", ["离线任务"]).json()["ok"]
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            data = call(c, h, "poll").json()
            if data["awaiting"]:
                break
            time.sleep(.05)
        assert data["awaiting"]
        assert call(c, h, "answer", ["n"]).json()["ok"]
        deadline = time.monotonic() + 10
        lines = []
        while time.monotonic() < deadline:
            lines += call(c, h, "poll").json()["lines"]
            if "RESULT:n" in lines:
                break
            time.sleep(.05)
        assert "RESULT:n" in lines
        api = next(iter(c.app.state.auth.logins.values())).api
        engine = api.sessions[api.active]
        engine._push('STATE_CURSOR_MARKER')
        before = engine.cursor
        assert call(c, h, "state").status_code == 200
        assert engine.cursor == before
        assert 'STATE_CURSOR_MARKER' in call(c, h, "poll").json()['lines']
        assert call(c, h, "stop").json() is True
        assert not call(c, h, "poll").json()["running"]
        assert c.get("/healthz").status_code == 200


@pytest.mark.skipif(os.name == "nt", reason="需真实 POSIX 进程组环境")
def test_linux_engine_has_private_process_group(tmp_path):
    ap = AgentProcess("agent", tmp_path)
    ap._argv = lambda: [sys.executable, "-u", "-c", "import sys;sys.stdin.read()"]
    try:
        ap.start()
        assert os.getpgid(ap.proc.pid) == ap.proc.pid
        assert os.getpgid(ap.proc.pid) != os.getpgrp()
    finally:
        ap.stop()
