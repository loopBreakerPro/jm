"""Web 专用工作区；浏览器只传项目名，不能指定宿主机任意路径。"""
import json
import re
import shutil
import threading
from pathlib import Path

SOURCE = Path(__file__).resolve().parent
DEMO_IDS = ("bugfix", "refactor-dedup", "tdd-fib")


class Workspaces:
    def __init__(self, data_dir):
        self.root = (Path(data_dir) / "projects").resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.leases = {}
        # 标识存放在项目根以外，不相信引擎可修改的项目内标志。
        self.registry = Path(data_dir) / "demo-projects.json"
        if not self.registry.exists():
            self.registry.write_text("{}", encoding="utf-8")
        for name in DEMO_IDS:
            if not (self.root / name).exists():
                self.create(name, name)

    def project(self, name):
        if (not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,47}", name)
                or name.lower() in {"con", "nul", "prn", "aux"}):
            raise ValueError("项目名仅允许 1—48 位英文字母、数字、下划线和短横线")
        raw = self.root / name
        p = raw.resolve()
        if raw.is_symlink() or p.parent != self.root:
            raise ValueError("项目路径越界")
        return p

    @staticmethod
    def contained(base, rel):
        """相对数据路径检查，禁止符号链接和绝对路径重定向。"""
        base = Path(base)
        raw = Path(rel)
        if raw.is_absolute() or ".." in raw.parts or "\\" in str(rel) or ":" in str(rel):
            raise ValueError("文件路径无效")
        p = base / raw
        check = base
        if check.is_symlink():
            raise ValueError("不允许符号链接")
        for part in raw.parts:
            check = check / part
            if check.is_symlink():
                raise ValueError("不允许符号链接")
        resolved = p.resolve()
        if resolved == base.resolve() or base.resolve() not in resolved.parents:
            raise ValueError("文件路径越界")
        return resolved

    def session_file(self, project, filename):
        root = self.project(project)
        if not isinstance(filename, str) or not re.fullmatch(r"(?:session-[A-Za-z0-9_-]+\.jsonl|team-state\.json)", filename):
            raise ValueError("会话文件名无效")
        return self.contained(root, "sessions/" + filename)

    def create(self, name, demo=None):
        with self.lock:
            p = self.project(name)
            if p.exists():
                raise ValueError("项目已存在")
            if len(list(self.root.iterdir())) >= 30:
                raise ValueError("演示项目数已达上限")
            if demo is not None and demo not in DEMO_IDS:
                raise ValueError("未知示例")
            p.mkdir()
            try:
                if demo:
                    self._populate(p, demo)
                registry = json.loads(self.registry.read_text(encoding="utf-8"))
                registry[name] = demo
                tmp = self.registry.with_suffix(".tmp")
                tmp.write_text(json.dumps(registry), encoding="utf-8")
                tmp.replace(self.registry)
            except Exception:
                shutil.rmtree(p)
                raise
            return name

    def _populate(self, p, demo):
        src = SOURCE / "evals" / "tasks" / demo
        task = json.loads((src / "task.json").read_text(encoding="utf-8"))
        for rel, text in task.get("setup", {}).items():
            f = self.contained(p, rel)
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(text, encoding="utf-8")
        (p / "_check.py").write_bytes((src / "_check.py").read_bytes())
        (p / "任务说明.txt").write_text(task["task"], encoding="utf-8")

    def reset(self, name, confirmation):
        if confirmation != name:
            raise ValueError("需再次输入项目名确认重置")
        with self.lock:
            self.require_idle(name)
            registry = json.loads(self.registry.read_text(encoding="utf-8"))
            demo = registry.get(name)
            if demo not in DEMO_IDS:
                raise ValueError("只能重置由 Web 创建的预置示例")
            p = self.project(name)
            # rmtree 不跟随内部符号链接；根目录已单独检查。
            if p.exists():
                shutil.rmtree(p)
            p.mkdir()
            self._populate(p, demo)
        return {"ok": True}

    def list(self):
        out = []
        with self.lock:
            registry = json.loads(self.registry.read_text(encoding="utf-8"))
            for raw in sorted(self.root.iterdir()):
                try:
                    p = self.project(raw.name)
                    if not p.is_dir():
                        continue
                    sessions = self.contained(p, "sessions")
                    count = len(list(sessions.glob("session-*.jsonl"))) if sessions.exists() else 0
                    demo = registry.get(p.name)
                    task = ""
                    if demo in DEMO_IDS:
                        task = json.loads((SOURCE / "evals/tasks" / demo / "task.json").read_text(encoding="utf-8"))["task"]
                    out.append({"path": p.name, "name": p.name, "sessions": count,
                                "last": "—", "task": task, "demo": demo in DEMO_IDS})
                except (ValueError, OSError):
                    continue
        return out

    def _reap(self):
        for name, (_, engine) in list(self.leases.items()):
            if not engine.running():
                self.leases.pop(name, None)

    def require_idle(self, name):
        self._reap()
        if name in self.leases:
            raise ValueError("该项目有运行中的引擎，请先停止再操作")

    def acquire(self, name, owner, engine, max_engines):
        with self.lock:
            self._reap()
            old = self.leases.get(name)
            if old and old[1] is not engine:
                raise ValueError("该项目已被另一个会话占用，请先停止旧会话")
            if not old and len(self.leases) >= max_engines:
                raise ValueError("运行引擎已达上限，请先停止旧会话")
            self.leases[name] = (owner, engine)

    def release(self, name, engine):
        with self.lock:
            old = self.leases.get(name)
            if old and old[1] is engine:
                self.leases.pop(name, None)
