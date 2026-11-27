"""Web 演示配置：不读取工作区中的配置或桌面提供商文件。"""
import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit


@dataclass
class WebSettings:
    username: str
    password: str = field(repr=False)
    data_dir: Path = field(default_factory=lambda: Path("web-data"))
    origin: str = "http://127.0.0.1:8000"
    secure_cookie: bool = False
    ttl: int = 8 * 3600
    max_logins: int = 4
    max_engines: int = 1
    max_sessions: int = 8
    max_body: int = 24 * 1024 * 1024
    engine_env: dict = field(default_factory=dict, repr=False)

    def __post_init__(self):
        if not self.username.strip() or len(self.password) < 16:
            raise ValueError("请配置 JM_WEB_USER 和至少 16 字符的 JM_WEB_PASSWORD（不能使用默认密码）")
        self.data_dir = Path(self.data_dir).resolve()
        u = urlsplit(self.origin)
        if (u.scheme not in ("http", "https") or not u.netloc or u.username
                or u.password or u.path not in ("", "/") or u.query or u.fragment):
            raise ValueError("JM_WEB_ORIGIN 必须是完整的网站源，如 https://jm.example.com")
        self.origin = self.origin.rstrip("/")
        if u.scheme == "http" and u.hostname not in ("localhost", "127.0.0.1", "::1"):
            raise ValueError("公网入口必须使用 HTTPS；HTTP 仅允许 localhost/127.0.0.1 隧道测试")
        if u.scheme == "https" and not self.secure_cookie:
            raise ValueError("HTTPS 入口必须设置 JM_WEB_SECURE_COOKIE=1")
        if not (60 <= self.ttl <= 86400 and 1 <= self.max_logins <= 16
                and 1 <= self.max_engines <= 8 and 1 <= self.max_sessions <= 30):
            raise ValueError("Web 会话/并发限制超出允许范围")

    @classmethod
    def from_env(cls):
        # 在导入桌面 app/config（可能加载 .env）之前调用。
        # 密钥经 <NAME>_FILE 间接读取（compose secrets 挂载 /run/secrets/…）：
        # 直接 env 注入的明文对 docker inspect / 容器 /proc/1/environ 可读，
        # secrets 文件只进挂载点，不进环境。
        def secret(name):
            path = os.environ.get(name + "_FILE")
            if path:
                try:
                    value = Path(path).read_text(encoding="utf-8").strip()
                except OSError as exc:
                    raise ValueError(f"无法读取密钥文件 {name}_FILE={path}: {exc}")
                if value:
                    return value
            return os.environ.get(name, "")

        env = {k: os.environ[k] for k in (
            "BASE_URL", "MODEL", "PLANNER_MODEL", "REASONING_EFFORT",
            "CONTEXT_TOKENS", "NET_ALLOW", "WEB_ALLOW") if k in os.environ}
        api_key = secret("API_KEY")
        if api_key:
            env["API_KEY"] = api_key
        return cls(
            username=os.environ.get("JM_WEB_USER", ""),
            password=secret("JM_WEB_PASSWORD"),
            data_dir=Path(os.environ.get("JM_WEB_DATA", "web-data")),
            origin=os.environ.get("JM_WEB_ORIGIN", "http://127.0.0.1:8000"),
            secure_cookie=os.environ.get("JM_WEB_SECURE_COOKIE", "0") == "1",
            ttl=int(os.environ.get("JM_WEB_TTL", "28800")),
            max_engines=int(os.environ.get("JM_WEB_MAX_ENGINES", "1")),
            engine_env=env)
