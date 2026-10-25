"""pytest 全局配置：在任何 pi 模块导入前设置测试环境。"""
import os
import tempfile

os.environ.setdefault("API_KEY", "test-key")
os.environ["SESSION_AUTOSAVE"] = "0"          # 测试不落会话文件
os.environ.setdefault("MCP_ENABLE", "0")      # 默认不连 MCP，单独的用例再开
os.environ.setdefault("LOG_DIR", os.path.join(tempfile.gettempdir(), "pi-test-logs"))
os.environ.setdefault("TRUST_ENABLE", "1")
os.environ.setdefault("PI_DIR", os.path.join(tempfile.gettempdir(), "pi-test-pidir"))


import pytest


@pytest.fixture
def config_module():
    """返回 config 模块本体，用例可直接改属性（进程内生效）。"""
    import config
    return config
