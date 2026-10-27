"""Docker 容器沙箱：把引擎关进一次性容器里运行，从根上隔开宿主机。

威胁模型与取舍（诚实说明）：
  - 能挡住：文件系统越界（只能看到挂载的项目目录）、Docker/数据库操作
    （容器内没有 docker 命令、没挂 docker socket）、写系统目录、消耗宿主资源；
  - 挡不住：引擎本身**必须联网调用 LLM API**，所以容器保留网络；模型通过
    run_command 发起的网络请求仍由工具级开关（ALLOW_NETWORK/NET_ALLOW）管控；
  - 必须承认：容器不是绝对安全（内核/运行时漏洞仍可能逃逸），高危操作的人工
    审批（R31 的确认卡点）仍然保留，属于纵深防御的最后一层。

可验证状态：本模块的可用性检测与命令构造有离线单测；容器内真机运行需要
已安装 Docker Desktop，未在无 Docker 环境验证过（see README）。
"""
import os
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

IMAGE_TAG = "jm-engine:latest"
CONTAINER_WORKDIR = "/workspace"
CONTAINER_APP = "/app"

# 引擎源码文件（构建镜像时需要；冻结 exe 下无法取得）
ENGINE_SOURCES = (
    "agent.py", "team.py", "config.py", "tools.py", "compact.py", "redact.py",
    "journal.py", "session.py", "snapshot.py", "trust.py", "hooks.py",
    "mcp.py", "review.py", "handoff.py", "stdin_broker.py", "plan.py",
    "diagnose.py",
)
# handoff.py：agent.py 顶层 import；stdin_broker.py：main/工具确认通道；plan.py：计划模式

DOCKERFILE = """FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONIOENCODING=utf-8
RUN pip install --no-cache-dir "openai>=1.40"
WORKDIR /app
COPY {sources} /app/
RUN useradd -m -u 10001 jm
USER jm
WORKDIR {workdir}
# 不设 ENTRYPOINT：完整命令由 build_run_command 指定（避免入口与其参数叠加重复）
CMD ["python", "/app/agent.py"]
"""


class SandboxUnavailable(RuntimeError):
    """沙箱不可用（未安装 Docker / 无法从冻结 exe 构建镜像等）。"""


def docker_exe():
    """定位 docker CLI：DOCKER_BIN 环境变量 > PATH > 常见安装位置。

    Docker Desktop 常被装在 PATH 之外（例如 D:\\Docker\\Desktop\\resources\\bin），
    且安装后需重开终端 PATH 才生效——这里主动探测，避免误报"未安装"。
    """
    override = os.environ.get("DOCKER_BIN")
    if override and Path(override).is_file():
        return override
    found = shutil.which("docker")
    if found:
        return found
    fixed = (
        "C:/Program Files/Docker/Docker/resources/bin/docker.exe",
        "C:/Program Files/Docker/resources/bin/docker.exe",
        "C:/Docker/Desktop/resources/bin/docker.exe",
        "D:/Docker/Desktop/resources/bin/docker.exe",
        "D:/Docker/Docker/resources/bin/docker.exe",
        "E:/Docker/Desktop/resources/bin/docker.exe",
    )
    for c in fixed:
        if Path(c).is_file():
            return c
    # 兜底：扫常见父目录下两层的 resources/bin/docker.exe
    for parent in ("C:/Program Files/Docker", "C:/Docker", "D:/Docker", "E:/Docker"):
        base = Path(parent)
        if not base.is_dir():
            continue
        for p in base.glob("*/resources/bin/docker.exe"):
            if p.is_file():
                return str(p)
        for p in base.glob("resources/bin/docker.exe"):
            if p.is_file():
                return str(p)
    return None


def docker_env():
    """调用 docker 时的环境：把 docker 自己的 bin 目录加进 PATH。

    Docker Desktop 的凭据助手（docker-credential-desktop.exe）就在该目录；
    PATH 未刷新时 CLI 能跑但拉镜像会报 "exec: docker-credential-desktop not found"。
    """
    exe = docker_exe()
    env = dict(os.environ)
    if exe:
        bindir = os.path.dirname(exe)
        path = env.get("PATH", "")
        if bindir.lower() not in path.lower():
            env["PATH"] = bindir + os.pathsep + path
    return env


def _run(cmd, timeout=60):
    kwargs = {"capture_output": True, "text": True, "env": docker_env(),
              "encoding": "utf-8", "errors": "replace", "timeout": timeout}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    return subprocess.run(cmd, **kwargs)


def available():
    """返回 (可用?, 原因)。不抛异常——调用方据此给用户可读提示。"""
    exe = docker_exe()
    if not exe:
        return False, ("未找到 docker 命令（请安装 Docker Desktop，"
                       "或设置环境变量 DOCKER_BIN 指向 docker.exe）")
    try:
        r = _run([exe, "info", "--format", "{{.ServerVersion}}"], timeout=30)
    except Exception as e:
        return False, f"docker 调用失败: {type(e).__name__}"
    if r.returncode != 0:
        detail = (r.stderr or r.stdout or "").strip().splitlines()
        first = detail[0][:120] if detail else "未知错误"
        return False, f"Docker 服务不可用（Docker Desktop 是否已启动？）: {first}"
    return True, f"Docker {r.stdout.strip()}"


def engine_root() -> Path:
    """引擎源码目录；冻结 exe 下无法取到 → 抛 SandboxUnavailable。"""
    import sys
    if getattr(sys, "frozen", False):
        raise SandboxUnavailable(
            "沙箱模式需要用源码运行（python agent.py --sandbox）："
            "冻结的 jm.exe 内不含可复制的引擎源码，无法构建镜像。"
            "也可以先在有源码的机器上构建镜像 jm-engine:latest 再使用。")
    root = Path(__file__).resolve().parent
    missing = [f for f in ENGINE_SOURCES if not (root / f).exists()]
    if missing:
        raise SandboxUnavailable(f"引擎源码不完整，缺少: {', '.join(missing[:3])}")
    return root


def image_exists() -> bool:
    exe = docker_exe()
    if not exe:
        return False
    try:
        return _run([exe, "image", "inspect", IMAGE_TAG]).returncode == 0
    except Exception:
        return False


def build_image(force: bool = False) -> str:
    """构建引擎镜像（幂等；已存在则跳过）。返回状态说明。"""
    ok, reason = available()
    if not ok:
        raise SandboxUnavailable(reason)
    if image_exists() and not force:
        return f"镜像已存在: {IMAGE_TAG}"
    root = engine_root()
    # 在临时构建目录里生成 Dockerfile + 复制源码，避免污染项目
    with tempfile.TemporaryDirectory(prefix="jm-build-") as td:
        ctx = Path(td)
        for f in ENGINE_SOURCES:
            shutil.copy2(root / f, ctx / f)
        (ctx / "Dockerfile").write_text(
            DOCKERFILE.format(sources=" ".join(ENGINE_SOURCES), workdir=CONTAINER_WORKDIR),
            encoding="utf-8")
        r = _run([docker_exe() or "docker", "build", "-t", IMAGE_TAG,
                  "-f", str(ctx / "Dockerfile"), str(ctx)], timeout=900)
        if r.returncode != 0:
            tail = "\n".join((r.stderr or r.stdout or "").strip().splitlines()[-6:])
            raise SandboxUnavailable(f"镜像构建失败:\n{tail}")
    return f"镜像构建完成: {IMAGE_TAG}"


def _env_file(vars_: dict) -> Path:
    """把环境变量写成临时 --env-file（比 -e 更不易在进程列表里暴露），
    调用方在容器启动后应立即删除。"""
    fd, path = tempfile.mkstemp(prefix="jm-env-", suffix=".env")
    os.close(fd)
    p = Path(path)
    lines = []
    for k, v in vars_.items():
        if v is None:
            continue
        # --env-file 格式：KEY=VALUE，值中的换行会破坏格式 → 拒绝
        sval = str(v)
        if "\n" in sval or "\r" in sval:
            continue
        lines.append(f"{k}={sval}")
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return p


def cleanup_when_done(proc, path) -> None:
    """进程结束后删除临时 env 文件。

    不能在 Popen 之后立即删除：docker CLI 解析 --env-file 是启动后的异步动作，
    立即删除会报 "open ...: The system cannot find the file specified"（已实测）。
    """
    def _wait_and_remove():
        try:
            proc.wait()
        except Exception:
            pass
        try:
            Path(path).unlink()
        except OSError:
            pass
    import threading
    threading.Thread(target=_wait_and_remove, daemon=True).start()


def build_run_command(project_dir, mode="agent", env_vars=None,
                      memory="2g", cpus="2", pids=512, extra_args=None,
                      engine_args=None):
    """构造 docker run 参数（纯函数，便于离线测试）。

    隔离要点：
      - 只挂载项目目录到 /workspace，容器内看不到宿主其它文件；
      - 不挂 docker.sock → 容器里无法操作宿主的 Docker/数据库容器；
      - 只读根文件系统 + /tmp tmpfs（引擎只能写工作区）；
      - 内存/CPU/进程数上限；--rm 一次性，结束即销毁。

    engine_args 追加在容器内命令之后（--plan/--read-only/--resume 等）；
    extra_args 是 docker run 自身的选项。"""
    project_dir = Path(project_dir).resolve()
    name = f"jm-{uuid.uuid4().hex[:8]}"
    args = [
        docker_exe() or "docker", "run", "-i", "--rm",
        "--name", name,
        "--memory", memory,
        "--cpus", cpus,
        "--pids-limit", str(pids),
        "--read-only",
        "--tmpfs", "/tmp:rw,size=256m",
        "-v", f"{project_dir}:{CONTAINER_WORKDIR}:rw",
        "-w", CONTAINER_WORKDIR,
        "-e", "PYTHONUNBUFFERED=1",
        "-e", "PYTHONIOENCODING=utf-8",
        "-e", "JM_IN_SANDBOX=1",
    ]
    if env_vars:
        args += ["--env-file", str(env_vars)]
    if extra_args:
        args += list(extra_args)
    args += [IMAGE_TAG, "python", f"{CONTAINER_APP}/{mode}.py"]
    args += list(engine_args or [])
    return args


def check_ready(project_dir, mode="agent", env_vars=None) -> dict:
    """启动前自检：Docker 可用 + 镜像存在 + 命令可构造。返回诊断信息。"""
    ok, reason = available()
    if not ok:
        return {"ok": False, "msg": reason}
    if not image_exists():
        return {"ok": False, "msg": (f"镜像 {IMAGE_TAG} 不存在。请先在源码目录运行: "
                                     f"python agent.py --sandbox --build-image")}
    try:
        cmd = build_run_command(project_dir, mode, env_vars)
    except Exception as e:
        return {"ok": False, "msg": f"命令构造失败: {e}"}
    return {"ok": True, "msg": reason, "cmd": cmd}
