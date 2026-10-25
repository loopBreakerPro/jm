"""R2 修复的回归用例：白名单穿透与子进程环境泄露（均有修复前证据）。"""
import config
from tools import Toolset


def test_net_allow_url_host_matching():
    ws = Toolset(".", "worker", name="w")
    config.ALLOW_NETWORK = False
    config.NET_ALLOW = ["pypi.org"]
    # 修复前为 True（子串穿透）
    assert ws._net_allowed("curl https://evil.com/?ref=pypi.org") is False
    assert ws._net_allowed("curl https://evil.com/pip.html") is False
    assert ws._net_allowed("pip install -i https://mirrors.aliyun.com/pypi/simple/ x") is False
    # 合法路径不受影响
    assert ws._net_allowed("curl https://pypi.org/simple/requests/") is True
    assert ws._net_allowed("curl https://files.pypi.org/x") is True      # 子域放行
    assert ws._net_allowed("pip install requests") is True               # 默认源放行
    assert ws._net_allowed("ping pypi.org") is True                      # 无 URL 时子串放行
    assert ws._net_allowed("curl https://evil.com") is False
    config.NET_ALLOW = []


def test_child_env_sanitized(tmp_path):
    """修复前：python -c print(os.environ['API_KEY']) 会把密钥打进工具输出。"""
    import os
    os.environ["API_KEY"] = "sk-LEAK-TEST-123456"
    ws = Toolset(tmp_path, "worker", name="w")
    out = ws.run_command('python -c "import os; print(os.environ.get(\'API_KEY\'))"')
    assert "sk-LEAK-TEST-123456" not in out
    assert "None" in out                                    # 子进程里变量已不存在
    # 豁免机制
    config.ENV_ALLOW = ["API_KEY"]
    out2 = ws.run_command('python -c "import os; print(os.environ.get(\'API_KEY\'))"')
    assert "sk-LEAK-TEST-123456" in out2
    config.ENV_ALLOW = []
    # 普通变量不受影响
    os.environ["PI_TEST_PLAIN"] = "kept"
    out3 = ws.run_command('python -c "import os; print(os.environ.get(\'PI_TEST_PLAIN\'))"')
    assert "kept" in out3
