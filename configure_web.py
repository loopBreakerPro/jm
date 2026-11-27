"""仅在服务器交互式生成 .env.web，不回显密码或模型密钥。"""
import getpass
import os
from pathlib import Path


def quoted(value):
    if any(c in value for c in "\r\n\x00'"):
        raise ValueError("配置值不能包含换行、NUL 或单引号")
    return "'" + value + "'"


def main():
    from web_config import WebSettings
    target = Path(__file__).resolve().parent / ".env.web"
    if target.exists():
        raise SystemExit(".env.web 已存在，未覆盖。修改请用 nano .env.web；注意不要公开内容。")
    username = input("网站用户名 [teacher]: ").strip() or "teacher"
    password = getpass.getpass("网站密码（至少16字符，不回显）: ")
    if password != getpass.getpass("再次输入网站密码: "):
        raise SystemExit("两次密码不同，未保存")
    origin = input("网站源 [http://127.0.0.1:8000，先私下验收]: ").strip() or "http://127.0.0.1:8000"
    key = getpass.getpass("模型 API_KEY（不回显；可留空只验收登录页）: ")
    base = input("模型 BASE_URL [https://api.deepseek.com]: ").strip() or "https://api.deepseek.com"
    model = input("模型名称 [deepseek-chat]: ").strip() or "deepseek-chat"
    from urllib.parse import urlsplit
    if key and urlsplit(base).scheme != "https":
        raise SystemExit("模型接口必须使用 HTTPS")
    secure = origin.startswith("https://")
    WebSettings(username, password, origin=origin, secure_cookie=secure, max_engines=1)
    # 密钥不进 .env.web：经 env_file 注入的明文对 docker inspect / 容器内
    # /proc/1/environ 可读。写入独立 0600 文件，由 compose secrets 挂载到
    # /run/secrets/，容器内经 <NAME>_FILE 间接读取。
    secrets_dir = target.parent / ".web-secrets"
    secrets_dir.mkdir(mode=0o700, exist_ok=True)
    for name, value in (("jm_web_password", password), ("jm_api_key", key)):
        path = secrets_dir / name
        if path.exists():
            raise SystemExit(f"{path.name} 已存在，未覆盖。")
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as stream:
            stream.write(value)
    values = {"JM_WEB_USER": username,
              "JM_WEB_PASSWORD_FILE": "/run/secrets/jm_web_password",
              "JM_WEB_ORIGIN": origin.rstrip('/'), "JM_WEB_SECURE_COOKIE": '1' if secure else '0',
              "JM_WEB_MAX_ENGINES": '1', "API_KEY_FILE": "/run/secrets/jm_api_key",
              "BASE_URL": base, "MODEL": model}
    text = "\n".join(k + "=" + quoted(v) for k, v in values.items()) + "\n"
    fd = os.open(str(target), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as stream:
        stream.write(text)
    print("已保存 .env.web 与 .web-secrets/（仅所有者可读写）。不要截图、提交或发给他人。")


if __name__ == '__main__':
    main()
