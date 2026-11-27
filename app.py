"""jm 桌面版：pywebview 窗口驱动 CLI 引擎（agent.py / team.py 子进程），零改引擎。

用法:
  python app.py                      # 开发模式打开窗口
  jm.exe                             # PyInstaller 打包后双击即用
  jm.exe --jm-cli agent [args...]    # 内部：以 CLI 模式运行引擎（打包版子进程走这里）

打包（产物 dist/jm.exe，双击可用，无需装 Python）:
  pip install -r requirements-desktop.txt
  pyinstaller --onefile --windowed --name jm app.py

版本更新: config.VERSION 与 GitHub Releases 最新 tag 对比（窗口内"检查更新"）；
发新版 = 提交代码后打 tag、构建新 exe、发布 Release。
"""
import json
import os
import re
import subprocess
import sys
import threading
import time
import webbrowser
from collections import deque
from pathlib import Path

BASE_DIR = Path(sys.executable).parent if getattr(sys, "frozen", False) \
    else Path(__file__).resolve().parent

# 用户级配置目录（跨 exe 版本/源码目录共享，避免"切换后配置消失"）
if sys.platform == "win32":
    _USER_DIR = Path(os.environ.get("APPDATA",
                     os.path.expandvars(r"%USERPROFILE%\AppData\Roaming"))) / "jm"
else:
    _USER_DIR = Path(os.environ.get("XDG_CONFIG_HOME",
                     os.path.expanduser("~/.config"))) / "jm"

# 兼容旧位置：第一次启动时若用户目录无配置，从旧位置迁移
_OLD_SETTINGS = [
    BASE_DIR / "settings.json",                                  # jm 根目录
    BASE_DIR.parent / "settings.json" if BASE_DIR.name == "dist" else None,  # 上级目录
    Path(__file__).resolve().parent / "settings.json",           # 源码目录
]

import config

try:
    import tools as _tools                       # 复用杀进程树
except Exception:
    _tools = None

_APPROVAL_MARK = "[y/N]"
_SESSION_RECORD = re.compile(r"(?:本会话记录|团队状态已保存)\s*[:：]\s*(\S+)")


def _rel_time(ts: float) -> str:
    """相对时间：刚刚 / N分钟 / N小时 / N天（参考主流客户端的会话时间显示）。"""
    d = time.time() - ts
    if d < 60:
        return "刚刚"
    if d < 3600:
        return f"{int(d // 60)}分钟"
    if d < 86400:
        return f"{int(d // 3600)}小时"
    return f"{int(d // 86400)}天"


class AgentProcess:
    """以子进程方式驱动 CLI 引擎；流式收集输出行，识别审批提示。"""

    def __init__(self, mode: str, cwd: Path, approval: str = "ask",
                 readonly: bool = False, env_extra=None, sandbox: bool = False,
                 plan_phase: str = ""):
        self.plan_phase = plan_phase              # "" | "plan" | "execute"
        self.mode = mode                          # "agent" | "team"
        self.cwd = Path(cwd)
        self.approval = approval                  # ask | yolo（会话级"完全权限"）
        self.readonly = readonly                  # 仅可查看
        self.env_extra = env_extra or {}          # GUI 设置的模型提供商（环境变量注入）
        self.sandbox = sandbox                    # Docker 容器沙箱（隔离宿主机）
        self.title = "新会话"
        self.proc = None
        self.lines = deque(maxlen=4000)
        self.cursor = 0             # GUI 已取走的行数（累计口径，配合 total）
        self.total = 0              # 累计追加行数（单调递增；环形覆盖后游标仍正确）
        self.busy = False           # 引擎是否在执行（thinking/idle 事件驱动）；
                                    # 进程存活 ≠ 在忙——交互循环空闲时仍可发新任务
        self.awaiting = False
        self.lock = threading.Lock()
        self._container = None        # 沙箱容器名（CLI 被强杀时容器可能继续运行）
        self.session_file = None      # 引擎打印的会话文件（重启时自动 --resume）
        self._ever_started = False    # 是否启动过（区分首次启动与停止后重启）

    def _base_argv(self):
        if getattr(sys, "frozen", False):
            return [sys.executable, "--jm-cli", self.mode]
        return [sys.executable, "-u", str(BASE_DIR / f"{self.mode}.py")]

    def _argv(self):
        """非沙箱模式的完整命令行（测试会覆盖本方法注入桩脚本）。"""
        return self._base_argv() + self._engine_flags()

    def _resume_arg(self):
        """重启时要恢复的会话：显式载入的文件优先，否则用引擎上次打印的会话文件。"""
        p = getattr(self, "_resume_file", None)
        if not p:
            return None
        if self.sandbox and os.path.isabs(p):
            try:                       # 容器只挂载项目目录：绝对路径转相对路径
                return str(Path(p).resolve().relative_to(Path(self.cwd).resolve()))
            except ValueError:
                self._push("[恢复] 该会话文件不在项目目录内，沙箱模式下无法恢复")
                return None
        return p

    def _engine_flags(self):
        flags = []
        if self.plan_phase == "plan":
            flags.append("--plan")
        elif self.plan_phase == "execute":
            flags.append("--execute-plan")
        elif self.readonly:
            flags.append("--read-only")
        if self.approval == "yolo":
            flags += ["--approval-mode", "yolo"]
        resume = self._resume_arg()
        if resume:
            flags += ["--resume", resume]
            self._resume_file = None
        return flags

    def _process_env(self):
        """桌面继承环境；Web 入口可覆盖以避免把登录凭据传入引擎。"""
        return dict(os.environ)

    def start(self):
        if self.proc and self.proc.poll() is None:
            return False
        # 停止/崩溃后重启：自动沿用上次会话/团队状态，避免"继续"变成从零开始。
        auto = False
        if (self._ever_started and self.session_file
                and not getattr(self, "_resume_file", None)):
            target = Path(self.cwd) / self.session_file
            if target.exists():
                self._resume_file = self.session_file
                auto = True
        self._ever_started = True
        env = {**self._process_env(), "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1",
               **self.env_extra}
        env_file = None
        if self.sandbox:
            import sandbox as SB
            ok, reason = SB.available()
            if not ok:
                raise RuntimeError(f"沙箱不可用: {reason}")
            if not SB.image_exists():
                raise RuntimeError(f"沙箱镜像不存在，请先运行: python agent.py --build-image")
            vars_ = {k: env.get(k) for k in
                     ("API_KEY", "BASE_URL", "MODEL", "PLANNER_MODEL",
                      "CONTEXT_TOKENS", "ALLOW_NETWORK", "NET_ALLOW")}
            vars_ = {k: v for k, v in vars_.items() if v}
            env_file = SB._env_file(vars_)
            # 容器内的引擎参数（--plan/--read-only/--resume 等）必须透传；
            # mode 用 self.mode——团队会话 + 沙箱曾静默退化成单代理引擎
            argv = SB.build_run_command(self.cwd, self.mode, env_file,
                                        engine_args=self._engine_flags())
            run_cwd = None                        # docker CLI 用进程默认目录
            try:
                i = argv.index("--name")
                self._container = argv[i + 1]
            except (ValueError, IndexError):
                self._container = None
            self._push("[沙箱] 引擎运行在 Docker 容器内（仅挂载当前项目目录）")
            self.busy = True
        else:
            argv, run_cwd = self._argv(), self.cwd
        if auto:
            pass   # 自动恢复是纯机制，不刷聊天流——用户在下一条消息里就能看到上下文还在
        kwargs = {"stdin": subprocess.PIPE, "stdout": subprocess.PIPE,
                  "stderr": subprocess.STDOUT, "text": True, "encoding": "utf-8",
                  "errors": "replace", "cwd": run_cwd, "env": env}
        if sys.platform == "win32":
            # 只用 CREATE_NO_WINDOW：DETACHED_PROCESS 与它互斥（MSDN），组合使用行为无保证
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            si.wShowWindow = 0            # SW_HIDE
            kwargs["startupinfo"] = si
        else:
            kwargs["start_new_session"] = True    # killpg 只能终止引擎，不能连带父 Web 服务
        self.proc = subprocess.Popen(argv, **kwargs)
        if env_file is not None:
            SB.cleanup_when_done(self.proc, env_file)   # 进程退出后再清理（避免读取竞态）
        threading.Thread(target=self._pump, daemon=True).start()
        return True

    def _note_line(self, line: str) -> None:
        """捕获引擎启动时打印的“本会话记录: sessions/…”，供重启时 --resume。"""
        m = _SESSION_RECORD.search(line)
        if m:
            self.session_file = m.group(1).strip()

    def _push(self, line: str) -> None:
        """线程安全追加一行提示（total 与 drain 游标同口径）。"""
        with self.lock:
            self.lines.append(line)
            self.total += 1

    # 引擎启动/续跑时的"家务行"：对 CLI 有用，在 GUI 聊天流里是噪音——
    # 不显示（_note_line 仍会解析会话路径，自动续跑不受影响）
    _HOUSEKEEPING = re.compile(
        r"^(?:已恢复会话（fork 自 |已恢复团队状态（|本会话记录[:：]|"
        r"编程智能体已启动|多智能体团队已启动"
        r"|\[恢复\] 引擎重启)")

    def _pump(self):
        try:
            first_line = True
            for line in self.proc.stdout:
                s = line.rstrip("\n")
                self._note_line(s)
                if first_line:
                    self.busy = True            # 引擎开始输出 → 工作中
                    first_line = False
                if not s.strip() or self._HOUSEKEEPING.match(s):
                    continue
                with self.lock:
                    self.lines.append(s)
                    self.total += 1
                    if _APPROVAL_MARK in line:
                        self.awaiting = True
                    if s.startswith(config.STATUS_SENTINEL):
                        try:
                            st = json.loads(s[len(config.STATUS_SENTINEL):])
                            self.busy = (st.get("state") == "thinking")
                        except ValueError:
                            pass
        except Exception:
            pass
        finally:
            with self.lock:
                if self.lines and self.lines[-1] != "(引擎已退出)":
                    self.lines.append("(引擎已退出)")
                    self.total += 1
                self.awaiting = False
                self.busy = False
            self._docker_rm()          # CLI 被外部杀死时容器可能还在跑

    def _docker_rm(self):
        """强制删除本会话的沙箱容器（--rm 只在容器自然退出时生效）。"""
        name = getattr(self, "_container", None)
        if not name:
            return
        self._container = None
        try:
            import sandbox as SB
            kwargs = {"capture_output": True, "timeout": 20, "env": SB.docker_env()}
            if sys.platform == "win32":
                kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            subprocess.run([SB.docker_exe() or "docker", "rm", "-f", name], **kwargs)
        except Exception:
            pass

    def send(self, text: str, raw: bool = False, images=None):
        if self.title == "新会话" and text.strip():
            self.title = text.strip().splitlines()[0][:26]   # 会话标题取首条任务
        if self.proc and self.proc.poll() is None:
            try:
                if raw:
                    payload = text
                elif images:
                    payload = config.TASK_SENTINEL + json.dumps({"task": text, "images": images})
                else:
                    payload = config.TASK_SENTINEL + json.dumps(text)
                self.proc.stdin.write(payload + "\n")
                self.proc.stdin.flush()
            except Exception:
                return False
            with self.lock:
                self.lines.append(f"> {text}")
                self.total += 1
                self.awaiting = False
            return True
        return False

    def drain(self):
        # 游标用累计行数而非 deque 下标：触顶 4000 行后 len 不再增长，
        # 旧实现从此永远切片为空（GUI 收不到任何后续输出，含审批提示）。
        with self.lock:
            n_new = max(0, self.total - self.cursor)
            snapshot = list(self.lines)
            # 必须与 buffer 长度取 min：n_new 是「累计」口径，环形覆盖后可能大于
            # len(snapshot)，此时 len-n_new 变负数，Python 会静默按从尾部倒数的
            # 切片语义返回错误的一小段（甚至空），丢行且无任何报错。
            n_new = min(n_new, len(snapshot))
            out = snapshot[len(snapshot) - n_new:] if n_new else []
            self.cursor = self.total
            return out

    def peek(self, after: int = 0):
        """非消费读取 after（累计口径）之后的新行，返回 (行, 当前累计总数)。
        多标签页各持游标独立读，互不瓜分输出——drain 的游标是全局唯一的，
        先到的标签页会把行取走。环形覆盖后 after 处的旧行已丢：返回缓冲内
        最早可给的内容，调用方据 after + len(out) < total 自行重建转写。"""
        after = max(0, int(after))
        with self.lock:
            snapshot = list(self.lines)
            n_new = min(max(0, self.total - after), len(snapshot))
            out = snapshot[len(snapshot) - n_new:] if n_new else []
            return out, self.total

    def running(self):
        return bool(self.proc and self.proc.poll() is None)

    def stop(self):
        if self.proc and self.proc.poll() is None:
            if sys.platform != "win32":
                # EOF 让交互循环进入 finally，先清理引擎登记的后台任务。
                try:
                    self.proc.stdin.close()
                    self.proc.wait(timeout=2)
                except Exception:
                    pass
            if self.proc.poll() is None:
                if _tools is not None:
                    _tools._kill_tree(self.proc.pid)
                else:
                    self.proc.kill()
            try:
                self.proc.wait(timeout=5)
            except Exception:
                pass
        self._docker_rm()
        return not self.running()


class Api:
    """pywebview JS 桥。"""

    def __init__(self):
        self.sessions = {}               # 会话 key -> AgentProcess | None（惰性）
        self.meta = {}                   # 会话 key -> {mode, approval, readonly}
        self.active = None               # 当前显示/交互的会话 key
        self._ctr = 0
        self._slock = threading.Lock()   # pywebview 回调是多线程：会话表操作串行化
        self.workdir = BASE_DIR
        self._migrate_settings()         # 首次：把 .env 迁移为默认提供商

    # ---- 模型提供商设置（用户目录，跨版本/安装位置共享）----
    def _settings_file(self):
        return _USER_DIR / "settings.json"

    def _workspaces_file(self):
        return _USER_DIR / "workspaces.json"

    def _init_user_dir(self):
        _USER_DIR.mkdir(parents=True, exist_ok=True)

    def _migrate_to_user_dir(self, old_settings):
        """首次启动：若用户目录无配置，尝试从旧位置迁移。"""
        self._init_user_dir()
        new = self._settings_file()
        if new.exists():
            return new, False
        for src in _OLD_SETTINGS:
            if src and src.exists():
                try:
                    import shutil
                    shutil.copy2(src, new)
                except OSError:
                    data = json.loads(src.read_text(encoding="utf-8"))
                    self._save_settings(data)
                # 也迁移工作区列表
                old_ws = src.parent / "workspaces.json"
                new_ws = self._workspaces_file()
                if old_ws.exists() and not new_ws.exists():
                    try:
                        import shutil
                        shutil.copy2(old_ws, new_ws)
                    except OSError:
                        pass
                return new, True
        return new, False

    def _migrate_settings(self):
        """首次：迁移旧配置到用户目录；若全部缺失则从 .env 自举。"""
        new, _ = self._migrate_to_user_dir(self._settings_file())
        if new.exists() or not config.API_KEY:
            return
        try:
            self._save_settings({"providers": [{
                "name": "默认（迁移自 .env）", "base_url": config.BASE_URL,
                "api_key": config.API_KEY, "model": config.MODEL,
                "planner_model": config.PLANNER_MODEL}], "active": 0})
        except Exception:
            pass

    def _load_settings(self):
        f = self._settings_file()
        if f.exists():
            try:
                return json.loads(f.read_text(encoding="utf-8"))
            except Exception:
                try:                     # 损坏文件改名保留现场（含 API Key），避免
                    f.replace(f.with_suffix(".json.corrupt"))  # 下次保存无声覆盖
                except OSError:
                    pass
        return {"providers": [], "active": -1}

    def get_sandbox(self):
        return bool(self._load_settings().get("sandbox", False))

    def set_sandbox(self, on):
        data = self._load_settings()
        data["sandbox"] = bool(on)
        self._save_settings(data)
        return {"ok": True, "sandbox": bool(on)}

    def sandbox_status(self):
        """沙箱可用性自检（Docker 是否就绪、镜像是否已构建）。"""
        try:
            import sandbox as SB
            ok, reason = SB.available()
            if not ok:
                return {"ok": False, "msg": reason, "enabled": self.get_sandbox()}
            has_img = SB.image_exists()
            return {"ok": True, "msg": reason, "image": has_img,
                    "enabled": self.get_sandbox(),
                    "hint": "" if has_img else "镜像未构建：需在源码目录运行 python agent.py --build-image"}
        except Exception as e:
            return {"ok": False, "msg": f"{type(e).__name__}: {e}", "enabled": self.get_sandbox()}

    def _save_settings(self, data):
        self._init_user_dir()
        f = self._settings_file()
        tmp = f.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, f)               # 原子替换：中途崩溃不会留下半个 JSON

    def list_providers(self):
        """提供商列表；API_KEY 打码显示（后 4 位）。"""
        data = self._load_settings()
        out = []
        for i, p in enumerate(data.get("providers", [])):
            key = p.get("api_key", "")
            out.append({"index": i, "name": p.get("name", ""),
                        "base_url": p.get("base_url", ""),
                        "model": p.get("model", ""),
                        "planner_model": p.get("planner_model", ""),
                        "reasoning_effort": p.get("reasoning_effort", ""),
                        "key_hint": ("…" + key[-4:]) if len(key) > 4 else ("已设置" if key else ""),
                        "active": i == data.get("active", -1)})
        return out

    def save_provider(self, index, provider):
        """新增（index=null/""/true/-1 等一切非正常序号）或编辑（0 ≤ index < len）提供商。
        必填：base_url/api_key/model。"""
        data = self._load_settings()
        providers = data.setdefault("providers", [])
        clean = {"name": str(provider.get("name") or "未命名").strip()[:30],
                 "base_url": str(provider.get("base_url") or "").strip(),
                 "api_key": str(provider.get("api_key") or "").strip(),
                 "model": str(provider.get("model") or "").strip(),
                 "planner_model": str(provider.get("planner_model") or "").strip(),
                 "reasoning_effort": str(provider.get("reasoning_effort") or "").strip()[:10]}
        if not clean["base_url"] or not clean["api_key"] or not clean["model"]:
            return {"ok": False, "msg": "BASE_URL、API_KEY、模型 均为必填"}
        if (not isinstance(index, int) or isinstance(index, bool) or index < 0
                or index >= len(providers)):
            providers.append(clean)
            if data.get("active", -1) < 0:
                data["active"] = len(providers) - 1
        else:
            providers[index] = clean
        self._save_settings(data)
        return {"ok": True}

    def delete_provider(self, index):
        data = self._load_settings()
        providers = data.get("providers", [])
        if 0 <= index < len(providers):
            providers.pop(index)
            if data.get("active", -1) >= len(providers):
                data["active"] = len(providers) - 1
            self._save_settings(data)
        return {"ok": True}

    def fetch_models(self, base_url, api_key):
        """拉取提供商的模型列表（OpenAI 兼容 GET /models）。
        返回 {"ok": True, "models": [...]} 或 {"ok": False, "msg": 原因}。
        用户主动点击触发，不记录密钥到任何日志。"""
        import urllib.request
        import urllib.error
        base = str(base_url or "").strip().rstrip("/")
        key = str(api_key or "").strip()
        if not base or not key:
            return {"ok": False, "msg": "请先填写 BASE_URL 和 API_KEY"}
        url = base + "/models"
        try:
            req = urllib.request.Request(
                url, headers={"Authorization": f"Bearer {key}",
                              "User-Agent": "jm", "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=15) as r:
                data = json.loads(r.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            body = ""
            try:
                body = e.read().decode("utf-8", "replace")[:120]
            except Exception:
                pass
            return {"ok": False, "msg": f"HTTP {e.code}（Key 无效或该服务不支持 /models）{(': ' + body) if body else ''}"}
        except Exception as e:
            return {"ok": False, "msg": f"{type(e).__name__}: {str(e)[:120]}"}
        # 防御性解析：标准 {"data":[{"id":..}]}，兼容裸数组与 {"models":[...]}
        ids = []
        if isinstance(data, dict) and isinstance(data.get("data"), list):
            ids = [m.get("id") for m in data["data"] if isinstance(m, dict) and m.get("id")]
        elif isinstance(data, dict) and isinstance(data.get("models"), list):
            ids = [m.get("id") if isinstance(m, dict) else m for m in data["models"]]
            ids = [i for i in ids if isinstance(i, str)]
        elif isinstance(data, list):
            ids = [m.get("id") if isinstance(m, dict) else m for m in data]
            ids = [i for i in ids if isinstance(i, str)]
        if not ids:
            return {"ok": False, "msg": "响应里没有模型列表（该服务可能不支持 /models，可手动填写）"}
        return {"ok": True, "models": sorted(ids)}

    def get_provider_key(self, index):
        """编辑时回填完整 Key（本地文件本就明文存储，避免假掩码改坏密钥）。"""
        data = self._load_settings()
        providers = data.get("providers", [])
        if 0 <= index < len(providers):
            return providers[index].get("api_key", "")
        return ""

    def set_active_provider(self, index):
        data = self._load_settings()
        if 0 <= index < len(data.get("providers", [])):
            data["active"] = index
            self._save_settings(data)
            return {"ok": True}
        return {"ok": False, "msg": "索引无效"}

    def _active_env(self):
        """当前激活提供商 → 子引擎环境变量（config 的 .env 用 setdefault 加载，
        环境变量优先级更高，引擎无需任何改动）。无设置时返回空 dict。"""
        data = self._load_settings()
        providers = data.get("providers", [])
        idx = data.get("active", -1)
        if not providers or not (0 <= idx < len(providers)):
            return {}
        p = providers[idx]
        env = {"API_KEY": p["api_key"], "BASE_URL": p["base_url"], "MODEL": p["model"]}
        if p.get("planner_model"):
            env["PLANNER_MODEL"] = p["planner_model"]
        if p.get("reasoning_effort"):
            env["REASONING_EFFORT"] = p["reasoning_effort"]
        return env

    def active_model(self):
        """输入框右下角的模型标签：当前激活提供商的模型名 + 推理强度。"""
        data = self._load_settings()
        providers = data.get("providers", [])
        idx = data.get("active", -1)
        if not providers or not (0 <= idx < len(providers)):
            return {"model": config.MODEL, "effort": ""}
        p = providers[idx]
        return {"model": p.get("model") or config.MODEL,
                "effort": p.get("reasoning_effort", "")}

    # ---- 引擎控制 ----
    def env_check(self):
        """启动自检：检查是否有可用提供商（.env 或 settings.json 任一有 key）。"""
        data = self._load_settings()
        has_prov = bool(data.get("providers"))
        return {"has_key": has_prov or bool(config.API_KEY),
                "base_dir": str(_USER_DIR)}

    def pick_folder(self):
        import webview
        try:
            # 用窗口实例方法（挂父句柄）：模块级调用创建的对话框无属主，
            # 在 Windows 上会弹到主窗口后面，看起来就是"点了没反应"
            win = webview.windows[0] if webview.windows else None
            if win is not None:
                paths = win.create_file_dialog(webview.FOLDER_DIALOG)
            else:
                paths = webview.create_file_dialog(webview.FOLDER_DIALOG)
            if not paths:
                return {"path": "", "error": ""}          # 用户取消，正常
            self.workdir = Path(paths[0])
            self._registry_add(str(self.workdir))         # 记住项目，侧栏可来回切换
            return {"path": str(self.workdir), "error": ""}
        except Exception as e:
            return {"path": "", "error": f"{type(e).__name__}: {e}"}

    # ---- 工作区注册表（用户目录，跨版本/安装位置共享）----
    def _registry_file(self):
        return _USER_DIR / "workspaces.json"

    def _load_registry(self):
        self._init_user_dir()
        f = self._registry_file()
        if f.exists():
            try:
                return [p for p in json.loads(f.read_text(encoding="utf-8")).get("projects", [])
                        if Path(p).is_dir()]
            except Exception:
                return []
        return []

    def _save_registry(self, projects):
        try:
            self._init_user_dir()
            f = self._registry_file()
            tmp = f.with_suffix(".json.tmp")
            tmp.write_text(json.dumps({"projects": projects}, ensure_ascii=False),
                           encoding="utf-8")
            os.replace(tmp, f)
        except Exception:
            pass

    def _registry_add(self, path):
        projects = [p for p in self._load_registry() if p != path]
        projects.insert(0, path)
        self._save_registry(projects[:20])

    def list_projects(self):
        """注册的项目列表：名称、会话数、最近活动（相对时间）。"""
        projects = self._load_registry()
        if not projects:                     # 首次使用：注册当前目录
            projects = [str(self.workdir)]
            self._save_registry(projects)
        out = []
        for p in projects:
            d = Path(p) / config.SESSION_DIR
            files = (sorted(d.glob("session-*.jsonl"),
                            key=lambda x: x.stat().st_mtime, reverse=True)
                     if d.exists() else [])
            out.append({"path": p, "name": Path(p).name or p, "sessions": len(files),
                        "last": _rel_time(files[0].stat().st_mtime) if files else "—"})
        return out

    def select_project(self, path):
        if Path(path).is_dir():
            if self.workdir and Path(self.workdir).resolve() == Path(path).resolve():
                st = "trusted"           # 重复点击当前项目：不清空活动会话
                if config.TRUST_ENABLE:
                    import trust as project_trust
                    st = project_trust.status(path)
                return {"ok": True, "trust": st}
            self.workdir = Path(path)
            self._clear_all_sessions()       # 切项目清空全部活动会话（引擎按项目隔离，防串目录）
            st = "trusted"
            if config.TRUST_ENABLE:
                import trust as project_trust
                st = project_trust.status(path)
            return {"ok": True, "trust": st}
        return {"ok": False, "trust": ""}

    def trust_project(self, path, trusted):
        """GUI 的信任决策持久化（引擎侧读取同一份 store）。"""
        import trust as project_trust
        project_trust.set_trust(path, bool(trusted))
        return {"ok": True}

    def remove_project(self, path):
        self._save_registry([p for p in self._load_registry() if p != path])
        if str(self.workdir) == path:
            self.workdir = BASE_DIR
        return {"ok": True}

    def ensure(self, mode=None, approval=None, readonly=None):
        """确保当前活动会话有引擎进程（惰性创建：首次发任务才真正启动）。"""
        key = self.active
        if key is None:
            key = self.create_session(mode or "agent", approval or "ask")
        meta = self.meta[key]
        # 惰性创建持会话锁：pywebview 回调多线程，并发 ensure 会各建一个引擎
        # 进程、后者覆盖前者（孤儿引擎 + 状态错位）
        with self._slock:
            if self.sessions[key] is None:
                m = mode or meta["mode"]
                ro = bool(readonly or meta.get("readonly"))
                ap = AgentProcess("agent" if ro else m, self.workdir,
                                  approval=approval or meta["approval"],
                                  readonly=ro, env_extra=self._active_env(),
                                  sandbox=self.get_sandbox(),
                                  plan_phase=meta.get("plan_phase", ""))
                if meta.get("resume_file"):
                    ap._resume_file = meta["resume_file"]
                self.sessions[key] = ap
        ap = self.sessions[key]
        ap.cwd = self.workdir
        try:
            ap.start()
        except Exception as e:
            self.sessions[key] = None    # 复位槽位：下次发送可重试
            raise RuntimeError(f"引擎启动失败: {e}") from e
        return True

    def send(self, text, images=None):
        ap = self.sessions.get(self.active) if self.active else None
        if ap is None:
            return {"ok": False, "msg": "引擎未启动"}
        imgs = None
        if images:
            try:
                imgs = json.loads(images) if isinstance(images, str) else images
            except ValueError:
                imgs = None
        ok = ap.send(text, images=imgs)
        return {"ok": ok, "msg": "" if ok else "引擎未运行"}

    def answer(self, c):
        """审批应答（y/n）：走原始单行通道，不能加任务协议哨兵，
        否则引擎会把 "y" 当成新任务文本而不是审批答案。
        非审批态直接拒绝——否则点击会被当成字面任务 "y" 发给引擎
        （web_api.answer 同型守卫已有，桌面此前缺失）。"""
        ap = self.sessions.get(self.active) if self.active else None
        if ap is None:
            return {"ok": False, "msg": "引擎未启动"}
        if c not in ("y", "n") or not ap.awaiting:
            return {"ok": False, "msg": "当前没有待审批操作"}
        ok = ap.send(str(c), raw=True)
        return {"ok": ok, "msg": "" if ok else "引擎未运行"}

    def poll(self, cursor=None):
        """cursor=None：消费式（桌面 GUI 单消费者，等价 drain 推进游标）。
        cursor=客户端已见累计行数：非消费式（Web 多标签页各持游标独立读，
        修复两标签页瓜分输出）。返回带 total 供客户端标定/检测环形缺口。"""
        ap = self.sessions.get(self.active) if self.active else None
        if ap is None:
            return {"lines": [], "total": 0, "running": False,
                    "awaiting": False, "busy": False}
        if cursor is None:
            lines = ap.drain()
            with ap.lock:
                total = ap.total
        else:
            lines, total = ap.peek(cursor)
        return {"lines": lines, "total": total,
                "running": ap.running(),
                "awaiting": ap.awaiting,
                "busy": bool(ap.busy and ap.running())}

    def stop(self):
        ap = self.sessions.get(self.active) if self.active else None
        return ap.stop() if ap else True

    # ---- 多会话共存 ----
    def create_session(self, mode="agent", approval="ask", readonly=False,
                       plan_phase="", resume_file=None):
        """新建一个会话槽位（惰性启动）；已有会话继续运行，互不干扰。"""
        with self._slock:
            self._ctr += 1
            key = f"s{self._ctr}-{int(time.time()) % 100000}"
            self.sessions[key] = None
            self.meta[key] = {"mode": mode, "approval": approval, "readonly": readonly,
                              "plan_phase": plan_phase, "resume_file": resume_file}
        self.active = key
        return key

    def switch_session(self, key):
        """切换活动会话，并返回该会话的**全部可见历史**（载入的文件转写 +
        引擎累计输出），供 UI 渲染——切换后不再是空面板。"""
        if key not in self.sessions:
            return {"ok": False, "lines": []}
        self.active = key
        ap = self.sessions[key]
        lines = list(getattr(ap, "backlog", []) or [])
        if ap:
            lines += list(ap.lines)
            ap.cursor = ap.total         # 全部已渲染，此后只增量推送（累计口径）
        return {"ok": True, "lines": lines}

    def close_session(self, key):
        ap = self.sessions.pop(key, None)
        self.meta.pop(key, None)
        if ap:
            ap.stop()
        if self.active == key:
            self.active = None
        return {"ok": True}

    def list_active(self):
        out = []
        with self._slock:
            items = list(self.sessions.items())
        for key, ap in items:
            out.append({"key": key, "title": ap.title if ap else "新会话",
                        "running": bool(ap and ap.running()),
                        "awaiting": bool(ap and ap.awaiting),
                        "mode": self.meta[key]["mode"],
                        "approval": self.meta[key]["approval"],
                        "readonly": self.meta.get(key, {}).get("readonly", False),
                        "current": key == self.active})
        return out

    def _clear_all_sessions(self):
        for key in list(self.sessions):
            ap = self.sessions.pop(key)
            self.meta.pop(key, None)
            if ap:
                ap.stop()
        self.active = None

    # ---- 会话管理 ----
    @staticmethod
    def _session_header(file) -> tuple:
        """会话文件的 (meta, 标题)。标题取首条用户任务首行（前 26 字），
        历史列表与载入后的活动会话标题共用，保证两处显示一致。"""
        meta, title = {}, ""
        try:
            with open(file, encoding="utf-8", errors="replace") as fh:
                for i, line in enumerate(fh):
                    try:
                        ev = json.loads(line)
                    except ValueError:
                        continue
                    if ev.get("type") == "meta":
                        meta = ev
                    m = ev.get("msg") or {}
                    if m.get("role") == "user" and m.get("content"):
                        first = m["content"].strip().splitlines()
                        if first and not first[0].startswith("("):
                            title = first[0][:26]
                            break
                    if i > 60:
                        break
        except Exception:
            pass
        return meta, title

    def list_sessions(self):
        """当前工作目录的历史会话（最新在前），标题取首条用户任务。"""
        d = Path(self.workdir) / config.SESSION_DIR
        out = []
        if d.exists():
            files = sorted(d.glob("session-*.jsonl"),
                           key=lambda p: p.stat().st_mtime, reverse=True)[:30]
            for f in files:
                try:
                    meta, title = self._session_header(f)
                    out.append({"file": str(f),
                                "title": title or "（无任务文本）",
                                "model": meta.get("model") or "",
                                "mtime": f.stat().st_mtime,
                                "rel": _rel_time(f.stat().st_mtime)})
                except Exception:
                    continue
        return out

    def load_session(self, file):
        """载入历史会话：显示转写内容，不立即启动引擎（用户发第一条消息时才惰性启动）。
        不再调用 create_session——点十次历史会话不会产出十个后台进程。"""
        if not Path(file).exists():
            return {"ok": False, "msg": "会话文件不存在"}
        with self._slock:
            self._ctr += 1
            key = f"s{self._ctr}-{int(time.time()) % 100000}"
            self.meta[key] = {"mode": "agent", "approval": "ask",
                              "readonly": False, "plan_phase": "",
                              "resume_file": None}
        self.active = key
        ap = AgentProcess("agent", self.workdir, env_extra=self._active_env(),
                          sandbox=self.get_sandbox())
        ap._resume_file = file
        _, title = self._session_header(file)
        ap.title = title or Path(file).stem[-14:]
        ap.backlog = self._transcript_from_file(file)
        self.sessions[key] = ap
        # 不调用 ap.start()——用户发第一条消息时 ensure() 才会惰性启动。
        # 这样点历史会话只看到转写，不会产生后台进程
        return {"ok": True, "key": key, "lines": list(ap.backlog)}

    def delete_session(self, file):
        """删除单个会话文件（当前项目内）。"""
        p = Path(file)
        if not p.is_absolute():
            p = Path(self.workdir) / p
        try:
            if p.exists() and p.suffix == ".jsonl":
                p.unlink()
        except OSError:
            return {"ok": False, "msg": "删除失败（文件可能被占用）"}
        return {"ok": True}

    def delete_sessions(self):
        """删除当前项目的全部历史会话。"""
        d = Path(self.workdir) / config.SESSION_DIR
        count = 0
        if d.exists():
            for f in d.glob("session-*.jsonl"):
                try:
                    f.unlink()
                    count += 1
                except OSError:
                    pass
        return {"ok": True, "count": count}

    @staticmethod
    def _transcript_from_file(file, cap: int = 160):
        """会话 JSONL → 完整可读转写（最新 cap 行）：用户/助手全文预览、
        每次工具调用带结果、多模态图片显示占位。"""
        lines = []
        pending = {}                         # tool_call_id -> 工具名
        limit = 3000                         # 单条消息预览的字符上限（浏览历史用）

        def emit(label, text, extra_limit=None):
            text = (text or "").strip()
            if not text:
                return
            cap_n = extra_limit or limit
            segs, total = [], 0
            for ln in text.splitlines():
                if total + len(ln) > cap_n:
                    segs.append(ln[:max(0, cap_n - total)] + " …（后续省略）")
                    break
                segs.append(ln)
                total += len(ln)
            lines.append(label + segs[0])
            lines.extend("    " + s for s in segs[1:])

        try:
            with open(file, encoding="utf-8", errors="replace") as fh:
                for raw in fh:
                    try:
                        ev = json.loads(raw)
                    except ValueError:
                        continue
                    m = ev.get("msg") or {}
                    role = m.get("role")
                    if role == "assistant" and m.get("tool_calls"):
                        for tc in m["tool_calls"]:
                            fn = tc.get("function", {}) or {}
                            fname = fn.get("name", "?")
                            pending[tc.get("id")] = fname
                            emit("[调用] ", fname + " " + str(fn.get("arguments", ""))[:100],
                                 120)
                        continue
                    c = m.get("content")
                    text = ""
                    if isinstance(c, str):
                        text = c
                    elif isinstance(c, list):     # 多模态：文本 + 图片占位
                        text = "\n".join(p.get("text", "") for p in c
                                         if isinstance(p, dict) and p.get("type") == "text")
                        n_img = sum(1 for p in c if isinstance(p, dict)
                                    and p.get("type") == "image_url")
                        if n_img:
                            text += f"\n[图片×{n_img}]"
                    if role == "user":
                        emit("[用户] ", text)
                    elif role == "assistant" and text.strip():
                        emit("[助手] ", text)
                    elif role == "tool":
                        name = pending.get(m.get("tool_call_id"), "工具")
                        body = str(m.get("content") or "").strip()
                        body = body.replace("\n", " ⏎ ") if body else "（空）"
                        emit("    └ [" + name + "] ", body, 600)
        except OSError:
            pass
        return lines[-cap:]

    def new_session(self):
        """兼容旧调用：新建一个共存会话槽位。"""
        key = self.create_session("agent", "ask")
        return {"ok": True, "key": key}

    def run_review(self):
        """GUI「审查」按钮：独立审查者（强模型+只读）复核最近改动。"""
        import review
        return review.run_review(self.workdir)

    def get_plan(self):
        """读取当前项目的计划（供界面渲染计划卡片）。"""
        try:
            import plan as PLAN
            p = PLAN.load(self.workdir)
            if not p:
                return {"plan": None}
            done, total = PLAN.progress(p)
            blocked = PLAN.blocked_steps(p)
            return {"plan": p, "done": done, "total": total,
                    "complete": PLAN.is_complete(p),
                    "blocked": bool(blocked),
                    "blocked_steps": [{"id": s.get("id"), "step": s.get("step"),
                                       "reason": s.get("reason", "")}
                                      for s in blocked],
                    "text": PLAN.render(p)}
        except Exception as e:
            return {"plan": None, "error": f"{type(e).__name__}: {e}"}

    def approve_plan(self, mode: str = "keep"):
        """批准并执行计划。mode: keep=保留上下文 / clear=清空上下文。

        原子性：先落盘 approved，再建执行会话（失败也不会出现"已发指令但没切换"）。
        """
        try:
            import plan as PLAN
            if not PLAN.load(self.workdir):
                return {"ok": False, "msg": "没有可执行的计划"}
            PLAN.approve(self.workdir)                        # ① 先落盘
            session_file = None
            if mode == "keep":                                # 复用当前会话历史
                ap0 = self.sessions.get(self.active) if self.active else None
                if ap0 is not None:
                    session_file = ap0.session_file           # 引擎打印的会话文件 → --resume
            key = self.create_session("agent", "ask", plan_phase="execute",
                                      resume_file=session_file)
            return {"ok": True, "key": key}                   # ② 新会话已就绪（惰性启动）
        except Exception as e:
            return {"ok": False, "msg": f"{type(e).__name__}: {e}"}

    def run_changes(self):
        """GUI「改动」面板：最近的文件改动（含 diff 摘要），供人工复核
        ——防 reward-hacking 的可见性入口（配合测试运行摘要警示）。

        日志由引擎写在**项目目录**（引擎 cwd=项目根），因此这里必须与
        workdir 拼接；直接用相对路径会读到 GUI 自身目录（dist/logs）而永远是空。
        """
        f = Path(self.workdir) / config.LOG_DIR / "steps.jsonl"
        out = []
        if f.exists():
            for line in f.read_text(encoding="utf-8").splitlines()[-500:]:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if rec.get("kind") == "edit" and rec.get("path"):
                    out.append({"path": rec["path"], "agent": rec.get("agent", ""),
                                "diff": (rec.get("diff") or "")[:800]})
        return out[-50:]

    def run_changes_summary(self):
        """按文件聚合的改动清单（面板首屏）。"""
        seen, order = {}, []
        for e in self.run_changes():
            if e["path"] not in seen:
                seen[e["path"]] = e
                order.append(e["path"])
        return [{"path": p, "agent": seen[p]["agent"]} for p in order]

    # ---- 回滚（撤销工具改动）----
    def list_snapshots(self, limit=40):
        """回滚面板数据：最近 N 个快照（时间/文件）。"""
        try:
            import snapshot
            rows = snapshot.list_snapshots(self.workdir, limit)
            total = snapshot.count(self.workdir)
            return {"snapshots": rows, "total": total}
        except Exception:
            return {"snapshots": [], "total": 0}

    def restore_snapshot(self, n=1):
        """撤销最近 n 次工具写/改（LIFO），不重载引擎。"""
        try:
            import snapshot
            result = snapshot.restore(self.workdir, n)
            return {"ok": True, "lines": result}
        except Exception as e:
            return {"ok": False, "msg": f"{type(e).__name__}: {e}"}

    def run_timeline(self):
        """GUI「轨迹」面板：按时间展开每轮模型调用与工具调用（耗时条 + token）。

        数据来自 steps.jsonl：turn 事件由引擎每轮记录（耗时/输入输出/缓存命中），
        tool 事件原本就有耗时与成败——两者拼起来才能回答"时间花在哪、哪步重试"。"""
        def _iv(v):
            try:
                return int(v or 0)
            except (TypeError, ValueError):
                return 0

        f = Path(self.workdir) / config.LOG_DIR / "steps.jsonl"
        rows = []
        if f.exists():
            try:
                lines = f.read_text(encoding="utf-8").splitlines()[-800:]
            except OSError:
                lines = []
            for line in lines:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                kind = rec.get("kind")
                if kind == "turn":
                    rows.append({"kind": "turn", "time": rec.get("time", ""),
                                 "agent": rec.get("agent", ""),
                                 "run_id": rec.get("run_id", ""),
                                 "ms": _iv(rec.get("ms")),
                                 "tokens_in": _iv(rec.get("prompt_tokens")),
                                 "tokens_out": _iv(rec.get("completion_tokens")),
                                 "cached": _iv(rec.get("cached_tokens")),
                                 "tools": _iv(rec.get("tool_calls"))})
                elif kind == "tool":
                    rows.append({"kind": "tool", "time": rec.get("time", ""),
                                 "agent": rec.get("agent", ""),
                                 "run_id": rec.get("run_id", ""),
                                 "tool": rec.get("tool", ""),
                                 "ms": _iv(rec.get("ms")),
                                 "ok": bool(rec.get("ok")),
                                 "chars": _iv(rec.get("out_chars"))})
                elif kind == "plan_blocked":
                    rows.append({"kind": "blocked", "time": rec.get("time", ""),
                                 "agent": rec.get("agent", ""),
                                 "run_id": rec.get("run_id", ""), "ms": 0,
                                 "step": _iv(rec.get("step")),
                                 "reason": rec.get("reason", "")})
                elif kind == "run_end":
                    rows.append({"kind": "run_end", "time": rec.get("time", ""),
                                 "agent": rec.get("agent", ""),
                                 "run_id": rec.get("run_id", ""),
                                 "ms": _iv(rec.get("wall_ms")),
                                 "tokens_in": _iv(rec.get("tokens_in")),
                                 "tokens_out": _iv(rec.get("tokens_out")),
                                 "status": rec.get("status", ""),
                                 "turns": _iv(rec.get("turns"))})
        return rows[-200:]

    def list_services(self):
        """后台服务面板：读引擎写的 .jm/services.json（只读展示，清理靠引擎 Job）。

        engine_pid 与当前活动引擎不一致 → 记录来自已退出/崩溃的旧引擎（可能失效）。"""
        f = Path(self.workdir) / ".jm" / "services.json"
        ap = self.sessions.get(self.active) if self.active else None
        live_pid = ap.proc.pid if (ap and ap.proc and ap.proc.poll() is None) else None
        if not f.exists():
            return {"services": [], "running": bool(live_pid), "stale": False}
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"services": [], "running": bool(live_pid), "stale": True}
        services = data.get("services") or []
        stale = bool(services) and (live_pid is None
                                    or data.get("engine_pid") != live_pid)
        return {"services": services, "running": bool(live_pid), "stale": stale}

    # ---- 版本与更新 ----
    def version(self):
        return config.VERSION

    @staticmethod
    def _github_token():
        """私有仓库需要凭据：从本机 git 凭据管理器取（禁用交互，防弹窗）。"""
        try:
            env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}
            kwargs = {"input": "protocol=https\nhost=github.com\n",
                       "capture_output": True, "text": True, "timeout": 10, "env": env}
            if sys.platform == "win32":
                kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            out = subprocess.run(["git", "credential", "fill"], **kwargs)
            for line in out.stdout.splitlines():
                if line.startswith("password="):
                    return line.split("=", 1)[1]
        except Exception:
            pass
        return None

    def check_update(self):
        import urllib.request
        url = "https://api.github.com/repos/zzq-p/jm/releases/latest"
        last = "unknown"
        token = None                                  # 凭据惰性获取：匿名成功就不跑 git
        for attempt in range(2):
            try:
                headers = {"User-Agent": "jm", "Accept": "application/vnd.github+json"}
                if token:
                    headers["Authorization"] = f"token {token}"
                req = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(req, timeout=10) as r:
                    rel = json.load(r)
                tag = (rel.get("tag_name") or "").lstrip("v")
                if not tag:
                    return {"status": "none", "msg": "尚无发布版本（首个 Release 待发布）"}
                # 版本号比较：取数字段（v0.3.0-beta 也能正确解析），只提示真正的新版本
                cur = tuple(int(x) for x in re.findall(r"\d+", config.VERSION)[:3])
                nums = re.findall(r"\d+", tag)[:3]
                rmt = tuple(int(x) for x in nums) if nums else None
                if rmt is None or rmt <= cur:
                    return {"status": "latest", "msg": f"已是最新版本 v{config.VERSION}"}
                return {"status": "update",
                        "msg": f"发现新版本 v{tag}（当前 v{config.VERSION}）",
                        "url": rel.get("html_url", "")}
            except Exception as e:
                last = f"{type(e).__name__}: {getattr(e, 'code', '')}".strip(": ")
                if attempt == 0:
                    token = self._github_token()      # 匿名失败 → 本机凭据（私有仓库）
        return {"status": "error",
                "msg": f"检查更新失败（{last}）；私有仓库需本机已登录 GitHub"}


from app_html import HTML   # 桌面页面见 app_html.py(体积大,独立维护)


def run_window():
    import webview
    api = Api()
    webview.create_window(f"jm · 编码智能体 v{config.VERSION}", html=HTML,
                          js_api=api, width=1100, height=780, min_size=(820, 560),
                          easy_drag=False)
    if os.environ.get("PI_AUTOCLOSE"):            # 烟雾测试：几秒后自动关窗
        import threading

        def _close():
            try:
                webview.windows[0].destroy()
            except Exception:
                pass
        threading.Timer(float(os.environ["PI_AUTOCLOSE"]), _close).start()
    webview.start()


def main():
    # PyInstaller windowed bootloader 会剥离 PYTHON* 环境变量，标准流退回 GBK——
    # 三个流（含 stdin，GUI 管道输入的读取方）都必须强制 UTF-8（均有取证）
    config.force_utf8_stdio()
    argv = sys.argv[1:]
    if "--jm-cli" in argv or "--pi-cli" in argv:                        # 打包版子进程入口
        argv = [a for a in argv if a not in ("--jm-cli", "--pi-cli")]
        mode = argv[0] if argv and argv[0] in ("agent", "team") else "agent"
        sys.argv = [f"{mode}.py"] + argv[1:]
        if mode == "team":
            import team
            team.main()
        else:
            import agent
            agent.main()
        return
    run_window()


if __name__ == "__main__":
    main()
