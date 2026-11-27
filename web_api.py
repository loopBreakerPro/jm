"""Web 专用接口：每个登录独立状态；只暴露显式白名单，不开放桌面凭据桥。"""
import inspect
import json
import os
import secrets
import shutil
import sys
import threading
from pathlib import Path

from app import AgentProcess, Api
from web_workspaces import DEMO_IDS


class WebProcess(AgentProcess):
    def _process_env(self):
        allowed = ("PATH", "SystemRoot", "WINDIR", "COMSPEC", "PATHEXT",
                   "TEMP", "TMP", "LANG", "LC_ALL", "LD_LIBRARY_PATH")
        return {k: os.environ[k] for k in allowed if k in os.environ}

    def _base_argv(self):
        return [sys.executable, "-u", str(Path(__file__).with_name("web_engine.py")), self.mode]


class WebApi(Api):
    def __init__(self, settings, workspaces, owner, process_factory=WebProcess):
        # 不调用桌面初始化：不能迁移桌面设置/密钥/项目。
        self.settings = settings
        self.workspaces = workspaces
        self.owner = owner
        self.factory = process_factory
        self.sessions = {}
        self.meta = {}
        self.active = None
        self._ctr = 0
        self._slock = threading.RLock()
        self.project_name = "bugfix"
        self.workdir = workspaces.project(self.project_name)
        self.private = settings.data_dir / "runtime" / secrets.token_hex(16)
        self.private.mkdir(parents=True, exist_ok=True)
        self.hidden = set()

    def close(self):
        self._clear_all_sessions()
        # 登录级私有目录（HOME/trusted-projects.json 等）随登出回收：
        # max_logins 只限并发不限历史，不清理的话长期运行的 /data 会按登录
        # 次数无限累积。引擎进程停掉后才删（_clear_all_sessions 已收尾）。
        shutil.rmtree(self.private, ignore_errors=True)

    def _root(self):
        self.workdir = self.workspaces.project(self.project_name)
        if not self.workdir.is_dir():
            raise ValueError("项目不存在，请重新选择")
        return self.workdir

    def list_projects(self):
        return [p for p in self.workspaces.list() if p["name"] not in self.hidden]

    def select_project(self, path):
        p = self.workspaces.project(path)
        if not p.is_dir():
            raise ValueError("项目不存在")
        if path != self.project_name:
            self._clear_all_sessions()
            self.project_name, self.workdir = path, p
        return {"ok": True, "trust": "untrusted"}

    def create_project(self, name, demo=None):
        name = self.workspaces.create(name, demo)
        self.hidden.discard(name)
        self.select_project(name)
        return {"ok": True, "path": name}

    def reset_project(self, name, confirmation):
        # 允许停止本登录自己的引擎，不可终止别的登录。
        if name != self.project_name:
            raise ValueError("请先选中要重置的示例")
        self._clear_all_sessions()
        return self.workspaces.reset(name, confirmation)

    def remove_project(self, path):
        self.workspaces.project(path)
        if path == self.project_name:
            self._clear_all_sessions()
        self.hidden.add(path)
        return {"ok": True}

    def create_session(self, mode="agent", approval="ask", readonly=False,
                       plan_phase="", resume_file=None):
        if mode not in ("agent", "team") or approval not in ("ask", "readonly"):
            raise ValueError("Web 演示只支持单智能体/团队与审批/只读模式")
        if type(readonly) is not bool or plan_phase not in ("", "plan", "execute"):
            raise ValueError("会话权限参数无效")
        if len(self.sessions) >= self.settings.max_sessions:
            raise ValueError("会话数已达上限，请先关闭旧会话")
        self._root()
        if resume_file:
            resume_file = str(self.workspaces.session_file(self.project_name, resume_file))
        return super().create_session(mode, "ask", readonly or approval == "readonly",
                                      plan_phase, resume_file)

    def ensure(self, mode=None, approval=None, readonly=None):
        self._root()
        if mode is not None and mode not in ("agent", "team"):
            raise ValueError("未知引擎模式")
        if approval is not None and approval not in ("ask", "readonly"):
            raise ValueError("不允许完全权限")
        if self.active is None:
            self.create_session(mode or "agent", approval or "ask", bool(readonly))
        if not self.settings.engine_env.get("API_KEY"):
            raise ValueError("管理员尚未在服务器配置模型 API_KEY")
        # 惰性创建全程持会话锁：两个并发 ensure 都看到 None 会各建一个引擎
        # 进程，后者覆盖前者（被覆盖的成孤儿引擎 + 多耗一个 max_engines 名额）
        with self._slock:
            ap = self.sessions[self.active]
            if ap is None:
                meta = self.meta[self.active]
                env = {
                    "API_KEY": self.settings.engine_env.get("API_KEY", ""),
                    "BASE_URL": self.settings.engine_env.get("BASE_URL", "https://api.deepseek.com"),
                    "MODEL": self.settings.engine_env.get("MODEL", "deepseek-chat"),
                    "PI_DIR": str(self.private), "HOME": str(self.private),
                    "XDG_CONFIG_HOME": str(self.private), "JM_WEB_ENGINE": "1",
                    "SESSION_AUTOSAVE": "1", "SESSION_DIR": "sessions", "LOG_DIR": "logs",
                    "AUDIT_DIR": "logs/audit", "APPROVAL_MODE": "ask", "MCP_ENABLE": "0",
                    "HOOKS_ENABLE": "0", "PERMISSIONS_ENABLE": "0", "TRUST_ENABLE": "1",
                    "ALLOW_NETWORK": "0", "AUTO_COMMIT": "0", "AUTO_ROLLBACK": "0",
                    "RETENTION_DAYS": "0", "MAX_TURNS": "25", "NUM_WORKERS": "2",
                    "MAX_WALL_SECONDS": "900", "TOKEN_BUDGET": "300000", "MAX_FILE_CHANGES": "50",
                    "API_TIMEOUT": "90", "API_RETRIES": "2", "PROTECT_SELF": "1",
                }
                env.update(self.settings.engine_env)
                ro = meta["readonly"] or meta["plan_phase"] == "plan"
                ap = self.factory("agent" if ro else meta["mode"], self.workdir,
                                  approval="ask", readonly=ro, env_extra=env,
                                  sandbox=False, plan_phase=meta["plan_phase"])
                if meta.get("resume_file"):
                    ap._resume_file = meta["resume_file"]
                ap.backlog = list(meta.get("backlog", []))
                self.sessions[self.active] = ap
        with self.workspaces.lock:
            self.workspaces.acquire(self.project_name, self.owner, ap, self.settings.max_engines)
            try:
                ap.start()
            except Exception:
                self.workspaces.release(self.project_name, ap)
                raise
        return True

    def send(self, text, images=None):
        if not isinstance(text, str) or not text.strip() or len(text) > 30000:
            raise ValueError("任务需为 1—30000 字符")
        if images not in (None, [], "[]"):
            raise ValueError("Web 演示首版只接受文本任务")
        return super().send(text)

    def answer(self, c):
        ap = self.sessions.get(self.active)
        if c not in ("y", "n") or not ap or not ap.awaiting:
            raise ValueError("当前没有待审批操作或审批值无效")
        return super().answer(c)

    def stop(self):
        ap = self.sessions.get(self.active)
        result = super().stop()
        if ap:
            self.workspaces.release(self.project_name, ap)
        return result

    def close_session(self, key):
        ap = self.sessions.get(key)
        result = super().close_session(key)
        if ap:
            self.workspaces.release(self.project_name, ap)
        return result

    def _clear_all_sessions(self):
        for key in list(self.sessions):
            self.close_session(key)
        self.active = None

    def state(self):
        # 状态/示例按钮不能消费轮询游标，否则会吞掉尚未显示的增量输出。
        ap = self.sessions.get(self.active)
        lines = list(getattr(ap, "backlog", []) or []) if ap else self.meta.get(self.active, {}).get("backlog", [])
        if ap:
            with ap.lock:
                lines = lines + list(ap.lines)
        return {"project": self.project_name, "lines": lines,
                "model": self.active_model()["model"]}

    def active_model(self):
        return {"model": self.settings.engine_env.get("MODEL", "未配置"), "effort": ""}

    def env_check(self):
        return {"has_key": bool(self.settings.engine_env.get("API_KEY")), "base_dir": "服务器演示目录"}

    def list_sessions(self):
        self._root()
        folder = self.workspaces.contained(self.workdir, "sessions")
        if not folder.is_dir():
            return []
        out = []
        for f in sorted(folder.glob("session-*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)[:30]:
            f = self.workspaces.session_file(self.project_name, f.name)
            meta, title = self._session_header(f)
            out.append({"file": f.name, "title": title or f.stem, "model": meta.get("model", ""),
                        "mtime": f.stat().st_mtime, "rel": "历史会话"})
        team = self.workspaces.session_file(self.project_name, "team-state.json")
        if team.exists():
            out.insert(0, {"file": team.name, "title": "团队历史状态", "model": "", "rel": "历史会话"})
        return out

    def load_session(self, file):
        f = self.workspaces.session_file(self.project_name, file)
        if not f.is_file():
            raise ValueError("会话不存在")
        if f.stat().st_size > 20 * 1024 * 1024:
            raise ValueError("会话文件过大")
        mode, ro, phase = "agent", False, ""
        if f.name == "team-state.json":
            mode = "team"
        else:
            meta, _ = self._session_header(f)
            ro = meta.get("role") == "readonly" or meta.get("mode") in ("readonly", "plan")
            phase = "plan" if meta.get("mode") == "plan" else ""
        key = self.create_session(mode, "ask", ro, phase, file)
        lines = self._transcript_from_file(f) if mode == "agent" else ["[已载入团队状态] 发送任务后恢复"]
        self.meta[key]["backlog"] = lines
        return {"ok": True, "key": key, "lines": lines}

    def switch_session(self, key):
        if key not in self.sessions:
            raise ValueError("会话不属于当前登录")
        result = super().switch_session(key)
        if self.sessions[key] is None:
            result["lines"] = self.meta[key].get("backlog", [])
        return result

    def delete_session(self, file):
        self.workspaces.require_idle(self.project_name)
        f = self.workspaces.session_file(self.project_name, file)
        if f.exists():
            f.unlink()
        return {"ok": True}

    def delete_sessions(self):
        count = 0
        for rec in self.list_sessions():
            self.delete_session(rec["file"])
            count += 1
        return {"ok": True, "count": count}

    def get_plan(self):
        self._root()
        self.workspaces.contained(self.workdir, ".jm/plan.json")
        return super().get_plan()

    def approve_plan(self, mode="keep"):
        if mode not in ("keep", "clear"):
            raise ValueError("未知计划执行模式")
        self.workspaces.require_idle(self.project_name) if not self.sessions.get(self.active) else self.stop()
        self.get_plan()
        import plan
        plan.approve(self.workdir)
        old = self.sessions.get(self.active)
        resume = Path(old.session_file).name if mode == "keep" and old and old.session_file else None
        key = self.create_session("agent", "ask", plan_phase="execute", resume_file=resume)
        return {"ok": True, "key": key}

    def run_changes(self):
        self._root()
        f = self.workspaces.contained(self.workdir, "logs/steps.jsonl")
        if not f.exists():
            return []
        rows = []
        with f.open(encoding="utf-8") as stream:
            from collections import deque
            for line in deque(stream, maxlen=500):
                try:
                    rec = json.loads(line)
                    if rec.get("kind") == "edit":
                        rows.append({"path": rec.get("path", ""), "agent": rec.get("agent", ""),
                                     "diff": str(rec.get("diff", ""))[:800]})
                except ValueError:
                    continue
        return rows[-50:]

    def run_timeline(self):
        # 使用桌面解析器，但固定日志根，不接受请求指定路径。
        from types import SimpleNamespace
        self._root()
        self.workspaces.contained(self.workdir, "logs/steps.jsonl")
        import app
        if app.config.LOG_DIR != "logs":
            return []
        return Api.run_timeline(SimpleNamespace(workdir=self.workdir))

    def list_snapshots(self, limit=40):
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("快照数量无效")
        self._root()
        folder = self.workspaces.contained(self.workdir, "snapshots")
        for f in folder.glob("*.json") if folder.exists() else []:
            self.workspaces.contained(self.workdir, "snapshots/" + f.name)
        return super().list_snapshots(limit)

    def restore_snapshot(self, n=1):
        if type(n) is not int or not 1 <= n <= 5:
            raise ValueError("一次最多回滚 5 次")
        with self.workspaces.lock:
            self.workspaces.require_idle(self.project_name)
            self.list_snapshots()
            import snapshot
            folder = self.workdir / "snapshots"
            for f in sorted(folder.glob("*.json"))[-n:]:
                rec = json.loads(f.read_text(encoding="utf-8"))
                self.workspaces.contained(self.workdir, rec.get("path", ""))
                if rec.get("kind") == "dir":
                    store = self.workspaces.contained(self.workdir, "snapshots/" + rec.get("store", ""))
                    for item in store.rglob("*") if store.exists() else []:
                        if item.is_symlink():
                            raise ValueError("目录快照包含符号链接")
            return {"ok": True, "lines": snapshot.restore(self.workdir, n)}

    def dispatch(self, method, args):
        allowed = {
            "version": self.version, "env_check": self.env_check, "active_model": self.active_model,
            "list_projects": self.list_projects, "select_project": self.select_project,
            "create_project": self.create_project, "reset_project": self.reset_project,
            "remove_project": self.remove_project, "create_session": self.create_session,
            "switch_session": self.switch_session, "close_session": self.close_session,
            "list_active": self.list_active, "ensure": self.ensure, "send": self.send,
            "answer": self.answer, "poll": self.poll, "stop": self.stop,
            "list_sessions": self.list_sessions, "load_session": self.load_session,
            "delete_session": self.delete_session, "delete_sessions": self.delete_sessions,
            "get_plan": self.get_plan, "approve_plan": self.approve_plan,
            "run_changes": self.run_changes, "run_timeline": self.run_timeline,
            "list_snapshots": self.list_snapshots, "restore_snapshot": self.restore_snapshot,
            "state": self.state,
        }
        if method not in allowed:
            raise ValueError("Web 演示未开放此接口")
        if not isinstance(args, list) or len(args) > 6:
            raise ValueError("接口参数无效")
        fn = allowed[method]
        try:
            inspect.signature(fn).bind(*args)
        except TypeError as exc:
            raise ValueError("接口参数不匹配") from exc
        return fn(*args)
