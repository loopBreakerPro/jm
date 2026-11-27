"""受登录保护的单账号 Web 演示入口。

启动：请走 compose（Dockerfile.web + compose.web.yaml）——配置由 configure_web.py
生成到 .env.web，经 compose 的 env_file 注入容器（直接 python -m uvicorn 启动时
WebSettings.from_env 只读进程环境，没有 .env.web 加载机制，会因缺 JM_WEB_PASSWORD
而启动失败）。部署步骤见 docs/deploy-linux.md；必须使用一个 worker。
"""
import asyncio
import hmac
import json
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from web_auth import AuthStore
from web_config import WebSettings
from web_workspaces import Workspaces

STATIC = Path(__file__).with_name("web")
COOKIE = "jm_web_session"

# 主页面（复用桌面 HTML）含 31 个内联事件处理器与 JS 模板字符串动态生成的
# 处理器（onclick="editProv(' + p.index + ')" 运行时才确定值）——nonce/哈希
# 化必须把整个 75KB GUI 的内联处理器重构为事件委托，另行处理；当前所有动
# 态渲染走 textContent，无现实注入链，'unsafe-inline' 是已记录的已知妥协。
CSP_MAIN = (
    "default-src 'self'; script-src 'self' 'unsafe-inline'; "
    "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
    "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)
# 登录页零内联脚本/处理器（外链 login.js）：未认证状态下最暴露的页面，可上严格 CSP。
CSP_LOGIN = (
    "default-src 'self'; script-src 'self'; style-src 'self'; "
    "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; "
    "base-uri 'none'; form-action 'self'"
)


def create_app(settings=None, process_factory=None):
    settings = settings or WebSettings.from_env()
    # 先确认 Web 配置，再加载可复用的桌面代码。
    from app import HTML
    from web_api import WebApi, WebProcess

    settings.data_dir.mkdir(parents=True, exist_ok=True)
    workspaces = Workspaces(settings.data_dir)
    auth = AuthStore(settings)
    factory = process_factory or WebProcess

    async def reap():
        while True:
            await asyncio.sleep(30)
            await run_in_threadpool(auth.sweep)

    @asynccontextmanager
    async def lifespan(_app):
        task = asyncio.create_task(reap())
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            await run_in_threadpool(auth.close)

    server = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    server.state.auth = auth
    server.state.workspaces = workspaces
    server.state.settings = settings

    @server.middleware("http")
    async def boundary(request, call_next):
        def finish(response, csp=CSP_MAIN):
            response.headers["Cache-Control"] = "no-store"
            response.headers["X-Content-Type-Options"] = "nosniff"
            response.headers["X-Frame-Options"] = "DENY"
            response.headers["Referrer-Policy"] = "no-referrer"
            response.headers["Content-Security-Policy"] = csp
            return response

        expected_host = urlsplit(settings.origin).netloc.lower()
        if request.headers.get("host", "").lower() != expected_host:
            return finish(JSONResponse({"detail": "网站地址不匹配"}, status_code=400))
        if request.method not in ("GET", "HEAD"):
            if request.headers.get("origin") != settings.origin:
                return finish(JSONResponse({"detail": "拒绝跨站请求"}, status_code=403))
            if request.headers.get("content-type", "").split(";", 1)[0] != "application/json":
                return finish(JSONResponse({"detail": "只接受 JSON 请求"}, status_code=415))
            # 首版只发送文本，不接受图片/上传；限制实际接收大小，而非信任 Content-Length。
            limit = min(settings.max_body, 128 * 1024)
            body = bytearray()
            async for chunk in request.stream():
                body.extend(chunk)
                if len(body) > limit:
                    return finish(JSONResponse({"detail": "请求过大"}, status_code=413))
            request._body = bytes(body)
        response = await call_next(request)
        return finish(response, CSP_LOGIN if request.url.path == "/login" else CSP_MAIN)

    def current(request, csrf=False):
        login = auth.get(request.cookies.get(COOKIE))
        if login is None:
            raise HTTPException(401, "登录已失效，请重新登录")
        if csrf and not hmac.compare_digest(
                request.headers.get("x-csrf-token", "").encode("utf-8", "replace"),
                login.csrf.encode("utf-8")):
            # 先编码成 bytes：obs-text 头值经 latin-1 解出非 ASCII str 时，
            # compare_digest(str) 会抛 TypeError → 未认证请求即可打 500
            raise HTTPException(403, "请求校验失败")
        return login

    async def payload(request):
        try:
            value = await request.json()
        except (ValueError, UnicodeError):
            raise HTTPException(400, "JSON 格式无效")
        if not isinstance(value, dict):
            raise HTTPException(400, "请求参数必须是对象")
        return value

    @server.get("/healthz")
    def health():
        return {"ok": True}

    @server.get("/login")
    def login_page():
        return HTMLResponse((STATIC / "login.html").read_text(encoding="utf-8"))

    @server.get("/static/{name}")
    def asset(name: str):
        if name not in ("login.js", "bridge.js") or not (STATIC / name).is_file():
            raise HTTPException(404)
        return Response((STATIC / name).read_text(encoding="utf-8"),
                        media_type="application/javascript")

    @server.post("/auth/login")
    async def login(request: Request):
        data = await payload(request)
        username, password = data.get("username"), data.get("password")
        if (not isinstance(username, str) or not isinstance(password, str)
                or len(username) > 128 or len(password) > 256):
            raise HTTPException(400, "用户名或密码格式无效")
        try:
            session = await run_in_threadpool(auth.authenticate, username, password)
        except ValueError:
            raise HTTPException(429, "登录尝试过多或会话已达上限，请稍后再试")
        if session is None:
            raise HTTPException(401, "用户名或密码错误")
        # 登录成功后替换旧会话，避免同浏览器重复登录遗留引擎。
        await run_in_threadpool(auth.logout, request.cookies.get(COOKIE))
        response = JSONResponse({"ok": True})
        response.set_cookie(COOKIE, session.token, max_age=settings.ttl,
                            httponly=True, secure=settings.secure_cookie,
                            samesite="strict", path="/")
        return response

    @server.get("/auth/me")
    def me(request: Request):
        session = current(request)
        return {"username": settings.username, "csrf": session.csrf}

    @server.post("/auth/logout")
    async def logout(request: Request):
        current(request, csrf=True)
        await run_in_threadpool(auth.logout, request.cookies.get(COOKIE))
        response = JSONResponse({"ok": True})
        response.delete_cookie(COOKIE, path="/")
        return response

    @server.get("/")
    def index(request: Request):
        if auth.get(request.cookies.get(COOKIE)) is None:
            return RedirectResponse("/login", status_code=303)
        # 桌面脚本保留；桥接脚本加载后才触发原来的 ready 事件。
        html = HTML.replace(
            "[首次使用] 请添加模型提供商（API Key + BASE_URL）",
            "[服务器配置缺失] 请管理员在服务器配置模型接口与密钥")
        return HTMLResponse(html.replace(
            "</body>", '<script src="/static/bridge.js"></script></body>', 1))

    @server.post("/api/{method}")
    async def api(method: str, request: Request):
        session = current(request, csrf=True)
        data = await payload(request)
        if set(data) != {"args"}:
            raise HTTPException(400, "接口参数无效")

        def dispatch():
            with session.lock:
                if auth.get(session.token) is not session:
                    raise HTTPException(401, "登录已失效")
                if session.api is None:
                    session.api = WebApi(settings, workspaces, session.token, factory)
                try:
                    result = session.api.dispatch(method, data["args"])
                    # 错误或模型输出不得意外把部署凭据送到浏览器。
                    for secret in (settings.password, settings.engine_env.get("API_KEY", "")):
                        if secret:
                            result = json.loads(json.dumps(result, ensure_ascii=False).replace(
                                json.dumps(secret, ensure_ascii=False)[1:-1], "[REDACTED]"))
                    return result
                except (ValueError, TypeError, OSError):
                    raise HTTPException(400, "操作失败：请检查参数、工作区状态或服务器配置")
        return await run_in_threadpool(dispatch)

    return server
