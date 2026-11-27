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
            # 容器内的引擎参数（--plan/--read-only/--resume 等）必须透传
            argv = SB.build_run_command(self.cwd, "agent", env_file,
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
        否则引擎会把 "y" 当成新任务文本而不是审批答案。"""
        ap = self.sessions.get(self.active) if self.active else None
        if ap is None:
            return {"ok": False, "msg": "引擎未启动"}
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


HTML = r"""<!DOCTYPE html>
<html lang="zh"><head><meta charset="utf-8">
<style>
  :root { --bg:#f6f7f9; --panel:#ffffff; --side:#f0f1f4; --line:#e4e7ea; --fg:#24292f;
          --dim:#8b949e; --acc:#2f6fed; --warn:#b45309; --ok:#1a7f37; --hover:#e8eaee;
          --sel:#dfe7f8; }
  * { box-sizing:border-box; margin:0; }
  body { background:var(--bg); color:var(--fg);
         font-family:"Segoe UI","Microsoft YaHei",sans-serif; height:100vh;
         display:flex; flex-direction:column; }
  header { display:flex; align-items:center; gap:10px; padding:9px 14px;
           background:var(--panel); border-bottom:1px solid var(--line); }
  header b { font-size:14.5px; } .v { color:var(--dim); font-size:12px; }
  select,button { background:#fff; color:var(--fg); border:1px solid var(--line);
                  border-radius:6px; padding:5px 11px; cursor:pointer; font-size:13px; }
  button:hover { border-color:var(--acc); color:var(--acc); }
  #main { flex:1; display:flex; overflow:hidden; }
  #side { width:235px; background:var(--side); border-right:1px solid var(--line);
          display:flex; flex-direction:column; }
  #side .hd { display:flex; align-items:center; justify-content:space-between;
              padding:10px 12px 6px; font-size:12.5px; color:var(--dim); }
  #side .hd button { padding:2px 9px; font-size:12px; }
  #proj { flex:1; overflow-y:auto; }
  .a-item { display:flex; align-items:center; gap:6px; padding:6px 10px; cursor:pointer;
            font-size:12.5px; border-left:3px solid transparent; }
  .a-item:hover { background:var(--hover); }
  .a-item.cur { background:var(--sel); border-left-color:var(--acc); }
  .a-item .dot { color:var(--dim); flex:none; }
  .a-item .dot.run { color:var(--ok); }
  .a-item .dot.wait { color:var(--warn); }
  .a-item .tt { flex:1; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
  .a-item .cx { color:var(--dim); font-size:11px; padding:0 2px; }
  .a-item .cx:hover { color:#cf222e; }
  .p-item { display:flex; align-items:center; gap:6px; padding:7px 10px 7px 8px;
            cursor:pointer; font-size:13px; user-select:none; }
  .p-item:hover { background:var(--hover); }
  .p-item.sel { background:var(--sel); }
  .p-item .tw { width:12px; color:var(--dim); font-size:10px; flex:none; }
  .p-item .ic { flex:none; }
  .p-item .pn { flex:1; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
  .p-item .cnt { color:var(--dim); font-size:11px; flex:none; }
  .p-item .rm { display:none; color:var(--dim); font-size:11px; padding:0 3px; }
  .p-item:hover .rm { display:inline; }
  .p-item .rm:hover { color:#cf222e; }
  .s-item { display:flex; align-items:center; justify-content:space-between; gap:6px;
            padding:6px 10px 6px 30px; cursor:pointer; font-size:12.5px;
            color:#3a4350; }
  .s-item:hover { background:var(--hover); }
  .s-item .t { flex:1; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
  .s-item .r { color:var(--dim); font-size:11px; flex:none; }
  .more { padding:6px 30px; font-size:12px; color:var(--acc); cursor:pointer; }
  .more:hover { text-decoration:underline; }
  #empty { padding:14px 12px; font-size:12px; color:var(--dim); line-height:1.7; }
  #chat { flex:1; display:flex; flex-direction:column; overflow:hidden; }
  #jump { display:none; position:absolute; left:12px; bottom:12px; z-index:5;
          align-items:center; gap:6px; background:var(--panel); color:var(--acc);
          border:1px solid var(--acc); border-radius:16px; padding:5px 12px;
          font-size:12px; cursor:pointer; box-shadow:0 2px 8px rgba(0,0,0,.15); }
  #jump:hover { background:var(--sel); }
  #jump .dotp { width:8px; height:8px; border-radius:50%; background:var(--acc); }
  #activity { color:var(--acc); font-size:12px; min-width:120px;
              font-variant-numeric:tabular-nums; }
  #thinkbox { display:none; background:#fbfbfc; border-top:1px solid var(--line);
              padding:6px 14px; font:11.5px/1.6 Consolas,monospace; color:var(--dim);
              max-height:140px; overflow-y:auto; white-space:pre-wrap; }
  #thinkbox .tlabel { color:var(--acc); font-weight:600; }
  #planbox { display:none; background:var(--panel); border-bottom:1px solid var(--line);
             padding:8px 14px; font-size:12.5px; max-height:180px; overflow-y:auto; }
  #planbox .plan-head { display:flex; align-items:center; justify-content:space-between;
                        gap:8px; font-weight:600; margin-bottom:4px; color:var(--fg); }
  #planbox .plan-close { padding:1px 8px; font-size:11.5px; flex:none; }
  #planbox .plan-step { padding:1px 0; color:var(--dim); }
  #planbox .plan-step.in_progress { color:var(--acc); font-weight:600; }
  #planbox .plan-step.completed { color:var(--ok); }
  #planbox .plan-step.blocked { color:#cf222e; font-weight:600; }
  #planbox .plan-note { color:#cf222e; margin-top:4px; }
  #planbox .plan-actions { display:flex; gap:8px; margin-top:8px; }
  #planbox .plan-actions button { border-color:var(--acc); color:var(--acc); }
  #log { flex:1; overflow-y:auto; padding:14px 16px; font:12.5px/1.7 Consolas,monospace;
         white-space:pre-wrap; word-break:break-all; background:var(--bg);
         user-select:text; -webkit-user-select:text; cursor:text; }
  #input, .s-item .t, .prov .nm { user-select:text; -webkit-user-select:text; }
  #log .in { color:var(--acc); } #log .err { color:var(--warn); }
  #log .stream { color:var(--fg); }
  /* 迷你 markdown 渲染（流式结束后生效）：全部 DOM API 构建，无 innerHTML */
  #log .md-code { background:#f6f8fa; border:1px solid #e1e4e8; border-radius:6px;
                  padding:8px 10px; margin:6px 0; font-family:ui-monospace,Consolas,monospace;
                  font-size:12.5px; white-space:pre-wrap; word-break:break-all; overflow-x:auto; }
  #log .md-code .mcl { color:#657185; font-size:11px; }
  #log code.md-inline { background:#eef0f3; padding:1px 5px; border-radius:4px;
                        font-family:ui-monospace,Consolas,monospace; font-size:.92em; }
  #log .md-h { font-weight:600; margin:8px 0 2px; }
  #log .md-li { margin-left:14px; }
  #log .t-call { color:#7c5cff; }
  #log .t-result { color:var(--dim); }
  #log .edit-line { color:var(--dim); font-size:12px; padding:1px 0; }
  #log .edit-line .ef { color:var(--fg); font-weight:600; }
  #log .edit-line .ea { color:var(--ok); font-weight:600; }
  #log .edit-line .ed { color:#cf222e; font-weight:600; }
  #log .t-user { color:var(--acc); font-weight:600; }
  #log .t-assist { color:var(--fg); }
  #log .t-done { color:var(--ok); text-align:center; font-size:12px; padding:6px 0; }
  #log .toolcall { margin:1px 0; }
  #log .toolcall summary { color:var(--dim); cursor:pointer; list-style:none;
                           font-size:12px; padding:1px 0; }
  #log .toolcall summary::-webkit-details-marker { display:none; }
  #log .toolcall summary::before { content:'▸ '; }
  #log .toolcall[open] summary::before { content:'▾ '; }
  #log .toolcall summary:hover { color:var(--acc); }
  #log .toolcall pre { margin:4px 0 4px 14px; padding:8px 10px;
                       background:#fff; border:1px solid var(--line);
                       border-radius:6px; font:11.5px/1.55 Consolas,monospace;
                       white-space:pre-wrap; word-break:break-all;
                       max-height:320px; overflow-y:auto; }
  #log .stream::after { content:'▍'; color:var(--acc); animation:piblink 1s steps(1) infinite; }
  #log .stream.stream-md::after { content:none; }   /* 已渲染成 markdown：光标退场 */
  @keyframes piblink { 50% { opacity:0; } }
  #bar { display:flex; flex-direction:column; align-items:stretch; gap:2px;
         margin:10px 14px 12px; position:relative;
         background:var(--panel); border:1px solid var(--line); border-radius:12px;
         padding:4px 10px 8px; }
  #bar:focus-within { border-color:var(--acc); }
  #input { flex:1; background:transparent; color:var(--fg); border:none; outline:none;
           padding:9px 4px 5px; font-size:13.5px; resize:none; height:46px; }
  #toolbar { display:flex; align-items:center; gap:4px; }
  #toolbar .spacer { flex:1; }
  #toolbar button { background:transparent; border:none; color:var(--dim);
                    padding:4px 7px; font-size:12.5px; border-radius:6px; cursor:pointer; }
  #toolbar button:hover { background:var(--hover); color:var(--acc); }
  #amode { background:transparent; border:none; color:var(--acc); font-weight:600;
           font-size:12.5px; padding:4px 2px; cursor:pointer; max-width:150px; }
  #status { font-size:12px; color:var(--dim); }
  #status.run { color:var(--ok); animation: pulse-dot 1.2s ease-in-out infinite; }
  @keyframes pulse-dot { 0%,100%{opacity:1} 50%{opacity:0.25} }
  #modelTag { color:var(--dim); font-size:12.5px; cursor:pointer; user-select:none;
              max-width:240px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
  #modelTag b { color:var(--fg); font-weight:600; }
  #modelTag:hover b { color:var(--acc); }
  #modelMenu { position:absolute; bottom:calc(100% + 8px); right:14px; width:360px;
               max-height:340px; overflow-y:auto; background:var(--panel);
               border:1px solid var(--line); border-radius:10px; z-index:60;
               box-shadow:0 6px 24px rgba(15,20,26,.18); padding:6px; display:none; }
  #modelMenu .mm-head { font-size:12px; color:var(--dim); padding:4px 8px 6px; }
  #modelMenu .mm-item { display:flex; align-items:center; gap:8px; padding:7px 8px;
                        border-radius:7px; cursor:pointer; font-size:13px; }
  #modelMenu .mm-item:hover { background:var(--hover); }
  #modelMenu .mm-item.act { background:var(--sel); }
  #modelMenu .mm-item .mt { flex:1; overflow:hidden; text-overflow:ellipsis;
                            white-space:nowrap; }
  #modelMenu .mm-item .mt b { font-weight:600; }
  #modelMenu .mm-item .ms { color:var(--dim); font-size:11.5px; flex:none; }
  #modelMenu .mm-sep { border-top:1px solid var(--line); margin:5px 0; }
  #modelMenu .mm-item.mg { color:var(--dim); font-size:12.5px; }
  #go { width:30px; height:30px; border-radius:9px; background:var(--fg); color:var(--panel);
        border:none; font-size:13px; cursor:pointer; flex:none; line-height:1; }
  #go:hover { background:var(--acc); color:#fff; }
  #go.stop { background:#cf222e; color:#fff; }
  #go.stop:hover { background:#a40e26; }
  #imgs { padding:0 14px 6px; display:none; }
  #imgs .imgw { position:relative; display:inline-block; margin-right:8px; }
  #imgs img { width:56px; height:56px; object-fit:cover; border-radius:6px;
              border:1px solid var(--line); }
  #imgs .x { position:absolute; top:-6px; right:-6px; background:#cf222e; color:#fff;
             border-radius:50%; width:16px; height:16px; font-size:10px; line-height:16px;
             text-align:center; cursor:pointer; }
  #approve { display:none; gap:8px; padding:9px 14px; background:#fdf3e0;
             border-top:1px solid #ecd9b0; align-items:center; }
  #approve span { color:var(--warn); font-size:13px; flex:1; }
  #approve button.y { border-color:var(--ok); color:var(--ok); }
  #approve button.n { border-color:#cf222e; color:#cf222e; }
  #modal { display:none; position:fixed; inset:0; background:rgba(15,20,26,.45);
           z-index:50; align-items:center; justify-content:center; }
  #modal .card { background:var(--panel); border:1px solid var(--line); border-radius:10px;
                 width:560px; max-height:80vh; overflow-y:auto; padding:16px 18px; }
  #modal h3 { font-size:15px; margin-bottom:10px; }
  #modal .hint { color:var(--dim); font-size:12px; margin-bottom:10px; line-height:1.6; }
  .prov { display:flex; align-items:center; gap:8px; padding:9px 12px;
          border:1px solid var(--line); border-radius:8px; margin-bottom:8px; }
  .prov.act { border-color:var(--acc); }
  .prov .nm { flex:1; font-size:13.5px; }
  .prov .nm small { display:block; color:var(--dim); font-size:11px; margin-top:2px; }
  .prov .badge { color:var(--acc); font-size:11px; border:1px solid var(--acc);
                 border-radius:4px; padding:1px 6px; flex:none; }
  .prov button { padding:3px 9px; font-size:12px; }
  .prov .use { border-color:var(--acc); color:var(--acc); }
  .prov .del { border-color:#cf222e; color:#cf222e; }
  #form { display:none; border-top:1px solid var(--line); margin-top:10px;
          padding-top:10px; }
  #form label { display:block; font-size:12px; color:var(--dim); margin:8px 0 3px; }
  #form input { width:100%; box-sizing:border-box; border:1px solid var(--line);
                border-radius:6px; padding:7px 10px; font-size:13px; background:#fff; }
  #form input:focus { outline:none; border-color:var(--acc); }
  #form .row { display:flex; gap:8px; margin-top:12px; justify-content:flex-end; }
  #form .err { color:#cf222e; font-size:12px; margin-top:6px; display:none; }
  #form .err.ok { color:var(--ok); }
  #f_sugs { border:1px solid var(--acc); border-radius:6px; margin-top:4px;
            max-height:150px; overflow-y:auto; background:#fff; }
  #f_sugs .sug { padding:6px 10px; font-size:13px; cursor:pointer; }
  #f_sugs .sug:hover { background:var(--sel); color:var(--acc); }
  .closebtn { padding:4px 12px; font-size:12.5px; border-color:var(--line); }
  #dlg { display:none; position:fixed; inset:0; background:rgba(15,20,26,.45);
         z-index:120; align-items:center; justify-content:center; }
  #dlg .card { background:var(--panel); border:1px solid var(--line); border-radius:10px;
               width:min(440px, 86vw); padding:16px 18px; }
  #dlg h3 { font-size:15px; margin-bottom:10px; }
  #dlgMsg { font-size:13px; line-height:1.6; color:var(--fg); white-space:pre-wrap;
            word-break:break-all; max-height:260px; overflow-y:auto; }
  #dlgInput { width:100%; box-sizing:border-box; border:1px solid var(--line);
              border-radius:6px; padding:7px 10px; font-size:13px; background:#fff;
              margin-top:12px; display:none; }
  #dlgInput:focus { outline:none; border-color:var(--acc); }
  #dlg .row { display:flex; gap:8px; margin-top:14px; justify-content:flex-end; }
  .closebtn:hover { border-color:#cf222e; color:#cf222e; }
  #chgs { display:none; position:fixed; inset:0; background:rgba(15,20,26,.45);
          z-index:50; align-items:center; justify-content:center; }
  #chgs .card { background:var(--panel); border:1px solid var(--line); border-radius:10px;
                width:620px; max-height:80vh; overflow-y:auto; padding:16px 18px; }
  .chg { border:1px solid var(--line); border-radius:8px; padding:8px 10px;
         margin-bottom:8px; font-size:12px; }
  .chg .ph { display:flex; justify-content:space-between; color:var(--fg); }
  .chg .ph small { color:var(--dim); }
  .chg pre.diff { padding:4px 0; }
  .chg .d-add { background:#e6ffec; color:#116329; }
  .chg .d-del { background:#ffebe9; color:#a40e26; }
  .chg .d-hunk { background:#f1f3f5; color:#57606a; }
  .chg .d-file { color:var(--dim); }
  .chg pre { margin:6px 0 0; background:var(--bg); padding:6px 8px; border-radius:6px;
             font:11px/1.5 Consolas,monospace; white-space:pre-wrap; word-break:break-all;
             max-height:160px; overflow-y:auto; }
  #tl { display:none; position:fixed; inset:0; background:rgba(15,20,26,.45);
        z-index:50; align-items:center; justify-content:center; }
  #tl .card { background:var(--panel); border:1px solid var(--line); border-radius:10px;
              width:720px; max-height:82vh; overflow-y:auto; padding:16px 18px; }
  .tl-sum { display:flex; gap:16px; flex-wrap:wrap; color:var(--dim); font-size:12px;
            margin-bottom:10px; }
  .tl-sum b { color:var(--fg); }
  .tl-row { display:flex; align-items:center; gap:8px; font-size:11.5px;
            padding:2px 0; font-family:Consolas,monospace; }
  .tl-row .tm { color:var(--dim); flex:none; width:52px; }
  .tl-row .lb { flex:none; width:210px; overflow:hidden; text-overflow:ellipsis;
                white-space:nowrap; color:var(--fg); }
  .tl-row .barwrap { flex:1; height:9px; background:var(--bg); border-radius:4px;
                     overflow:hidden; min-width:60px; }
  .tl-row .bar { height:100%; border-radius:4px; background:var(--acc); }
  .tl-row.tool .bar { background:#8a94a6; }
  .tl-row.tool.bad .bar { background:#cf222e; }
  .tl-row.blocked .bar { background:#cf222e; }
  .tl-row .ms { color:var(--dim); flex:none; width:70px; text-align:right; }
  .tl-row .tk { color:var(--dim); flex:none; width:150px; text-align:right; }
  .tl-row.bad .lb { color:#cf222e; }
  .tl-row.end { border-top:1px dashed var(--line); margin-top:6px; padding-top:6px;
                color:var(--dim); font-family:inherit; }
  #tlsvc { border:1px solid var(--line); border-radius:8px; padding:6px 8px;
           margin-bottom:8px; font-size:11.5px; }
  #tlsvc .svc-h { color:var(--fg); font-weight:600; margin-bottom:4px; }
  #tlsvc .svc { color:var(--dim); font-family:Consolas,monospace; padding:1px 0;
                white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  #tlsvc .svc b { color:var(--acc); font-weight:600; }
  #undo { display:none; position:fixed; inset:0; background:rgba(15,20,26,.45);
          z-index:50; align-items:center; justify-content:center; }
  #undo .card { background:var(--panel); border:1px solid var(--line); border-radius:10px;
                width:600px; max-height:80vh; overflow-y:auto; padding:16px 18px; }
  #undo .snap { display:flex; align-items:center; gap:8px; padding:6px 8px;
                border:1px solid var(--line); border-radius:6px; margin-bottom:6px;
                font-size:12px; font-family:Consolas,monospace; }
  #undo .snap .s-tm { color:var(--dim); flex:none; width:100px; }
  #undo .snap .s-p { color:var(--fg); flex:1; overflow:hidden; text-overflow:ellipsis;
                      white-space:nowrap; }
  #undo .snap .s-kind { color:var(--dim); flex:none; }
  #undo .snap:hover { background:var(--hover); }
</style></head><body>
<header>
  <b>jm · 编码智能体</b><span class="v" id="ver"></span>
  <select id="mode"><option value="agent">单智能体</option><option value="team">团队</option></select>
  <button onclick="checkUpdate()">检查更新</button>
</header>
<div id="main">
  <div id="side">
    <div class="hd"><span>工作区</span><button onclick="pick()">＋ 打开项目</button></div>
    <div class="hd" style="border-top:1px solid var(--line); margin-top:2px;"><span>进行中的会话</span>
      <button onclick="newSess()">＋ 新会话</button></div>
    <div id="active"></div>
    <div class="hd"><span>历史会话</span></div>
    <div id="proj">
      <div id="empty">点击「＋ 打开项目」添加你的项目文件夹；<br><br>
        每个项目有自己的会话历史，点击会话即可带着上下文继续。</div>
    </div>
    <div style="padding:8px 10px; border-top:1px solid var(--line);">
      <button style="width:100%;" onclick="openSettings()">⚙ 设置（模型提供商）</button>
    </div>
  </div>
  <div id="chat">
    <div id="planbox"></div>
    <div style="position:relative; flex:1; display:flex; overflow:hidden;">
    <div id="log"></div>
    <div id="jump" onclick="jumpToLast()" title="回到我上一条消息">
      <span class="dotp"></span>上一条消息
    </div>
  </div>
    <div id="thinkbox"></div>
    <div id="approve"><span id="approveMsg">⚠ 引擎在等待操作审批（危险命令 / 测试文件 / 依赖变更）</span>
      <button class="y" onclick="answer('y')">批准</button>
      <button class="n" onclick="answer('n')">拒绝</button></div>
    <div id="imgs"></div>
  <div id="bar">
    <textarea id="input" placeholder="输入任务，Enter 发送（Shift+Enter 换行）；运行中输入将排队为后续修改…"></textarea>
    <div id="toolbar">
      <button id="plus" onclick="document.getElementById('imgfile').click()"
              title="附加图片（≤4MB，最多4张）">＋</button>
      <select id="amode" title="会话权限模式（对新会话生效）">
        <option value="ask">🛡 工作区内修改</option>
        <option value="readonly">👁 仅可查看</option>
        <option value="plan">📋 计划（先出计划）</option>
        <option value="yolo">🛡 完全权限</option>
      </select>
      <button onclick="reviewChanges()" title="独立审查者复核最近改动（约1-2分钟）">审查</button>
      <button onclick="showChanges()" title="查看文件改动（人工复核）">改动</button>
      <button onclick="showTimeline()" title="执行轨迹：每轮模型/工具调用的耗时与 token">轨迹</button>
      <button onclick="rewindChat()" title="回退对话：撤销最近的 N 个任务对话（不改动文件，区别于「回滚」）">回退对话</button>
      <button onclick="showUndo()" title="回滚：撤销工具的文件改动（LIFO 快照）">回滚</button>
      <button onclick="copyLog()" title="复制全部输出">复制</button>
      <span class="spacer"></span>
      <span id="status">空闲</span>
      <span id="activity"></span>
      <span id="modelTag" onclick="toggleModelMenu()" title="点击切换模型">…</span>
      <div id="modelMenu"></div>
      <input type="file" id="imgfile" accept="image/*" multiple style="display:none">
      <button id="go" onclick="goOrStop()" title="发送">➤</button>
    </div>
  </div>
  </div>
</div>
<div id="undo">
  <div class="card">
    <div style="display:flex; align-items:center; justify-content:space-between;">
      <h3>回滚（撤销工具改动，LIFO 快照）</h3>
      <button class="closebtn" onclick="closeUndo()" title="关闭（Esc）">✕ 关闭</button>
    </div>
    <div class="hint">每次写/改文件前自动快照。选择一行回滚到该状态之前；多选则从最早到最新逐条撤销。</div>
    <div style="margin-bottom:8px;">
      <button onclick="undoSnap(1)" style="border-color:var(--acc);color:var(--acc);">撤销最近 1 次</button>
      <button onclick="undoSnap(3)" style="border-color:#cf222e;color:#cf222e;">撤销最近 3 次</button>
      <button onclick="undoSnap(5)">撤销最近 5 次</button>
    </div>
    <div id="snlist"></div>
  </div>
</div>
<div id="chgs">
  <div class="card">
    <div style="display:flex; align-items:center; justify-content:space-between;">
      <h3>工作区内修改（人工复核）</h3>
      <button class="closebtn" onclick="closeChanges()" title="关闭（Esc）">✕ 关闭</button>
    </div>
    <div class="hint">列出手动复核所需的最近改动。回滚用 <b>python agent.py --undo</b>。</div>
    <div id="chglist"></div>
  </div>
</div>
<div id="tl">
  <div class="card">
    <div style="display:flex; align-items:center; justify-content:space-between;">
      <h3>执行轨迹（最近一次任务的逐轮耗时与 token）</h3>
      <button class="closebtn" onclick="closeTimeline()" title="关闭（Esc）">✕ 关闭</button>
    </div>
    <div class="hint">蓝色=模型调用，灰色=工具调用，红色=失败/阻塞。条形长度按耗时等比缩放；输入 token 含整段上下文，缓存命中越多越省。</div>
    <div id="tlsvc"></div>
    <div id="tlsum" class="tl-sum"></div>
    <div id="tllist"></div>
  </div>
</div>
<div id="modal">
  <div class="card">
    <div style="display:flex; align-items:center; justify-content:space-between;">
      <h3>设置 · 模型提供商</h3>
      <button class="closebtn" onclick="closeSettings()" title="关闭（Esc）">✕ 关闭</button>
    </div>
    <div class="hint">填入各提供商的 BASE_URL / API_KEY / 模型即可使用；点亮「使用中」的提供商对<b>新启动的会话</b>生效（运行中的会话不受影响）。配置保存在本程序同目录的 settings.json。</div>
    <div id="provs"></div>
    <div class="prov" style="margin-top:6px;">
      <span class="nm" style="flex:1;">沙箱模式（Docker 容器内运行引擎）
        <small id="sbHint">隔离宿主机文件与 Docker：模型只能操作所选项目目录</small>
      </span>
      <button id="sbBtn" onclick="toggleSandbox()">检查中…</button>
    </div>
    <button style="width:100%; border-style:dashed;" onclick="showForm(-1)">＋ 添加模型提供商</button>
    <div id="form">
      <input type="hidden" id="f_index">
      <label>名称（自定义，如 DeepSeek / GLM / 千问）</label>
      <input id="f_name" placeholder="DeepSeek">
      <label>BASE_URL</label>
      <input id="f_url" placeholder="https://api.deepseek.com">
      <label>API_KEY</label>
      <input id="f_key" type="password" placeholder="sk-...">
      <label>模型（可点「获取模型」下拉选择，也可手动输入）</label>
      <div style="display:flex; gap:6px;">
        <input id="f_model" list="f_models_list" placeholder="deepseek-chat" style="flex:1;">
        <button onclick="fetchModels()" style="flex:none;">获取模型</button>
      </div>
      <div id="f_sugs" style="display:none;"></div>
      <datalist id="f_models_list"></datalist>
      <label>规划模型（可选，留空则与模型一致）</label>
      <input id="f_planner" list="f_models_list2" placeholder="例: deepseek-reasoner">
      <datalist id="f_models_list2"></datalist>
      <label>推理强度（可选，支持 o1/o3/deepseek-reasoner）</label>
      <select id="f_reasoning" style="width:100%; box-sizing:border-box; border:1px solid var(--line);
        border-radius:6px; padding:7px 10px; font-size:13px; background:#fff;">
        <option value="">不设置（默认）</option>
        <option value="low">low（快速）</option>
        <option value="medium">medium（均衡）</option>
        <option value="high">high（深度推理）</option>
      </select>
      <div class="err" id="f_err"></div>
      <div class="row">
        <button onclick="hideForm()">取消</button>
        <button style="border-color:var(--acc); color:var(--acc);" onclick="saveProv()">保存</button>
      </div>
    </div>
  </div>
</div>
<div id="dlg">
  <div class="card">
    <h3 id="dlgTitle">确认</h3>
    <div id="dlgMsg"></div>
    <input id="dlgInput" type="text">
    <div class="row">
      <button id="dlgCancel">取消</button>
      <button id="dlgOk" style="border-color:var(--acc); color:var(--acc);">确定</button>
    </div>
  </div>
</div>
<script>
window.__jsErrors = [];
window.onerror = function(msg, src, line){
  var t = msg + ' @' + String(src || '').split('/').pop() + ':' + line;
  window.__jsErrors.push(t);
  try { add(['[界面脚本错误] ' + t]); } catch(_) {}
  return true;
};
window.addEventListener('unhandledrejection', function(ev){
  var m = (ev.reason && ev.reason.message) ? ev.reason.message : String(ev.reason);
  window.__jsErrors.push(m);
  try { add(['[界面调用失败] ' + m]); } catch(_) {}
});
</script>
<script>
let awaiting = false;
let stick = true;
let projects = [], selected = null;
let expanded = new Set(), showAll = new Set();
const PREVIEW = 5;
const log = document.getElementById('log');
log.addEventListener('scroll', function(){
  stick = log.scrollHeight - log.scrollTop - log.clientHeight < 40;
  if(stick) unseenAssistant = false;
  refreshJump();
});
function refreshJump(){
  const j = document.getElementById('jump');
  j.style.display = (!stick && (lastUserEl || unseenAssistant)) ? 'flex' : 'none';
  j.title = unseenAssistant ? '有新输出，点击跳到最新' : '回到我上一条消息';
  if(j.lastChild) j.lastChild.nodeValue = unseenAssistant ? '有新输出，点击查看' : '上一条消息';
}
function jumpToLast(){
  if(unseenAssistant){
    unseenAssistant = false;
    stick = true;
    log.scrollTop = log.scrollHeight;
    refreshJump();
    return;
  }
  stick = false;
  if(lastUserEl) lastUserEl.scrollIntoView({block: 'start'});
  refreshJump();
}
let lastUserEl = null;
let unseenAssistant = false;                     // 新输出到达但用户没在底部
let doneAt = 0;                                  // 最近一次"本轮完成"时间（状态栏提示）
let streamEl = null;                             // 当前流式增量块（打字机）
const DELTA = '@@PI-DELTA@@';
const TOOL = '@@PI-TOOL@@';
const STATUS = '@@PI-STATUS@@';
const THINK = '@@PI-THINK@@';
const EDIT = '@@PI-EDIT@@';
let pendingDiff = null;                           // 最近收到的 diff（待审批时渲染）
function showDiffCard(data, container){
  const card = document.createElement('div');
  card.className = 'chg';
  card.style.margin = '4px 0 6px 0';
  card.style.borderLeft = '3px solid var(--acc)';
  const det = document.createElement('details');
  det.open = true;                              // 默认展开，用户看完可折叠
  det.style.padding = '6px 10px';
  const sum = document.createElement('summary');
  sum.style.cursor = 'pointer';
  sum.style.outline = 'none';
  sum.style.fontSize = '12px';
  sum.innerHTML = '<b></b> <small></small>';
  sum.querySelector('b').textContent = data.file;
  sum.querySelector('small').textContent = '+' + data.added + '/' + '-' + data.deleted
    + (data.hunks && data.hunks.length > 1 ? ' · ' + data.hunks.length + ' 块' : '');
  det.appendChild(sum);
  const pre = document.createElement('pre');
  pre.className = 'diff';
  // 逐块渲染：有 hunks 数组时每块标号，单块/无 hunks 时退回整体渲染
  if(data.hunks && data.hunks.length > 1){
    data.hunks.forEach(function(h, i){
      const hdr = document.createElement('div');
      hdr.className = 'd-hunk';
      hdr.textContent = '[' + (i + 1) + '] ' + h.header;
      pre.appendChild(hdr);
      h.body.forEach(function(line){
        const row = document.createElement('div');
        if(line.charAt(0) === '+') row.className = 'd-add';
        else if(line.charAt(0) === '-') row.className = 'd-del';
        row.textContent = line.length ? line : ' ';
        pre.appendChild(row);
      });
    });
  } else {
    renderDiffLines(pre, data.preview || '');
  }
  det.appendChild(pre);
  card.appendChild(det);
  container.appendChild(card);
}
function addEditLine(ev){
  const d = document.createElement('div');
  d.className = 'edit-line';
  d.appendChild(document.createTextNode('✏ 编辑 '));
  const f = document.createElement('span');
  f.className = 'ef'; f.textContent = ev.file || '';
  d.appendChild(f);
  if(ev.added){
    const a = document.createElement('span');
    a.className = 'ea'; a.textContent = ' +' + ev.added;
    d.appendChild(a);
  }
  if(ev.deleted){
    const del = document.createElement('span');
    del.className = 'ed'; del.textContent = ' -' + ev.deleted;
    d.appendChild(del);
  }
  log.appendChild(d);
}
const MD_TICK = String.fromCharCode(96);      // 反引号（避免正则字面量中出现反引号）
const MD_INLINE_RE = new RegExp(
    '(' + MD_TICK + '[^' + MD_TICK + '\n]+' + MD_TICK + '|\\*\\*[^*\\n]+\\*\\*)', 'g');
function mdInline(parent, text){
  // 行内标记：`code` 与 **bold**；逐段 DOM 构建，零 innerHTML（不扩注入面）
  const parts = String(text).split(MD_INLINE_RE);
  for(const p of parts){
    if(!p) continue;
    if(p.length > 2 && p[0] === MD_TICK && p[p.length-1] === MD_TICK){
      const c = document.createElement('code'); c.className = 'md-inline';
      c.textContent = p.slice(1, -1); parent.appendChild(c);
    } else if(p.length > 4 && p.slice(0,2) === '**' && p.slice(-2) === '**'){
      const b = document.createElement('b'); b.textContent = p.slice(2, -2);
      parent.appendChild(b);
    } else {
      parent.appendChild(document.createTextNode(p));
    }
  }
}
function renderMarkdownInto(el, text){
  // 迷你 markdown：围栏代码块/行内码/加粗/标题/列表。流式过程中保持原始
  // 打字机文本，本轮流结束（首个非增量行）时把累积文本重建为结构化 DOM。
  // 解析或构建出任何异常 → 退化为原始纯文本（不丢内容）。
  try {
    el.textContent = '';
    const lines = String(text).split('\n');
    let code = null, mcl = null;
    for(const raw of lines){
      const l = raw.replace(/\s+$/, '');
      if(l.trim().slice(0,3) === '```'){
        if(code){ el.appendChild(code); code = null; mcl = null; }
        else {
          code = document.createElement('pre'); code.className = 'md-code';
          mcl = document.createElement('span'); mcl.className = 'mcl';
          mcl.textContent = l.trim().slice(3) || '代码';
          code.appendChild(mcl);
          code.appendChild(document.createTextNode('\n'));
        }
        continue;
      }
      if(code){ code.appendChild(document.createTextNode(raw + '\n')); continue; }
      if(!l.trim()){ el.appendChild(document.createElement('br')); continue; }
      const h = l.match(/^(#{1,4})\s+(.*)$/);
      if(h){
        const d = document.createElement('div'); d.className = 'md-h';
        d.style.fontSize = (17 - h[1].length) + 'px';
        mdInline(d, h[2]); el.appendChild(d); continue;
      }
      const li = l.match(/^\s*([-*•]|\d+\.)\s+(.*)$/);
      if(li){
        const d = document.createElement('div'); d.className = 'md-li';
        d.textContent = '• '; mdInline(d, li[2]); el.appendChild(d); continue;
      }
      const d = document.createElement('div');
      mdInline(d, l); el.appendChild(d);
    }
    if(code) el.appendChild(code);        // 未闭合代码块原样收尾，不吞内容
  } catch(e) { el.textContent = text; }
}
function handleLine(l){
  // 引擎提示符（"任务> "）在管道模式无回显换行，协议行可能挂在它后面 → 先剥离
  l = l.replace(/^\s*任务>\s?/, '');
  const ti = l.indexOf('@@PI-TOOL@@');
  const di = l.indexOf(DELTA);
  // 哨兵不要求行首（防御性：任何前缀残留都能正确处理）
  if(di >= 0 && (ti < 0 || di < ti)){
    let chunk = '';
    try { chunk = JSON.parse(l.slice(di + DELTA.length)); } catch(e) { return; }
    hideThink(); activityStart('正在输出', false);
    if(!streamEl){
      streamEl = document.createElement('div');
      streamEl.className = 'stream';
      log.appendChild(streamEl);
    }
    streamEl.textContent += chunk;
    return;
  }
  if(streamEl){
    renderMarkdownInto(streamEl, streamEl.textContent);
    streamEl.classList.add('stream-md');      // 渲染完成后撤掉打字机光标
    streamEl = null;
  }          // 非增量行 = 本轮流式结束 → 累积文本渲染成 markdown
  if(l.indexOf('@@PI-PLAN@@') >= 0){ refreshPlan(); return; }
  if(l.indexOf('@@PI-STATUS@@') >= 0){
    let st = null;
    try { st = JSON.parse(l.slice(l.indexOf(STATUS) + STATUS.length)); } catch(e) { return; }
    if(st.state === 'thinking'){ activityStart('正在思考', true); }
    else if(st.state === 'idle'){
      activityStop(); hideThink();
      doneAt = Date.now();
      const d = document.createElement('div');
      d.className = 't-done';
      d.textContent = '── 本轮完成 ──';
      log.appendChild(d);
      if(stick) log.scrollTop = log.scrollHeight;
      refreshJump();
    }
    return;
  }
  if(l.indexOf('@@PI-THINK@@') >= 0){
    activityStart('正在思考', false);
    try { showThink(JSON.parse(l.slice(l.indexOf(THINK) + THINK.length))); } catch(e) {}
    return;
  }
  if(ti >= 0){
    let ev = null;
    try { ev = JSON.parse(l.slice(ti + TOOL.length)); } catch(e) { return; }
    activityStart('执行 ' + ev.tool, true);
    hideThink();
    const det = document.createElement('details');
    det.className = 'toolcall';
    const sum = document.createElement('summary');
    sum.textContent = '[' + ev.agent + '] ' + ev.tool + '(' + ev.preview + ')';
    const cpy = document.createElement('span');
    cpy.textContent = ' 复制';
    cpy.style.cssText = 'color:var(--acc);font-size:11px;cursor:pointer;margin-left:8px;';
    cpy.onclick = function(e){
      e.preventDefault();
      e.stopPropagation();
      var text = (ev.full || '') + String.fromCharCode(10);
      var ta = document.createElement('textarea');
      ta.value = text; ta.style.position = 'fixed'; ta.style.left = '-9999px';
      document.body.appendChild(ta);
      ta.select();
      try { document.execCommand('copy'); cpy.textContent = ' ✓已复制'; }
      catch(_) { cpy.textContent = ' 复制失败'; }
      document.body.removeChild(ta);
      setTimeout(function(){ cpy.textContent = ' 复制'; }, 1200);
    };
    sum.appendChild(cpy);
    det.appendChild(sum);
    const pre = document.createElement('pre');
    pre.textContent = ev.chars > 6000
      ? ev.full + String.fromCharCode(10) + '…（共 ' + ev.chars + ' 字符，仅显示前 6000）'
      : ev.full;
    det.appendChild(pre);
    log.appendChild(det);
    return;
  }
  const ei = l.indexOf(EDIT);
  if(ei >= 0){
    // 编辑完成事件 → 紧凑的「编辑 <文件> +N -N」列表行（参考主流客户端的改动流）
    try { addEditLine(JSON.parse(l.slice(ei + EDIT.length))); } catch(e){}
    return;
  }
  const df = l.indexOf('@@PI-DIFF@@');
  if(df >= 0){
    try {
      pendingDiff = JSON.parse(l.slice(df + 11));
      // 把 diff 卡片直接渲染到聊天日志里（Codex 风格）
      showDiffCard(pendingDiff, log);
      if(stick) log.scrollTop = log.scrollHeight;
    } catch(e){}
    return;
  }
  const d = document.createElement('div');
  if(l.indexOf('> ') === 0){ d.className = 'in'; lastUserEl = d; }
  else if(l.indexOf('[调用]') === 0) d.className = 't-call';
  else if(l.indexOf('    └') === 0) d.className = 't-result';
  else if(l.indexOf('[用户]') === 0) d.className = 't-user';
  else if(l.indexOf('[助手]') === 0) d.className = 't-assist';
  log.appendChild(d); d.textContent = l;
}
function add(lines){
  if(!lines.length) return;
  for(const l of lines){
    try { handleLine(l); }
    catch(e) {
      window.__jsErrors.push('handleLine: ' + (e && e.message ? e.message : e));
    }
  }
  if(stick) log.scrollTop = log.scrollHeight;
}
const SPIN = ['⠋','⠙','⠹','⠸','⠼','⠴','⠦','⠧','⠇','⠏'];
let actTimer = null, actLabel = '', actStart = 0, actSpin = 0, thinkText = '';
let lastLineAt = Date.now(), isRunning = false, pollFails = 0;
let engineBusy = false;                          // 引擎在执行（thinking/idle 事件驱动）
function activityStart(label, reset){
  actLabel = label;
  if(reset || !actStart) actStart = Date.now();
  renderActivity();
  if(!actTimer) actTimer = setInterval(renderActivity, 110);
}
function renderActivity(){
  const el = document.getElementById('activity');
  if(!actStart){ el.textContent = ''; return; }
  // 引擎还活着、但长时间没有任何输出：明确提示，而不是一直"等待模型"
  if(isRunning && Date.now() - lastLineAt > 90000){
    const idle = Math.floor((Date.now() - lastLineAt) / 1000);
    const what = actLabel && actLabel !== '启动中…' ? actLabel : '引擎';
    el.textContent = '⚠ ' + what + ' 已 ' + idle +
      's 无输出（工具或模型可能仍在运行；可点停止）';
    return;
  }
  actSpin = (actSpin + 1) % SPIN.length;
  const secs = Math.floor((Date.now() - actStart) / 1000);
  el.textContent = SPIN[actSpin] + ' ' + actLabel + (secs >= 1 ? ' ' + secs + 's' : '');
}
function activityStop(){
  if(actTimer){ clearInterval(actTimer); actTimer = null; }
  actStart = 0; actLabel = ''; actSpin = 0;
  document.getElementById('activity').textContent = '';
}
function showThink(text){
  const box = document.getElementById('thinkbox');
  thinkText = (thinkText + text).slice(-4000);      // 只保留最近 4000 字符
  box.style.display = 'block';
  box.textContent = '';
  const lab = document.createElement('span');
  lab.className = 'tlabel';
  lab.textContent = '正在思考';
  box.appendChild(lab);
  box.appendChild(document.createTextNode(String.fromCharCode(10) + thinkText));
  box.scrollTop = box.scrollHeight;
}
function hideThink(){
  const box = document.getElementById('thinkbox');
  box.style.display = 'none'; box.textContent = ''; thinkText = '';
}
function setStatus(r){
  const s = document.getElementById('status');
  const busy = !!r.busy;                        // 引擎在执行（≠ 进程存活：空闲等待时也能发）
  if(awaiting) s.textContent = '待审批';
  else if(busy) s.textContent = '● 工作中';
  else if(doneAt && Date.now() - doneAt < 60000) s.textContent = '空闲 · 本轮完成';
  else s.textContent = r.running ? '待输入' : '空闲';
  s.className = busy ? 'run' : '';
  // 右下角单按钮：空闲/待输入=发送；执行中/待审批=停止
  // （进程存活但空闲时必须能直接发，否则只能"停止再发送"——回归 R68）
  const go = document.getElementById('go');
  const stop = awaiting || busy;
  go.textContent = stop ? '■' : '➤';
  go.className = stop ? 'stop' : '';
  go.title = stop ? '停止引擎进程树' : '发送';
}
function goOrStop(){
  if(awaiting || engineBusy){ stopAll(); } else { send(); }
}
function effortLabel(e){
  return ({low:'低', medium:'中', high:'最高'})[e] || '';
}
async function refreshModelTag(){
  try {
    const m = await pywebview.api.active_model();
    const el = document.getElementById('modelTag');
    el.textContent = '';
    const b = document.createElement('b');
    b.textContent = m.model || '未配置模型';
    el.appendChild(b);
    const eff = effortLabel(m.effort);
    if(eff) el.appendChild(document.createTextNode(' ' + eff));
  } catch(e) {}
}
function closeModelMenu(){
  const m = document.getElementById('modelMenu');
  if(m) m.style.display = 'none';
}
async function toggleModelMenu(){
  const m = document.getElementById('modelMenu');
  if(m.style.display === 'block'){ m.style.display = 'none'; return; }
  m.style.display = 'block';
  await renderModelMenu();
}
async function renderModelMenu(){
  // 快速切换菜单：列出已配置的提供商一键切换；不再让"换个模型"被迫进设置弹窗
  const m = document.getElementById('modelMenu');
  m.innerHTML = '';
  const head = document.createElement('div');
  head.className = 'mm-head';
  head.textContent = '切换模型（对新启动的会话生效）';
  m.appendChild(head);
  const list = await pywebview.api.list_providers();
  if(!list.length){
    const empty = document.createElement('div');
    empty.className = 'mm-head';
    empty.textContent = '还没有配置提供商——点下方「管理提供商」添加。';
    m.appendChild(empty);
  }
  for(const p of list){
    const it = document.createElement('div');
    it.className = 'mm-item' + (p.active ? ' act' : '');
    const mt = document.createElement('span');
    mt.className = 'mt';
    const b = document.createElement('b');
    b.textContent = p.model || '（未填模型）';
    mt.appendChild(b);
    if(p.name){
      const s = document.createElement('span');
      s.className = 'ms'; s.textContent = ' · ' + p.name;
      mt.appendChild(s);
    }
    it.appendChild(mt);
    if(p.active){
      const ck = document.createElement('span');
      ck.className = 'ms'; ck.textContent = '✓ 当前';
      it.appendChild(ck);
    }
    it.onclick = async function(){
      await pywebview.api.set_active_provider(p.index);
      add(['[模型切换] ' + (p.model || '') + '（对新启动的会话生效）']);
      refreshModelTag();
      closeModelMenu();
    };
    m.appendChild(it);
  }
  const sep = document.createElement('div');
  sep.className = 'mm-sep';
  m.appendChild(sep);
  const more = document.createElement('div');
  more.className = 'mm-item mg';
  more.textContent = '⇅ 更换当前厂商的模型…';
  more.onclick = function(){ pickActiveProviderModel(); };
  m.appendChild(more);
  const manage = document.createElement('div');
  manage.className = 'mm-item mg';
  manage.textContent = '⚙ 管理提供商（增删改）…';
  manage.onclick = function(){ closeModelMenu(); openSettings(); };
  m.appendChild(manage);
}
async function pickActiveProviderModel(){
  // 拉取当前激活厂商的 /models 列表，选一个直接改写该提供商的 model 字段
  const m = document.getElementById('modelMenu');
  m.innerHTML = '';
  const head = document.createElement('div');
  head.className = 'mm-head';
  head.textContent = '正在获取模型列表…';
  m.appendChild(head);
  const list = await pywebview.api.list_providers();
  const p = list.find(x => x.active);
  if(!p){
    head.textContent = '请先添加并启用一个提供商';
    return;
  }
  const key = await pywebview.api.get_provider_key(p.index);
  const r = await pywebview.api.fetch_models(p.base_url, key);
  m.innerHTML = '';
  const back = document.createElement('div');
  back.className = 'mm-item mg';
  back.textContent = '‹ 返回';
  back.onclick = function(){ renderModelMenu(); };
  m.appendChild(back);
  if(!r.ok){
    const err = document.createElement('div');
    err.className = 'mm-head';
    err.textContent = '获取失败：' + r.msg + '（可在设置中手动填写模型名）';
    m.appendChild(err);
    return;
  }
  const head2 = document.createElement('div');
  head2.className = 'mm-head';
  head2.textContent = (p.name || p.base_url) + ' · ' + r.models.length + ' 个模型';
  m.appendChild(head2);
  for(const name of r.models){
    const it = document.createElement('div');
    it.className = 'mm-item' + (name === p.model ? ' act' : '');
    const mt = document.createElement('span');
    mt.className = 'mt';
    mt.textContent = name;
    it.appendChild(mt);
    if(name === p.model){
      const ck = document.createElement('span');
      ck.className = 'ms'; ck.textContent = '✓ 当前';
      it.appendChild(ck);
    }
    it.onclick = async function(){
      const full = await pywebview.api.get_provider_key(p.index);
      await pywebview.api.save_provider(p.index, {
        name: p.name, base_url: p.base_url, api_key: full, model: name,
        planner_model: p.planner_model || '',
        reasoning_effort: p.reasoning_effort || ''});
      add(['[模型已切换] ' + name + '（对新启动的会话生效）']);
      refreshModelTag();
      closeModelMenu();
    };
    m.appendChild(it);
  }
}
async function tick(){
  try {
    const r = await pywebview.api.poll();
    awaiting = r.awaiting; isRunning = !!r.running; engineBusy = !!r.busy;
    if(r.lines && r.lines.length){
      lastLineAt = Date.now();
      if(!stick) unseenAssistant = true;     // 用户没在底部 → 提示有新输出
    }
    add(r.lines); setStatus(r.running);
    // 引擎已退出（点停止 / 崩溃）：不会再有 idle 信号，必须在这里复位，
    // 否则最后一次 thinking 会让指示器永远转下去（用户看到"已退出却还在思考"）。
    if(!r.running){ activityStop(); hideThink(); }
    document.getElementById('approve').style.display = r.awaiting ? 'flex' : 'none';
    if(r.awaiting && pendingDiff){
      document.getElementById('approveMsg').textContent =
        '⚠ ' + pendingDiff.file + '（+' + pendingDiff.added + '/' + pendingDiff.deleted + '），确认修改？';
    } else if(!r.awaiting){
      pendingDiff = null;
      document.getElementById('approveMsg').textContent =
        '⚠ 引擎在等待操作审批（危险命令 / 测试文件 / 依赖变更）';
    }
    refreshJump();
    pollFails = 0;
  } catch(e) {
    pollFails += 1;
    if(pollFails === 3){
      const msg = e && e.message ? e.message : String(e);
      window.__jsErrors.push('poll: ' + msg);
      add(['[界面轮询失败] ' + msg + '（自动重试中；若持续请重启程序）']);
    }
  }
}
let pendingImages = [];
function addImages(files){
  for(const f of files){
    if(!f.type || !f.type.startsWith('image/')){ add(['[跳过非图片文件] ' + f.name]); continue; }
    if(f.size > 4 * 1024 * 1024){ add(['[图片超 4MB 已跳过] ' + f.name]); continue; }
    if(pendingImages.length >= 4){ add(['[单条消息最多 4 张图片]']); break; }
    const rd = new FileReader();
    rd.onload = function(){ pendingImages.push(rd.result); renderImgs(); };
    rd.readAsDataURL(f);
  }
}
function renderImgs(){
  const box = document.getElementById('imgs');
  box.style.display = pendingImages.length ? 'block' : 'none';
  box.textContent = '';
  pendingImages.forEach(function(d, i){
    const w = document.createElement('span'); w.className = 'imgw';
    const im = document.createElement('img'); im.src = d;
    const x = document.createElement('span'); x.textContent = '✕';
    x.onclick = function(){ pendingImages.splice(i, 1); renderImgs(); };
    w.appendChild(im); w.appendChild(x); box.appendChild(w);
  });
}
async function send(){
  const t = document.getElementById('input');
  const text = t.value.trim();
  if(!text && !pendingImages.length) return;
  stick = true; streamEl = null; unseenAssistant = false; doneAt = 0;
  const imgs = pendingImages.slice();
  // 审批等待中：直接输入 y/n 走审批通道，不当作新任务
  if(awaiting && /^(y|yes|n|no)$/i.test(text) && !imgs.length){
    pendingDiff = null;
    await pywebview.api.answer(text.toLowerCase().charAt(0));
    t.value = '';
    document.getElementById('approve').style.display = 'none';
    awaiting = false;
    return;
  }
  const wasBusy = !!actStart;
  lastLineAt = Date.now();
  try {
    if(!awaiting){ await pywebview.api.ensure(); }
    const r = await pywebview.api.send(text, JSON.stringify(imgs));
    if(!r || !r.ok){
      t.value = text;                       // 发送失败不能静默丢输入
      pendingImages = imgs; renderImgs();
      activityStop(); setStatus(false);
      add(['[发送失败] ' + ((r && r.msg) || '引擎未运行，请稍后重试')]);
      return;
    }
  } catch(e) {
    t.value = text;
    pendingImages = imgs; renderImgs();
    activityStop(); setStatus(false);
    add(['[发送失败] ' + (e && e.message ? e.message : String(e))]);
    return;
  }
  pendingImages = []; renderImgs();
  t.value = '';
  activityStart(wasBusy ? '已送达当前任务' : '启动中…', true);
  if(wasBusy){
    const head = (text || '（图片）').split(String.fromCharCode(10))[0].slice(0, 60);
    add(['[已加入当前任务] ' + head + '（工具执行中会立即打断，否则稍后处理）']);
  }
  tick();
}
async function answer(c){ await pywebview.api.answer(c); }
async function pick(){
  const r = await pywebview.api.pick_folder();
  if(r.error){ add(['[打开项目失败] ' + r.error]); return; }
  if(!r.path) return;
  add(['[已打开项目] ' + r.path]);
  selected = r.path; expanded.add(r.path);
  refreshProjects();
}
async function selectProject(p){
  selected = p.path; expanded.add(p.path);
  const r = await pywebview.api.select_project(p.path);
  log.innerHTML = '';
  if(r.ok && r.trust === 'unknown'){
    const yes = await askConfirm('首次在此项目使用 jm。信任「' + p.name + '」吗？其 AGENTS.md 等指令文件将注入系统提示词（可能影响智能体行为）。', '信任项目');
    if(yes){
      await pywebview.api.trust_project(p.path, true);
      add(['[已信任项目] ' + p.name + '，项目指令将注入。']);
    } else {
      await pywebview.api.trust_project(p.path, false);
      add(['[未信任] ' + p.name + '，AGENTS.md 不会注入。']);
    }
  } else if(r.ok && r.trust === 'untrusted'){
    add(['[未信任项目] ' + p.name + '，AGENTS.md 未注入。']);
  }
  add(['[已切换到项目] ' + p.name]);
  refreshProjects();
}
async function removeProject(p, ev){
  ev.stopPropagation();
  const yes = await askConfirm('从工作区列表移除「' + p.name + '」？（不会删除磁盘上的任何文件）', '移除项目');
  if(!yes) return;
  await pywebview.api.remove_project(p.path);
  if(selected === p.path) selected = null;
  refreshProjects();
}
async function loadSess(file){
  log.innerHTML = ''; lastUserEl = null; streamEl = null; stick = true;
  const r = await pywebview.api.load_session(file);
  if(r.ok){ add(r.lines || []); }
  else { add(['[载入失败] ' + r.msg]); }   // 成功时转写本身就是反馈，不再刷提示行
  refreshJump();
}
async function newSess(){
  const am = document.getElementById('amode').value;
  const planMode = am === 'plan';
  const key = await pywebview.api.create_session(
    document.getElementById('mode').value,
    planMode ? 'ask' : am,
    am === 'readonly' || planMode,
    planMode ? 'plan' : '');          // 计划模式必须传 plan_phase，否则计划链路不启动
  log.innerHTML = ''; stick = true;
  const m = document.getElementById('amode').value;
  add(['[新会话] 权限模式：' + (m==='readonly'?'仅可查看':m==='yolo'?'完全权限':'工作区内修改') + '。发送任务后启动。']);
  refreshActive();
}
async function refreshActive(){
  const list = await pywebview.api.list_active();
  const box = document.getElementById('active'); box.innerHTML = '';
  for(const s of list){
    const d = document.createElement('div');
    d.className = 'a-item' + (s.current ? ' cur' : '');
    d.innerHTML = '<span class="dot"></span><span class="tt"></span><span class="cx" title="结束并移除">✕</span>';
    d.querySelector('.dot').textContent = s.awaiting ? '⏸' : (s.running ? '●' : '○');
    if(s.awaiting) d.querySelector('.dot').className = 'dot wait';
    else if(s.running) d.querySelector('.dot').className = 'dot run';
    d.querySelector('.tt').textContent = s.title;
    d.title = (s.mode==='team'?'团队':'单智能体') + ' · ' +
      (s.readonly ? '仅可查看' : s.approval==='yolo' ? '完全权限' : '工作区内修改');
    d.onclick = async function(){
      const r = await pywebview.api.switch_session(s.key);
      log.innerHTML = ''; lastUserEl = null; streamEl = null; stick = true;
      add(r.lines || []);                          // 渲染该会话全部可见历史
      add(['[已切换会话] ' + s.title]);
      refreshJump();
    };
    d.querySelector('.cx').onclick = async function(ev){
      ev.stopPropagation();
      await pywebview.api.close_session(s.key);
      add(['[已结束会话] ' + s.title]);
      refreshActive();
    };
    box.appendChild(d);
  }
}
async function openSettings(){
  document.getElementById('modal').style.display = 'flex';
  await renderProvs();
  refreshSandbox();
}
function closeSettings(){
  document.getElementById('modal').style.display = 'none';
  hideForm();
}
function closeChanges(){
  document.getElementById('chgs').style.display = 'none';
}
function anyOverlayOpen(){
  return document.getElementById('modal').style.display === 'flex' ||
         document.getElementById('chgs').style.display === 'flex' ||
         document.getElementById('tl').style.display === 'flex' ||
         document.getElementById('undo').style.display === 'flex';
}
function closeTopOverlay(){
  const und = document.getElementById('undo');
  if(und.style.display === 'flex'){ closeUndo(); return; }
  const tl = document.getElementById('tl');
  if(tl.style.display === 'flex'){ closeTimeline(); return; }
  const chg = document.getElementById('chgs');
  if(chg.style.display === 'flex'){ closeChanges(); return; }
  if(document.getElementById('modal').style.display === 'flex') closeSettings();
}
const _chgsEl = document.getElementById('chgs');
if(_chgsEl) _chgsEl.addEventListener('click', function(e){
  if(e.target === this) closeChanges();      // 点遮罩空白处关闭
});
const _modal = document.getElementById('modal');
if(_modal) _modal.addEventListener('click', function(e){
  if(e.target === this) closeSettings();          // 只在点到遮罩本身时关闭
});
const _tlEl = document.getElementById('tl');
if(_tlEl) _tlEl.addEventListener('click', function(e){
  if(e.target === this) closeTimeline();
});
const _undoEl = document.getElementById('undo');
if(_undoEl) _undoEl.addEventListener('click', function(e){
  if(e.target === this) closeUndo();
});
document.addEventListener('keydown', function(e){
  if(e.key === 'Escape'){
    const dlg = document.getElementById('dlg');
    if(dlg && dlg.style.display === 'flex'){ dlgClose(false); return; }
    const mm = document.getElementById('modelMenu');
    if(mm && mm.style.display === 'block'){ closeModelMenu(); return; }
    if(anyOverlayOpen()) closeTopOverlay();
  }
});
document.addEventListener('click', function(e){
  // 点菜单/模型标签以外的地方：收起快速切换菜单
  const mm = document.getElementById('modelMenu');
  if(mm && mm.style.display === 'block' && !mm.contains(e.target)
     && !(e.target.closest && e.target.closest('#modelTag'))){
    closeModelMenu();
  }
});
function hideForm(){
  document.getElementById('form').style.display = 'none';
  document.getElementById('f_err').style.display = 'none';
}
async function renderProvs(){
  const list = await pywebview.api.list_providers();
  const box = document.getElementById('provs'); box.innerHTML = '';
  if(!list.length){
    box.innerHTML = '<div class="hint">还没有提供商——点下方添加，或把 .env 放到本程序同目录。</div>';
  }
  for(const p of list){
    const d = document.createElement('div');
    d.className = 'prov' + (p.active ? ' act' : '');
    d.innerHTML = '<span class="nm"></span>'
      + (p.active ? '<span class="badge">使用中</span>' : '<button class="use" onclick="useProv(' + p.index + ')">使用</button>')
      + '<button onclick="editProv(' + p.index + ')">编辑</button>'
      + '<button class="del" onclick="delProv(' + p.index + ')">删除</button>';
    const nm = d.querySelector('.nm');
    nm.textContent = p.name;          // textContent：name/url 来自 settings.json，防注入
    const small = document.createElement('small');
    small.textContent = p.model + ' · ' + p.base_url + ' · ' + p.key_hint;
    nm.appendChild(small);
    box.appendChild(d);
  }
}
function showForm(index, p){
  document.getElementById('form').style.display = 'block';
  document.getElementById('f_index').value = (p ? index : '');
  document.getElementById('f_name').value = p ? p.name : '';
  document.getElementById('f_url').value = p ? p.base_url : '';
  document.getElementById('f_key').value = p ? p.api_key : '';
  document.getElementById('f_model').value = p ? p.model : '';
  document.getElementById('f_planner').value = p ? (p.planner_model || '') : '';
  document.getElementById('f_reasoning').value = p ? (p.reasoning_effort || '') : '';
  document.getElementById('f_err').style.display = 'none';
}
async function editProv(index){
  const list = await pywebview.api.list_providers();
  const p = list.find(x => x.index === index);
  if(!p) return;
  const full = await pywebview.api.get_provider_key(index);   // 取完整 Key 回填
  showForm(index, {...p, api_key: full});
}
async function delProv(index){
  if(!(await askConfirm('删除该提供商？', '删除提供商'))) return;
  await pywebview.api.delete_provider(index);
  renderProvs();
  refreshModelTag();
}
async function useProv(index){
  await pywebview.api.set_active_provider(index);
  add(['[模型切换] 对新启动的会话生效。']);
  renderProvs();
  refreshModelTag();
}
async function fetchModels(){
  const url = document.getElementById('f_url').value;
  const key = document.getElementById('f_key').value;
  const err = document.getElementById('f_err');
  err.style.display = 'block'; err.style.color = 'var(--dim)';
  err.textContent = '正在获取模型列表…';
  const r = await pywebview.api.fetch_models(url, key);
  const dl = document.getElementById('f_models_list'); dl.innerHTML = '';
  const sugs = document.getElementById('f_sugs'); sugs.innerHTML = '';
  if(!r.ok){
    err.className = 'err'; err.style.color = '#cf222e';
    err.textContent = '获取失败：' + r.msg + '（仍可手动输入模型名）';
    sugs.style.display = 'none';
    return;
  }
  for(const m of r.models){
    const o = document.createElement('option'); o.value = m; dl.appendChild(o);
    const o2 = document.createElement('option'); o2.value = m;
    document.getElementById('f_models_list2').appendChild(o2);
  }
  // 自定义建议列表：不依赖原生 datalist 弹层（WebView2 下偶发不显示）
  // 点击后同时填入模型和规划模型两个字段
  for(const m of r.models){
    const it = document.createElement('div');
    it.className = 'sug'; it.textContent = m;
    it.onclick = function(){
      document.getElementById('f_model').value = m;
      document.getElementById('f_planner').value = m;
      sugs.style.display = 'none';
    };
    sugs.appendChild(it);
  }
  sugs.style.display = 'block';
  err.className = 'err ok';
  err.textContent = '获取到 ' + r.models.length + ' 个模型，点击下方列表选择（或手动输入）';
}
async function saveProv(){
  const payload = {
    name: document.getElementById('f_name').value,
    base_url: document.getElementById('f_url').value,
    api_key: document.getElementById('f_key').value,
    model: document.getElementById('f_model').value,
    planner_model: document.getElementById('f_planner').value,
    reasoning_effort: document.getElementById('f_reasoning').value,
  };
  const idx = document.getElementById('f_index').value;
  const r = await pywebview.api.save_provider(idx === '' ? null : parseInt(idx), payload);
  if(!r.ok){
    const e = document.getElementById('f_err');
    e.textContent = r.msg; e.style.display = 'block';
    return;
  }
  hideForm(); renderProvs();
  refreshModelTag();
}
async function reviewChanges(){
  add(['[审查中] 独立审查者（强模型+只读）正在复核最近改动，约 1~2 分钟…']);
  const r = await pywebview.api.run_review();
  if(r.verdict === 'PASS'){
    add(['[审查结论] PASS —— ' + (r.issues ? '' : '未发现高信号问题。')]);
  } else {
    add(['[审查结论] ' + r.verdict + ' —— 建议阅读审查报告并要求修复，必要时 --undo 回滚。']);
  }
  if(r.text) add(r.text.split(String.fromCharCode(10)));
  if(r.file) add(['[审查报告] ' + r.file]);
}
let sandboxOn = false;
async function refreshSandbox(){
  const st = await pywebview.api.sandbox_status();
  sandboxOn = !!st.enabled;
  const btn = document.getElementById('sbBtn');
  const hint = document.getElementById('sbHint');
  if(!st.ok){
    btn.textContent = '不可用';
    btn.disabled = true;
    hint.textContent = st.msg;
  } else {
    btn.disabled = false;
    btn.textContent = sandboxOn ? '已开启 ✓' : '已关闭';
    btn.style.color = sandboxOn ? 'var(--ok)' : '';
    hint.textContent = sandboxOn
      ? (st.hint || '引擎在容器内运行（仅挂载项目目录，无 Docker/数据库访问）')
      : '隔离宿主机文件与 Docker：模型只能操作所选项目目录';
  }
}
async function toggleSandbox(){
  if(!sandboxOn){
    const st = await pywebview.api.sandbox_status();
    if(!st.ok || !st.image){
      add(['[沙箱] ' + (st.msg || '') + (st.hint ? ' ' + st.hint : '')]);
      return;
    }
  }
  await pywebview.api.set_sandbox(!sandboxOn);
  await refreshSandbox();
  add(['[沙箱] ' + (sandboxOn ? '已开启：新会话的引擎将在容器内运行' : '已关闭：引擎直接在宿主机运行')]);
}
function renderDiffLines(container, text){
  container.textContent = '';
  const lines = text.split(String.fromCharCode(10));
  for(const line of lines){
    const row = document.createElement('div');
    if(line.indexOf('+++') === 0 || line.indexOf('---') === 0){
      row.className = 'd-file';
    } else if(line.indexOf('@@') === 0){
      row.className = 'd-hunk';
    } else if(line.charAt(0) === '+'){
      row.className = 'd-add';
    } else if(line.charAt(0) === '-'){
      row.className = 'd-del';
    }
    row.textContent = line.length ? line : ' ';
    container.appendChild(row);
  }
}
let dismissedPlanSig = '';            // 用户手动关闭的计划签名：内容不变就不再弹回
function planSig(r){
  const p = r && r.plan;
  return p ? ((p.updated || '') + ':' + r.done + '/' + r.total) : '';
}
async function refreshPlan(){
  const r = await pywebview.api.get_plan();
  const box = document.getElementById('planbox');
  // 引擎停止 / 计划已全部完成 / 用户关闭过这一版本 → 不显示
  // （此前"继续规划"只隐藏 3 秒就被下一轮轮询弹回，卡片永远挂在顶部）
  if(!r || !r.plan || !isRunning || r.complete || planSig(r) === dismissedPlanSig){
    box.style.display = 'none'; return;
  }
  box.style.display = 'block';
  const p = r.plan;
  box.innerHTML = '';
  const head = document.createElement('div');
  head.className = 'plan-head';
  const ht = document.createElement('span');
  ht.textContent = '计划 ' + r.done + '/' + r.total +
    (p.approved ? ' · 已批准' : '') + (r.blocked ? ' · 需要人工介入' : '');
  head.appendChild(ht);
  const close = document.createElement('button');
  close.className = 'plan-close';
  close.textContent = '✕ 关闭';
  close.title = '关闭卡片（计划内容有变化时会再次显示）';
  close.onclick = function(){ dismissedPlanSig = planSig(r); box.style.display = 'none'; };
  head.appendChild(close);
  box.appendChild(head);
  const ul = document.createElement('div');
  ul.className = 'plan-steps';
  for(const s of p.steps){
    const d = document.createElement('div');
    d.className = 'plan-step ' + s.status;
    d.textContent = (s.status === 'completed' ? '☑ ' :
                     s.status === 'in_progress' ? '◐ ' :
                     s.status === 'blocked' ? '⛔ ' : '☐ ') + s.id + '. ' + s.step +
                     (s.status === 'blocked' && s.reason ? '（阻塞: ' + s.reason + '）' : '');
    ul.appendChild(d);
  }
  box.appendChild(ul);
  if(r.blocked){
    const note = document.createElement('div');
    note.className = 'plan-note';
    const b = (r.blocked_steps && r.blocked_steps.length) ? r.blocked_steps[0] : null;
    note.textContent = '需要人工介入' + (b ? '：第 ' + b.id + ' 步「' + b.step + '」' +
      (b.reason ? ' — ' + b.reason : '') : '') + '。处理后让智能体继续，或继续规划调整步骤。';
    box.appendChild(note);
    const bar = document.createElement('div');
    bar.className = 'plan-actions';
    const b3 = document.createElement('button');
    b3.textContent = '继续规划';
    b3.onclick = function(){ dismissedPlanSig = planSig(r); box.style.display = 'none'; };
    bar.appendChild(b3);
    box.appendChild(bar);
  } else if(!r.complete && !p.approved){
    const bar = document.createElement('div');
    bar.className = 'plan-actions';
    const b1 = document.createElement('button');
    b1.textContent = '执行（保留上下文）';
    b1.onclick = function(){ approvePlan('keep'); };
    const b2 = document.createElement('button');
    b2.textContent = '清空上下文执行';
    b2.onclick = function(){ approvePlan('clear'); };
    const b3 = document.createElement('button');
    b3.textContent = '继续规划';
    b3.onclick = function(){ dismissedPlanSig = planSig(r); box.style.display = 'none'; };
    bar.appendChild(b1); bar.appendChild(b2); bar.appendChild(b3);
    box.appendChild(bar);
  }
}
async function approvePlan(mode){
  const r = await pywebview.api.approve_plan(mode);
  if(!r.ok){ add(['[执行计划失败] ' + r.msg]); return; }
  log.innerHTML = ''; lastUserEl = null; streamEl = null; stick = true;
  add([mode === 'clear'
        ? '[已批准] 在新会话中执行（上下文已清空，只带计划契约）'
        : '[已批准] 在当前上下文继续执行']);
  await pywebview.api.ensure();
  await pywebview.api.send('按已批准的计划开始实施。完成一步就用 update_plan 更新状态。');
  refreshActive(); refreshPlan(); tick();
}
async function rewindChat(){
  if(engineBusy || awaiting){
    add(['[回退对话] 引擎正在运行，无法回退——请先点右下角 ■ 停止当前任务再回退。']);
    return;
  }
  const n = await askPrompt('回退对话：撤销最近几个任务？\n\n仅回退对话历史，不会改动磁盘上的文件（回文件用「回滚」）。', '1', '回退对话');
  if(n === null) return;
  const k = parseInt(n) || 1;
  if(k < 1 || k > 9){ add(['[回退对话] 请输入 1-9 的数字']); return; }
  document.getElementById('input').value = '/rewind ' + k;
  await send();
}

async function showUndo(){
  const r = await pywebview.api.list_snapshots();
  const box = document.getElementById('snlist'); box.innerHTML = '';
  const list = r.snapshots || [];
  box.appendChild(document.createTextNode('共 ' + r.total + ' 个快照' +
    (list.length < r.total ? '（仅显示最近 ' + list.length + '）' : '')));
  if(!list.length){
    box.innerHTML += '<div class="hint" style="margin-top:6px;">还没有快照——开始编辑文件后自动生成。</div>';
  }
  box.appendChild(document.createElement('div'));
  for(const s of list){
    const d = document.createElement('div'); d.className = 'snap';
    d.innerHTML = '<span class="s-tm"></span><span class="s-p"></span><span class="s-kind"></span>';
    d.querySelector('.s-tm').textContent = s.time.slice(11, 19);
    d.querySelector('.s-p').textContent = s.file;
    d.querySelector('.s-kind').textContent = s.is_new ? '新建' : (s.kind === 'dir' ? '目录' : '文件');
    d.onclick = async function(){
      if(!(await askConfirm('回滚到该快照之前的状态，并撤销其后所有改动？', '回滚'))) return;
      const idx = list.indexOf(s);    // 列表 newest-first：点第 idx 项 = 撤销其后 idx+1 条
      const n = idx + 1;
      await undoSnap(n);
    };
    box.appendChild(d);
  }
  document.getElementById('undo').style.display = 'flex';
}

function closeUndo(){
  document.getElementById('undo').style.display = 'none';
}

async function undoSnap(n){
  n = parseInt(n) || 1;
  if(!(await askConfirm('撤销最近 ' + n + ' 次工具改动？文件会回到之前的版本。', '回滚'))) return;
  add(['[回滚中] 正在撤销最近 ' + n + ' 次改动…']);
  const r = await pywebview.api.restore_snapshot(n);
  if(r.ok){
    add((r.lines || ['[完成]']).map(function(l){ return '[回滚] ' + l; }));
  } else {
    add(['[回滚失败] ' + r.msg]);
  }
  await showUndo();
  refreshPlan();
}

async function showChanges(){
  const list = await pywebview.api.run_changes();
  const box = document.getElementById('chglist'); box.innerHTML = '';
  if(!list.length){
    box.innerHTML = '<div class="hint">还没有文件改动记录。</div>';
    document.getElementById('chgs').style.display = 'flex';
    return;
  }
  const hd = document.createElement('div');
  hd.className = 'ph';
  hd.innerHTML = '<b>' + list.length + ' 处改动</b><small>点击可复制 diff 文本</small>';
  box.appendChild(hd);
  const sr = document.createElement('div');
  sr.className = 'plan-actions';
  const rb = document.createElement('button');
  rb.textContent = '回滚面板';
  rb.onclick = function(){ closeChanges(); showUndo(); };
  sr.appendChild(rb);
  box.appendChild(sr);
  for(const e of list){
    const d = document.createElement('div'); d.className = 'chg';
    d.innerHTML = '<div class="ph"><b></b><small></small></div><pre></pre>';
    d.querySelector('b').textContent = e.path;
    d.querySelector('small').textContent = e.agent;
    const pre = d.querySelector('pre'); pre.className = 'diff';
    // 点击 diff 直接复制
    const diffText = e.diff || '（无 diff）';
    renderDiffLines(pre, diffText);
    pre.title = '点击复制 diff';
    pre.onclick = function(){
      copyText('diff ' + e.path + String.fromCharCode(10) + diffText);
      (function(){
        pre.title = '已复制';
        setTimeout(function(){ pre.title = '点击复制 diff'; }, 1500);
      })();
    };
    box.appendChild(d);
  }
  document.getElementById('chgs').style.display = 'flex';
}
function fmtTok(n){
  n = n || 0;
  if(n >= 1000000) return (n / 1000000).toFixed(1) + 'M';
  if(n >= 1000) return (n / 1000).toFixed(1) + 'k';
  return String(n);
}
function fmtMs(ms){
  ms = ms || 0;
  return ms >= 1000 ? (ms / 1000).toFixed(1) + 's' : ms + 'ms';
}
async function showTimeline(){
  const rows = await pywebview.api.run_timeline();
  const svc = await pywebview.api.list_services();
  renderServices(svc);
  const box = document.getElementById('tllist');
  const sum = document.getElementById('tlsum');
  box.innerHTML = ''; sum.innerHTML = '';
  if(!rows || !rows.length){
    box.innerHTML = '<div class="hint">还没有执行记录——跑一个任务后再看。</div>';
    document.getElementById('tl').style.display = 'flex';
    return;
  }
  let last = null;
  for(const r of rows){ if(r.kind === 'run_end') last = r; }
  const run = last
    ? rows.filter(function(r){ return !r.run_id || r.run_id === last.run_id; })
    : rows;
  let maxMs = 1, turns = 0, tools = 0, bad = 0;
  for(const r of run){
    if(r.kind === 'turn') turns++;
    if(r.kind === 'tool'){ tools++; if(!r.ok) bad++; }
    if((r.ms || 0) > maxMs) maxMs = r.ms;
  }
  function chip(label, value){
    const d = document.createElement('span');
    d.innerHTML = label + ' <b></b>';
    d.querySelector('b').textContent = value;
    sum.appendChild(d);
  }
  chip('总耗时', fmtMs(last ? last.ms : 0));
  chip('模型调用', turns + ' 次');
  chip('工具调用', tools + ' 次' + (bad ? '（失败 ' + bad + '）' : ''));
  chip('输入', fmtTok(last ? last.tokens_in : 0) + ' token');
  chip('输出', fmtTok(last ? last.tokens_out : 0) + ' token');
  let seq = 0;
  for(const r of run){
    if(r.kind === 'run_end'){
      const d = document.createElement('div');
      d.className = 'tl-row end';
      d.textContent = '任务结束：' + (r.status || '?') + ' · ' + (r.turns || 0) +
        ' 轮 · ' + fmtMs(r.ms) + ' · 共 ' + fmtTok(r.tokens_in) + ' in / ' +
        fmtTok(r.tokens_out) + ' out';
      box.appendChild(d);
      continue;
    }
    const d = document.createElement('div');
    d.className = 'tl-row ' + (r.kind === 'tool' ? 'tool' :
                               (r.kind === 'blocked' ? 'blocked' : 'model'));
    if(r.kind === 'tool' && !r.ok) d.className += ' bad';
    const tm = document.createElement('span'); tm.className = 'tm';
    tm.textContent = (r.time || '').length >= 19 ? r.time.slice(11, 19) : '';
    const lb = document.createElement('span'); lb.className = 'lb';
    if(r.kind === 'turn'){
      seq++;
      lb.textContent = '模型调用 #' + seq + (r.tools ? ' → ' + r.tools + ' 个工具' : '');
    } else if(r.kind === 'tool'){
      lb.textContent = (r.ok ? '' : '✗ ') + r.tool;
    } else {
      lb.textContent = '⛔ 计划阻塞（第 ' + r.step + ' 步）' +
        (r.reason ? ': ' + r.reason : '');
    }
    const bw = document.createElement('span'); bw.className = 'barwrap';
    const bar = document.createElement('span'); bar.className = 'bar';
    bar.style.width = Math.max(2, Math.round((r.ms || 0) / maxMs * 100)) + '%';
    bw.appendChild(bar);
    const ms = document.createElement('span'); ms.className = 'ms';
    ms.textContent = fmtMs(r.ms);
    const tk = document.createElement('span'); tk.className = 'tk';
    if(r.kind === 'turn'){
      tk.textContent = fmtTok(r.tokens_in) + ' in / ' + fmtTok(r.tokens_out) + ' out';
    } else if(r.kind === 'tool'){
      tk.textContent = (r.chars || 0) + ' 字符';
    }
    d.appendChild(tm); d.appendChild(lb); d.appendChild(bw); d.appendChild(ms); d.appendChild(tk);
    box.appendChild(d);
  }
  document.getElementById('tl').style.display = 'flex';
}
function renderServices(s){
  const box = document.getElementById('tlsvc');
  box.innerHTML = '';
  const list = (s && s.services) || [];
  const head = document.createElement('div');
  head.className = 'svc-h';
  head.textContent = '后台服务（' + list.length + '）' +
    (s && s.stale ? ' · 记录已过期' : '');
  box.appendChild(head);
  if(!list.length){
    const d = document.createElement('div');
    d.className = 'svc';
    d.textContent = '无。命令启动的后台进程会被引擎纳入管理，退出时自动清理。';
    box.appendChild(d);
    return;
  }
  if(s && s.stale){
    const d = document.createElement('div');
    d.className = 'svc';
    d.textContent = list.some(function(x){ return x.kept; })
      ? '其中标记「已保留」的服务在 jm 退出后仍在运行（PID 可能已变化，需手动停止）。'
      : '这些记录来自已退出的引擎，进程可能已被系统清理。';
    box.appendChild(d);
  }
  for(const it of list){
    const d = document.createElement('div');
    d.className = 'svc';
    const n = document.createElement('b');
    n.textContent = it.id + ' ';
    d.appendChild(n);
    d.appendChild(document.createTextNode(
      'pid ' + ((it.pids || []).join(',') || '-') +
      ((it.ports && it.ports.length) ? ' · 端口 ' + it.ports.join(',') : '') +
      (it.kept ? ' · 已保留（退出后继续运行）' : '') +
      ' · ' + (it.started || '') + ' · ' + (it.cmd || '')));
    box.appendChild(d);
  }
}
function closeTimeline(){
  document.getElementById('tl').style.display = 'none';
}
async function checkUpdate(silent){
  const r = await pywebview.api.check_update();
  if(r.status === 'latest' && !silent){
    add(['[更新] 已是最新版本 v' + VERSION]);
  }
  if(r.status === 'update'){
    add(['[更新] ' + r.msg + '（点击下载）']);
    if(r.url && await askConfirm(r.msg + ' 是否打开下载页？', '发现新版本')) window.open(r.url);
  }
  if(r.status === 'error' && !silent){
    add(['[更新] ' + r.msg]);
  }
}
let VERSION = '';

// 自定义模态对话框：pywebview 的 WebView 默认不启用原生 alert/confirm/prompt
// （EdgeChromium 下 prompt 直接返回 null、confirm 行为也不稳定，导致「点了没反应」），
// 统一换成 HTML 模态框——跨平台一致、样式可控、与整体 UI 风格统一。
let dlgResolve = null;
function askConfirm(msg, title){
  return new Promise(function(resolve){
    document.getElementById('dlgTitle').textContent = title || '确认';
    document.getElementById('dlgMsg').textContent = msg;
    document.getElementById('dlgInput').style.display = 'none';
    dlgResolve = resolve;
    document.getElementById('dlg').style.display = 'flex';
    document.getElementById('dlgOk').focus();
  });
}
function askPrompt(msg, def, title){
  return new Promise(function(resolve){
    document.getElementById('dlgTitle').textContent = title || '输入';
    document.getElementById('dlgMsg').textContent = msg;
    const inp = document.getElementById('dlgInput');
    inp.style.display = 'block';
    inp.value = def || '';
    dlgResolve = function(ok){ resolve(ok ? inp.value : null); };
    document.getElementById('dlg').style.display = 'flex';
    inp.focus(); inp.select();
  });
}
function dlgClose(ok){
  document.getElementById('dlg').style.display = 'none';
  if(dlgResolve){ const r = dlgResolve; dlgResolve = null; r(ok); }
}
document.getElementById('dlgOk').addEventListener('click', function(){ dlgClose(true); });
document.getElementById('dlgCancel').addEventListener('click', function(){ dlgClose(false); });
document.getElementById('dlgInput').addEventListener('keydown', function(e){
  if(e.key === 'Enter'){ e.preventDefault(); dlgClose(true); }
  else if(e.key === 'Escape'){ dlgClose(false); }
});
document.getElementById('dlg').addEventListener('click', function(e){
  if(e.target === this) dlgClose(false);      // 点遮罩取消
});

function copyText(text){
  var ta = document.createElement('textarea');
  ta.value = text; ta.style.position = 'fixed'; ta.style.left = '-9999px';
  document.body.appendChild(ta); ta.select();
  try { document.execCommand('copy'); return true; } catch(_) { return false; }
  finally { document.body.removeChild(ta); }
}

function copyLog(){
  const text = log.innerText;
  if(copyText(text)){ add(['[已复制输出到剪贴板]']); }
  else { fallbackCopy(text); }
}
function fallbackCopy(text){
  const ta = document.createElement('textarea');
  ta.value = text; document.body.appendChild(ta); ta.select();
  try { document.execCommand('copy'); add(['[已复制输出到剪贴板]']); }
  catch(e) { add(['[复制失败] ' + e]); }
  document.body.removeChild(ta);
}
log.addEventListener('keydown', function(e){
  if((e.ctrlKey || e.metaKey) && e.key === 'a'){
    e.preventDefault();
    const range = document.createRange();
    range.selectNodeContents(log);
    const sel = window.getSelection(); sel.removeAllRanges(); sel.addRange(range);
  }
});
function stopAll(){
  pywebview.api.stop().then(function(){
    awaiting = false;
    activityStop(); hideThink(); setStatus(false);
    document.getElementById('approve').style.display = 'none';
    document.getElementById('planbox').style.display = 'none';
    add(['[已停止当前引擎进程树]']);
    tick();
  });
}
async function refreshProjects(){
  try { projects = await pywebview.api.list_projects(); } catch(e) { return; }
  if(!selected && projects.length){
    selected = projects[0].path;
    expanded.add(selected);
    await pywebview.api.select_project(selected);
  }
  const box = document.getElementById('proj'); box.innerHTML = '';
  if(!projects.length) return;
  for(const p of projects){
    const row = document.createElement('div');
    row.className = 'p-item' + (p.path === selected ? ' sel' : '');
    const open = expanded.has(p.path);
    row.innerHTML = '<span class="tw">' + (open ? '▾' : '▸') + '</span>'
      + '<span class="ic">' + (open ? '📂' : '📁') + '</span>'
      + '<span class="pn"></span><span class="cnt"></span>'
      + '<span class="rm" title="从列表移除">✕</span>';
    row.children[2].textContent = p.name;
    row.children[3].textContent = p.sessions || '';
    row.onclick = function(){ selectProject(p); };
    row.children[4].onclick = function(ev){ removeProject(p, ev); };
    box.appendChild(row);
    if(p.path === selected && open){
      const ss = await pywebview.api.list_sessions();
      const shown = showAll.has(p.path) ? ss : ss.slice(0, PREVIEW);
      for(const s of shown){
        const it = document.createElement('div'); it.className = 's-item';
        it.innerHTML = '<span class="t"></span><span class="r"></span>'
          + '<span class="cx" title="删除此会话">✕</span>';
        it.children[0].textContent = s.title;
        it.children[1].textContent = s.rel;
        it.title = s.title + '（' + s.model + '）';
        it.onclick = function(){ loadSess(s.file); };
        it.children[2].onclick = async function(ev){
          ev.stopPropagation();
          if(!(await askConfirm('删除该会话？', '删除会话'))) return;
          await pywebview.api.delete_session(s.file);
          refreshProjects();
        };
        box.appendChild(it);
      }
      if(ss.length > PREVIEW && !showAll.has(p.path)){
        const more = document.createElement('div'); more.className = 'more';
        more.textContent = '展开其余 ' + (ss.length - PREVIEW) + ' 个会话';
        more.onclick = function(){ showAll.add(p.path); refreshProjects(); };
        box.appendChild(more);
      }
      if(ss.length > 0){
        const clr = document.createElement('div'); clr.className = 'more';
        clr.style.color = '#cf222e';
        clr.textContent = '清除全部 ' + ss.length + ' 个会话';
        clr.onclick = async function(){
          if(!(await askConfirm('永久删除该项目全部 ' + ss.length + ' 个历史会话？不可恢复。', '清除会话'))) return;
          const r = await pywebview.api.delete_sessions();
          add(['[会话清理] 已删除 ' + r.count + ' 个会话']);
          refreshProjects();
        };
        box.appendChild(clr);
      }
      if(!ss.length){
        const it = document.createElement('div'); it.className = 's-item';
        it.innerHTML = '<span class="t" style="color:var(--dim)">尚无会话——发送第一条任务吧</span>';
        box.appendChild(it);
      }
    }
  }
}
document.getElementById('input').addEventListener('keydown', function(e){
  if(e.key === 'Enter' && !e.shiftKey){ e.preventDefault(); send(); }
});
document.getElementById('input').addEventListener('paste', function(e){
  const items = (e.clipboardData || {}).items || [];
  const files = [];
  for(const it of items){
    if(it.type && it.type.indexOf('image/') === 0){
      const f = it.getAsFile(); if(f) files.push(f);
    }
  }
  if(files.length){ e.preventDefault(); addImages(files); }
});
document.getElementById('imgfile').addEventListener('change', function(){
  addImages(Array.from(this.files || [])); this.value = '';
});
window.addEventListener('pywebviewready', async function(){
  try {
    document.getElementById('ver').textContent = 'v' + await pywebview.api.version();
    VERSION = await pywebview.api.version();
    const e = await pywebview.api.env_check();
    if(!e.has_key){
      add(['[首次使用] 请添加模型提供商（API Key + BASE_URL）']);
      openSettings();                           // 直接打开设置，不用看文字说明
    }
  } catch(err) { add(['[初始化警告] ' + err]); }
  if(window.__jsErrors.length){
    add(['[启动脚本错误] ' + window.__jsErrors.join(' | ')]);
  }
  setInterval(tick, 400);
  setInterval(refreshProjects, 4000);
  setInterval(refreshActive, 2000);
  setInterval(refreshPlan, 3000);
  refreshProjects();
  refreshActive();
  refreshModelTag();
  checkUpdate(true);                    // 静默检查，有新版本才通知
});

</script>

</body></html>"""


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
