"""短期演示账号：随机服务端会话、固定有效期与有界登录限速。"""
import hashlib
import hmac
import secrets
import threading
import time
from collections import deque
from dataclasses import dataclass, field


@dataclass
class Login:
    token: str = field(repr=False)
    csrf: str = field(repr=False)
    expires: float
    api: object = None
    lock: object = field(default_factory=threading.RLock, repr=False)

    def close(self):
        with self.lock:
            if self.api is not None:
                self.api.close()
                self.api = None


class AuthStore:
    def __init__(self, settings):
        self.settings = settings
        self.lock = threading.RLock()
        self.logins = {}
        self.attempts = deque(maxlen=100)
        self.salt = secrets.token_bytes(32)
        self.password_hash = hashlib.scrypt(settings.password.encode(), salt=self.salt,
                                             n=16384, r=8, p=1)

    def sweep(self):
        now = time.monotonic()
        with self.lock:
            old = [self.logins.pop(k) for k, v in list(self.logins.items())
                   if v.expires <= now]
        for login in old:
            login.close()

    def authenticate(self, username, password):
        # 全局有界**失败**窗口：避免可伪造代理地址带来的绕过和无限字典增长。
        # 只记失败尝试——成功登录不占惩罚窗口；且公网 443 上持续不断的扫描
        # 噪声不能把账号无限期 429 锁死，per-IP 前置限速交给 nginx
        # （deploy/nginx-jm.conf.example 的 limit_req）。
        now = time.monotonic()
        with self.lock:
            while self.attempts and self.attempts[0] < now - 60:
                self.attempts.popleft()
            if len(self.attempts) >= 10:
                raise ValueError("尝试过于频繁，请一分钟后再试")
        supplied = hashlib.scrypt(password.encode(), salt=self.salt, n=16384, r=8, p=1)
        valid = hmac.compare_digest(username.encode(), self.settings.username.encode())
        valid &= hmac.compare_digest(supplied, self.password_hash)
        if not valid:
            with self.lock:
                self.attempts.append(now)
            return None
        self.sweep()
        with self.lock:
            if len(self.logins) >= self.settings.max_logins:
                raise ValueError("登录会话已达上限，请退出旧页面或等待会话过期")
            token = secrets.token_urlsafe(32)
            login = Login(token, secrets.token_urlsafe(32), now + self.settings.ttl)
            self.logins[token] = login
            return login

    def get(self, token):
        with self.lock:
            login = self.logins.get(token or "")
            if login and login.expires > time.monotonic():
                return login
        return None

    def logout(self, token):
        with self.lock:
            login = self.logins.pop(token or "", None)
        if login:
            login.close()

    def close(self):
        with self.lock:
            old = list(self.logins.values())
            self.logins.clear()
        for login in old:
            login.close()
