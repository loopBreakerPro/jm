"""容器内健康检查：Host 使用部署源，不关闭服务的 Host 校验。"""
import json
import os
import urllib.request
from urllib.parse import urlsplit


def main():
    host = urlsplit(os.environ.get("JM_WEB_ORIGIN", "http://127.0.0.1:8000")).netloc
    req = urllib.request.Request("http://127.0.0.1:8000/healthz", headers={"Host": host})
    with urllib.request.urlopen(req, timeout=4) as response:
        if not json.load(response).get("ok"):
            raise SystemExit(1)


if __name__ == "__main__":
    main()
