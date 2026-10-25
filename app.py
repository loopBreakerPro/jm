"""pi 桌面版：pywebview 窗口驱动 CLI 引擎（agent.py / team.py 子进程），零改引擎。

用法:
  python app.py                      # 开发模式打开窗口
  pi.exe                             # PyInstaller 打包后双击即用
  pi.exe --pi-cli agent [args...]    # 内部：以 CLI 模式运行引擎（打包版子进程走这里）

打包（产物 dist/pi.exe，双击可用，无需装 Python）:
  pip install -r requirements-desktop.txt
  pyinstaller --onefile --windowed --name pi app.py

版本更新: config.VERSION 与 GitHub Releases 最新 tag 对比（窗口内"检查更新"）；
发新版 = 提交代码后打 tag、构建新 exe、发布 Release。
"""
import json
import os
import subprocess
import sys
import threading
import time
import webbrowser
from collections import deque
from pathlib import Path

BASE_DIR = Path(sys.executable).parent if getattr(sys, "frozen", False) \
    else Path(__file__).resolve().parent

import config

try:
    import tools as _tools                       # 复用杀进程树
except Exception:
    _tools = None

_APPROVAL_MARK = "[y/N]"


class AgentProcess:
    """以子进程方式驱动 CLI 引擎；流式收集输出行，识别审批提示。"""

    def __init__(self, mode: str, cwd: Path):
        self.mode = mode                          # "agent" | "team"
        self.cwd = Path(cwd)
        self.proc = None
        self.lines = deque(maxlen=4000)
        self.cursor = 0
        self.awaiting = False
        self.lock = threading.Lock()

    def _argv(self):
        if getattr(sys, "frozen", False):
            argv = [sys.executable, "--pi-cli", self.mode]
        else:
            argv = [sys.executable, "-u", str(BASE_DIR / f"{self.mode}.py")]
        if getattr(self, "_resume_file", None):
            argv += ["--resume", self._resume_file]
            self._resume_file = None
        return argv

    def start(self):
        if self.proc and self.proc.poll() is None:
            return False
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}
        self.proc = subprocess.Popen(
            self._argv(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, encoding="utf-8",
            errors="replace", cwd=self.cwd, env=env)
        threading.Thread(target=self._pump, daemon=True).start()
        return True

    def _pump(self):
        try:
            for line in self.proc.stdout:
                with self.lock:
                    self.lines.append(line.rstrip("\n"))
                    if _APPROVAL_MARK in line:
                        self.awaiting = True
        except Exception:
            pass
        finally:
            with self.lock:
                if self.lines and self.lines[-1] != "(引擎已退出)":
                    self.lines.append("(引擎已退出)")
                self.awaiting = False

    def send(self, text: str):
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.stdin.write(text + "\n")
                self.proc.stdin.flush()
            except Exception:
                return False
            with self.lock:
                self.lines.append(f"> {text}")
                self.awaiting = False
            return True
        return False

    def drain(self):
        with self.lock:
            snapshot = list(self.lines)
        out, self.cursor = snapshot[min(self.cursor, len(snapshot)):], len(snapshot)
        return out

    def running(self):
        return bool(self.proc and self.proc.poll() is None)

    def stop(self):
        if self.proc and self.proc.poll() is None:
            if _tools is not None:
                _tools._kill_tree(self.proc.pid)
            else:
                self.proc.kill()
            try:
                self.proc.wait(timeout=5)
            except Exception:
                pass
        return not self.running()


class Api:
    """pywebview JS 桥。"""

    def __init__(self):
        self.ap = None
        self.workdir = BASE_DIR

    # ---- 引擎控制 ----
    def env_check(self):
        """GUI 启动自检：缺 Key 时给出可读指引，而不是让引擎静默退出。"""
        return {"has_key": bool(config.API_KEY),
                "base_dir": str(BASE_DIR)}

    def pick_folder(self):
        import webview
        paths = webview.create_file_dialog(webview.FOLDER_DIALOG)
        if paths:
            self.workdir = Path(paths[0])
        return str(self.workdir)

    def workdir_info(self):
        return {"path": str(self.workdir)}

    def ensure(self, mode):
        if self.ap is None or self.ap.mode != mode:
            self.ap = AgentProcess(mode, self.workdir)
        self.ap.cwd = self.workdir
        self.ap.start()
        return True

    def send(self, text):
        if self.ap is None:
            return {"ok": False, "msg": "引擎未启动"}
        ok = self.ap.send(text)
        return {"ok": ok, "msg": "" if ok else "引擎未运行"}

    def poll(self):
        if self.ap is None:
            return {"lines": [], "running": False, "awaiting": False}
        return {"lines": self.ap.drain(),
                "running": self.ap.running(),
                "awaiting": self.ap.awaiting}

    def stop(self):
        return self.ap.stop() if self.ap else True

    # ---- 会话管理 ----
    def list_sessions(self):
        """列出工作目录下的历史会话（最新在前）。"""
        d = self.workdir / "sessions"
        out = []
        if d.exists():
            for f in sorted(d.glob("session-*.jsonl"),
                            key=lambda p: p.stat().st_mtime, reverse=True)[:30]:
                try:
                    meta = json.loads(f.read_text(encoding="utf-8").splitlines()[0])
                    n_lines = sum(1 for _ in open(f, encoding="utf-8"))
                    out.append({"file": str(f), "name": meta.get("name", "agent"),
                                "model": meta.get("model") or "", "lines": n_lines,
                                "mtime": time.strftime("%m-%d %H:%M",
                                                       time.localtime(f.stat().st_mtime))})
                except Exception:
                    continue
        return out

    def load_session(self, file):
        """把选定会话载入引擎：--resume <file>（重放为分叉会话，原文件不动）。"""
        if not Path(file).exists():
            return {"ok": False, "msg": "会话文件不存在"}
        self.ap = AgentProcess(self.ap.mode if self.ap else "agent", self.workdir)
        self.ap._resume_file = file          # start() 时作为首条输入喂给引擎
        self.ap.start()
        return {"ok": True}

    def new_session(self):
        """放弃当前会话，下次发任务时引擎全新启动。"""
        if self.ap:
            self.ap.stop()
        self.ap = None
        return {"ok": True}

    # ---- 版本与更新 ----
    def version(self):
        return config.VERSION

    @staticmethod
    def _github_token():
        """私有仓库需要凭据：从本机 git 凭据管理器取（禁用交互，防弹窗）。"""
        try:
            env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}
            out = subprocess.run(["git", "credential", "fill"],
                                 input="protocol=https\nhost=github.com\n",
                                 capture_output=True, text=True, timeout=10, env=env)
            for line in out.stdout.splitlines():
                if line.startswith("password="):
                    return line.split("=", 1)[1]
        except Exception:
            pass
        return None

    def check_update(self):
        import urllib.request
        url = "https://api.github.com/repos/zzq-p/jm/releases/latest"
        for token in (None, self._github_token()):     # 匿名 → 本机凭据（私有仓库）
            try:
                headers = {"User-Agent": "pi", "Accept": "application/vnd.github+json"}
                if token:
                    headers["Authorization"] = f"token {token}"
                req = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(req, timeout=10) as r:
                    rel = json.load(r)
                tag = (rel.get("tag_name") or "").lstrip("v")
                if not tag:
                    return {"status": "none", "msg": "尚无发布版本（首个 Release 待发布）"}
                if tag == config.VERSION:
                    return {"status": "latest", "msg": f"已是最新版本 v{config.VERSION}"}
                return {"status": "update",
                        "msg": f"发现新版本 v{tag}（当前 v{config.VERSION}）",
                        "url": rel.get("html_url", "")}
            except Exception as e:
                last = f"{type(e).__name__}: {getattr(e, 'code', '')}".strip(": ")
                continue
        return {"status": "error",
                "msg": f"检查更新失败（{last}）；私有仓库需本机已登录 GitHub"}


HTML = """<!DOCTYPE html>
<html lang="zh"><head><meta charset="utf-8">
<style>
  :root { --bg:#101418; --panel:#171d24; --line:#232c36; --fg:#d7dee7; --dim:#8b98a5;
          --acc:#4da3ff; --warn:#ffb454; --ok:#7ee787; }
  * { box-sizing:border-box; margin:0; }
  body { background:var(--bg); color:var(--fg);
         font-family:"Segoe UI","Microsoft YaHei",sans-serif; height:100vh;
         display:flex; flex-direction:column; }
  header { display:flex; align-items:center; gap:10px; padding:10px 14px;
           background:var(--panel); border-bottom:1px solid var(--line); }
  header b { font-size:15px; } .v { color:var(--dim); font-size:12px; }
  select,button { background:#1d2630; color:var(--fg); border:1px solid var(--line);
                  border-radius:6px; padding:6px 12px; cursor:pointer; font-size:13px; }
  button:hover { border-color:var(--acc); }
  #main { flex:1; display:flex; overflow:hidden; }
  #side { width:210px; background:var(--panel); border-right:1px solid var(--line);
          display:flex; flex-direction:column; }
  #side .hd { display:flex; align-items:center; justify-content:space-between;
              padding:8px 10px; border-bottom:1px solid var(--line); font-size:12.5px; }
  #side .hd button { padding:3px 8px; font-size:12px; }
  #sess { flex:1; overflow-y:auto; }
  .s-item { padding:7px 10px; border-bottom:1px solid var(--line); cursor:pointer;
            font-size:12px; }
  .s-item:hover { background:#1d2630; }
  .s-item .t { color:var(--fg); overflow:hidden; text-overflow:ellipsis;
               white-space:nowrap; }
  .s-item .m { color:var(--dim); font-size:11px; margin-top:2px; }
  #chat { flex:1; display:flex; flex-direction:column; overflow:hidden; }
  #folder { color:var(--dim); font-size:12px; flex:1; overflow:hidden;
            text-overflow:ellipsis; white-space:nowrap; direction:rtl; text-align:left;}
  #log { flex:1; overflow-y:auto; padding:12px 14px; font:12.5px/1.65 Consolas,monospace;
         white-space:pre-wrap; word-break:break-all; }
  #log .in { color:var(--acc); } #log .err { color:var(--warn); }
  #bar { display:flex; gap:8px; padding:10px 14px; background:var(--panel);
         border-top:1px solid var(--line); align-items:center; }
  #status { font-size:12px; color:var(--dim); min-width:70px; }
  #status.run { color:var(--ok); }
  #input { flex:1; background:#0d1117; color:var(--fg); border:1px solid var(--line);
           border-radius:8px; padding:9px 12px; font-size:13.5px; resize:none;
           height:42px; }
  #approve { display:none; gap:8px; padding:8px 14px; background:#2a2113;
             border-top:1px solid #5a4a1f; align-items:center; }
  #approve span { color:var(--warn); font-size:13px; flex:1; }
  #approve button.y { border-color:var(--ok); color:var(--ok); }
  #approve button.n { border-color:#ff7b72; color:#ff7b72; }
</style></head><body>
<header>
  <b>pi · 编码智能体</b><span class="v" id="ver"></span>
  <select id="mode"><option value="agent">单智能体</option><option value="team">团队</option></select>
  <button onclick="pick()">选择文件夹</button>
  <button onclick="checkUpdate()">检查更新</button>
  <span id="folder" title=""></span>
</header>
<div id="main">
  <div id="side">
    <div class="hd"><span>历史会话</span><button onclick="newSess()">＋新会话</button></div>
    <div id="sess"></div>
  </div>
  <div id="chat">
    <div id="log"></div>
    <div id="approve"><span>⚠ 引擎在等待操作审批（危险命令 / 测试文件 / 依赖变更）</span>
      <button class="y" onclick="answer('y')">批准</button>
      <button class="n" onclick="answer('n')">拒绝</button></div>
    <div id="bar">
      <span id="status">空闲</span>
      <textarea id="input" placeholder="输入任务，Enter 发送（Shift+Enter 换行）…"></textarea>
      <button onclick="stopAll()">停止</button>
      <button onclick="send()">发送</button>
    </div>
  </div>
</div>
<script>
let awaiting = false;
let stick = true;                              // 用户是否贴着底部（决定是否自动滚动）
const log = document.getElementById('log');
log.addEventListener('scroll', ()=>{
  stick = log.scrollHeight - log.scrollTop - log.clientHeight < 40;
});
function add(lines){ if(!lines.length) return;
  for(const l of lines){ const d=document.createElement('div');
  if(l.startsWith('> ')) d.className='in'; log.appendChild(d); d.textContent=l; }
  if(stick) log.scrollTop = log.scrollHeight; }   // 上滑阅读历史时不拽回底部
function setStatus(r){ const s=document.getElementById('status');
  s.textContent = awaiting?'待审批':(r?'运行中':'空闲'); s.className = r?'run':''; }
async function tick(){ try{ const r = await pywebview.api.poll();
  awaiting = r.awaiting; add(r.lines); setStatus(r.running);
  document.getElementById('approve').style.display = r.awaiting?'flex':'none';
  }catch(e){} }
async function send(){ const t = document.getElementById('input');
  const text = t.value.trim(); if(!text) return;
  stick = true;                                // 自己发言时回到最新
  if(!awaiting){ await pywebview.api.ensure(document.getElementById('mode').value); }
  await pywebview.api.send(text); t.value=''; tick(); }
async function answer(c){ await pywebview.api.send(c); }
async function refreshSessions(){
  const list = await pywebview.api.list_sessions();
  const box = document.getElementById('sess'); box.innerHTML='';
  for(const s of list){
    const d = document.createElement('div'); d.className='s-item';
    d.innerHTML = '<div class="t"></div><div class="m"></div>';
    d.children[0].textContent = `${s.name} · ${s.lines}条`;
    d.children[1].textContent = `${s.mtime} ${s.model}`;
    d.onclick = ()=>loadSess(s.file);
    box.appendChild(d);
  }
}
async function loadSess(file){
  log.innerHTML=''; stick = true;
  const r = await pywebview.api.load_session(file);
  add([r.ok ? '[已载入会话（分叉副本，原会话不动）]' : '[载入失败] ' + r.msg]);
}
async function newSess(){
  await pywebview.api.new_session();
  log.innerHTML=''; stick = true;
  add(['[新会话] 引擎将在下一条任务发送时启动。']);
  refreshSessions();
}
async function pick(){ const p = await pywebview.api.pick_folder();
  document.getElementById('folder').textContent = p;
  document.getElementById('folder').title = p; add(['[已切换工作目录] ' + p]); }
async function checkUpdate(){ const r = await pywebview.api.check_update();
  add(['[更新] ' + r.msg]);
  if(r.status==='update' && r.url){ if(confirm(r.msg + '\\n\\n前往下载页？')) window.open(r.url); } }
function stopAll(){ pywebview.api.stop().then(()=>add(['[已停止当前引擎进程树]'])); }
document.getElementById('input').addEventListener('keydown', e=>{
  if(e.key==='Enter' && !e.shiftKey){ e.preventDefault(); send(); } });
window.addEventListener('pywebviewready', async ()=>{
  document.getElementById('ver').textContent = 'v' + await pywebview.api.version();
  const w = await pywebview.api.workdir_info();
  document.getElementById('folder').textContent = w.path;
  const e = await pywebview.api.env_check();
  if(!e.has_key) add(['[配置缺失] 未找到 API_KEY：请把 .env 放到本程序同目录（'
    + e.base_dir + '），可从 .env.example 复制后填入密钥，然后重启本程序。']);
  else add(['就绪。先"选择文件夹"定位到你的项目，然后输入任务。']);
  setInterval(tick, 400);
  setInterval(refreshSessions, 3000);
  refreshSessions();
});
</script></body></html>"""


def run_window():
    import webview
    api = Api()
    webview.create_window(f"pi · 编码智能体 v{config.VERSION}", html=HTML,
                          js_api=api, width=1100, height=780, min_size=(820, 560))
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
    if "--pi-cli" in argv:                        # 打包版子进程入口
        argv = [a for a in argv if a != "--pi-cli"]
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
