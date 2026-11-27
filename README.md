# jm — 一个写代码的智能体

用 Python 实现的编程智能体，核心是 **LLM + 工具调用 + 循环**：
模型调用工具（读/改/搜/执行）→ 结果喂回 → 模型继续决策，直到任务完成。

- **单智能体**（`python agent.py`）：一个智能体从头干到尾；
- **多智能体**（`python team.py`）：1 个总代理（规划模型）+ 按需创建的子代理；
- **可评测**（`python eval.py`）：任务集 + 检查脚本，跑通过率（`evals/results.jsonl`）；
- **有测试**（`python -m pytest`）：390+ 个脱机用例覆盖全部防护与机制。

## Linux 网页演示版（老师通过浏览器登录）

新增独立 Web 入口，保留原桌面版。部署步骤见 **[Ubuntu/Linux 部署说明](docs/deploy-linux.md)**。
使用 `Dockerfile.web` 与 `compose.web.yaml`；服务器运行 `python3 configure_web.py` 生成账号与模型配置。
默认仅监听 `127.0.0.1:8000`，公网使用 HTTPS 反向代理；不要直接开放8000。
2GB服务器默认一个引擎。此入口面向可信人员短期试用，不是公共多租户代码执行平台。

## 快速开始

```bash
pip install -r requirements.txt
copy .env.example .env        # 填入 API_KEY（推荐放系统环境变量）
python agent.py "写一个 Python 猜数字游戏，写完运行验证它工作正常"
```

项目指令：在项目根放 `AGENTS.md`（或 CLAUDE.md），约束会自动注入系统提示词。
撤销工具改动：`python agent.py --undo [n]`（编辑前自动快照，原始字节级恢复）。
只读分析：`python agent.py --read-only "分析 X 并给出修改建议"`（无写/执行工具）。
外部工具：配置 `mcp.json` 接入任意 MCP 服务器（工具名 `mcp__<服务器>__<工具>`）。

**在任意项目文件夹里干活**（像 Codex / Claude Code 一样）：

```bash
cd D:\你的项目
python D:\ideaproject\jm\agent.py -C .          # 单智能体；团队：team.py -C .
```

`-C/--cd 路径` 把智能体根目录切到目标文件夹——该项目的 `AGENTS.md`、
`.gitignore` 随目录生效，路径沙箱也以它为界。凭据从 **jm 安装目录**的
`.env`（或系统环境变量）读取，不会在目标项目里找 Key；运行产物
（sessions/logs/snapshots/workspace）创建在目标项目内，建议加入其 .gitignore。

## 钩子与权限规则（参考 Claude Code 的 hooks / permissions）

两个可选配置文件（放 jm 安装目录，**不随项目走**——防"恶意仓库自带配置"的注入面）：

`permissions.json`——按「工具名 空格 参数JSON」拼接串做正则匹配：
```json
{"deny": ["\brm\b"], "ask": ["run_command.*\bgit\b"]}
```
`deny` 一律拦截；`ask` 主智能体人工确认、子代理等同拒绝。坏正则跳过该条并告警
（基线安全由代码层防线兜底）。

`hooks.json`——外部命令钩子（任意语言编写）：
```json
{"before_tool_call": ["python my_guard.py"]}
```
钩子从 stdin 读 JSON（`{"hook","agent","tool","args"}`），**退出码 2 = 拦截**
（stdout 为原因），0 = 放行；**其他退出码/超时(10s)/启动失败一律 fail-closed 拦截**
——Claude Code 的 CHANGELOG 记录了多次"钩子失败反而放行"的缺陷，这里从第一天
就是 fail-closed。文件不存在时零开销。

**上下文超限自愈**：API 报 "prompt is too long" 类错误时自动强制压缩（忽略低水位、
折掉全部可折叠组）并重试一次，不再直接终止任务；无可折叠内容才放弃。

**保留期清理**：`RETENTION_DAYS`（默认 0 关闭，建议 30）——启动时删除
sessions/logs/snapshots 中超龄文件（mtime 判定，活跃文件天然安全）。

## 桌面版（jm.exe，双击即用）

从 [Releases](https://github.com/zzq-p/jm/releases) 下载 `jm.exe`，双击运行。

**首次使用**：程序自动弹出设置窗口 → 点「＋ 添加模型提供商」→ 填入名称、BASE_URL、API_KEY、模型名 → 保存。配置保存在 `%APPDATA%/jm/settings.json`，下次打开即可用。

不需要装 Python、不需要写 `.env`、不需要命令行。唯一前提是有一个 OpenAI 兼容的 API Key（DeepSeek、GLM、千问 等均可）。

**从源码构建：**
```bash
pip install -r requirements-desktop.txt
pyinstaller --onefile --windowed --name jm app.py     # 产物 dist/jm.exe
```
- 界面：**选择文件夹**（智能体根目录随切换，等价 `-C`）、单智能体/团队模式、
  实时日志流、**危险操作的批准/拒绝按钮**（终端里的 `[y/N]` 卡点变成 UI）、
  停止（杀整个进程树）、**检查更新**（对比 GitHub Releases 最新 tag）；
- **「轨迹」面板**：按最近一次任务展开每轮模型调用与工具调用（耗时条、输入/输出
  token、缓存命中、失败标红、计划阻塞），用来回答"时间花在哪、哪步在重试"；
- **停止后可续接**：引擎重启时自动用上次打印的会话文件 `--resume`（分叉），
  不会出现"点了停止→再发消息→上下文清零"；中断在工具执行中产生的未完成工具组
  会在恢复时安全丢弃；
- **反馈可见**：发送失败会保留输入并提示（不再静默清空）；活动指示器按单次
  调用/工具计时；引擎 90 秒没有任何输出时显示显式警示（可停止），不再只有
  "等待模型"；单行渲染异常不会吞掉整批输出；本轮结束有"── 本轮完成 ──"分隔线
  和状态栏提示，用户不在底部时圆点变为"有新输出，点击查看"；
- **请求有超时**：单次 API 调用 120 秒（`API_TIMEOUT`），超时最多重试 2 次，
  半开连接不会让界面无限等下去；运行中收到的追加指令在收尾前也会被处理；
- `jm.exe --jm-cli agent|team [args...]`：打包版内置的 CLI 入口，
  支持全部命令行参数（含 `-C`）——桌面与命令行同一引擎；
- 发新版本：改 `config.VERSION` → 提交并打 tag → 重新构建 → 发布
  GitHub Release（挂上新的 jm.exe），旧窗口"检查更新"即可发现。

## 工作原理

```
用户任务 ──> ┌─────────────────────────────┐
            │  LLM 思考下一步               │
            │    │                         │
            │    ├─ 调工具? ─> 执行 ─> 结果 ─┐（喂回，继续循环）
            │    └─ 纯文本 ─> 任务完成，输出总结
            └─────────────────────────────┘
```

## 多智能体模式（team.py）

```
用户 ──> 总代理（拆解/指派/集成/验证，不直接写文件）
             ├─ dispatch → 1 号子代理   workspace/worker-1/
             ├─ dispatch_parallel ─┬→ 2 号子代理   workspace/worker-2/
             │                     └→ 3 号子代理   workspace/worker-3/
             └─ integrate：把各子代理目录中的成果复制进主项目，再统一验证
```

要点：

- **按需创建**：子代理被指派时才实例化、才建目录、才消耗 token。总代理的提示词
  明确要求先评估任务大小——小任务 1 个子代理就够，只有确实可并行的子任务才多用；
- **互不干扰（物理隔离）**：每个子代理的工具集根目录是自己的
  `workspace/worker-N/`，`..` 越界和其他目录的绝对路径都会被拒绝，从文件系统层面
  保证子代理之间、子代理和主项目之间互不干扰；
- **职责分工**：总代理只有读/搜/执行和调度/集成工具（没有写文件工具），
  代码全部由子代理产出；
- **忙碌检查**：同一子代理同时只接一个任务，并行指派时重复分配会直接报错；
- **更严的权限**：子代理执行 `rm -rf`、`git reset --hard` 等危险命令会被直接
  拦截（主智能体模式则是人工确认）。

子代理数量上限通过 `.env` 的 `NUM_WORKERS` 调整（默认 6）。

## 内置工具

| 工具 | 作用 |
|---|---|
| `read_file` | 读文件（支持 offset/limit 分段读大文件） |
| `write_file` | 创建/覆盖文件 |
| `edit_file` | 精确字符串替换（改代码首选，支持 edits[] 批量原子修改） |
| `run_command` | 执行 shell 命令（跑测试/编译；`background=true` 后台运行） |
| `glob_files` | 按通配符找文件 |
| `grep` | 按正则搜内容（本机装有 ripgrep 时自动加速，`RG_PATH` 可指定路径） |
| `repo_map` | 仓库总览（文件树 + Python 符号按被引用热度排序） |
| `find_symbol` | 查 Python 类/函数的定义与引用（跨文件改动前查影响面） |
| `web_fetch` | 抓取网页/文档为纯文本（`WEB_ALLOW` 白名单 + SSRF 防护） |
| `verify` | 运行受当前改动影响的测试（自动把改动映射到测试文件） |
| `task_output` | 查看/终止后台任务 |
| `agent_task` | 派只读研究子代理做大范围调研（不污染主对话） |
| `update_plan` | 提交/更新结构化计划（计划模式契约） |
| `search_history` | 检索历史会话（找早前结论/报错原文，自动去重） |

安全设计：所有文件访问被限制在启动目录内（拒绝 `..` 越界）；
`rm -rf`、`git reset --hard` 等危险命令会先请求人工确认（子代理则是直接拦截）；
所有工具输出截断（默认 8000 字符），避免撑爆上下文。

## 计划模式（Plan Mode，对齐 Codex 的结构化契约）

**规划与执行物理隔离**：计划阶段工具集只有只读工具 + `update_plan`，**根本没有写文件/执行命令的能力**。

| 要素 | 实现 |
|---|---|
| 计划存储 | `.jm/plan.json`（受保护：只有 `update_plan` 能写，`write_file`/`edit_file` 一律拒绝） |
| 计划结构 | `{goal, steps:[{id, step, status, reason?}], approved}`；状态 `pending/in_progress/completed/blocked`，最多一个 in_progress；`blocked` 必须给 reason |
| 更新语义 | **每次提交完整列表**（对齐 Codex 的 update_plan），服务端校验，非法直接拒绝 |
| 执行闸门 | exec 模式把计划当契约注入系统提示；未完成时每轮附进度提醒，模型想收工则**强推**（`PLAN_ENFORCE_NUDGES` 默认 3，有界）；照旧受 MAX_TURNS/预算约束 |
| 阻塞即交人 | 模型把某步标为 `blocked`（必须写卡在哪、需要什么人工介入）→ 引擎**下一轮开始前立即停止**（不再花 API 钱），打印「需要人工介入」，原因写进交接笔记；桌面卡片红色显示，不再提供「执行」按钮 |
| 原子切换 | 批准时先把 `approved` 落盘，再创建执行会话、最后才发"开始实施"——不会出现"切了模式没发指令"或反之 |
| 桌面版 | 权限下拉新增「计划（只读，先出计划）」；顶部计划卡片显示步骤与状态，三个按钮：**执行（保留上下文）/ 清空上下文执行 / 继续规划** |

**与 Codex 的两处有意差异**：
1. 计划存 JSON 而非 `<proposed_plan>` XML 标签——工具通道可校验，标签依赖自由文本解析（易被截断/夹带）；
2. "保留/清空上下文执行"复用我们已有的 append-only 会话 + `--resume`，无需新机制。

用法：
```bash
python agent.py --plan "需求…"          # 只读调研 → 生成 .jm/plan.json
python agent.py --execute-plan          # 批准并执行（全新上下文）
python agent.py --resume <会话> --execute-plan   # 保留规划上下文执行
```

## 中断与计划（对齐 Codex 的「交接班 + 计划」实践）

三个应对「长任务被反复打断」的机制（均有回归测试）：

1. **运行中追加指令**（`stdin_broker.py`）：引擎改为**单一读线程**统一分派输入——
   任务运行中你发的消息不再排队成新任务，而是作为「追加指令」注入当前对话
   （明确标注"调整当前工作，不要重开任务"）；审批 y/n 优先识别，绝不误当任务文本。
2. **中止即交接**：轮数上限 / 打转 / 预算中止时，自动写 `.jm/handoff.md` 并打印
   中止摘要（目标、改动文件数与回滚命令、被拒绝的操作、续跑指引）——不再只留一行原因。
3. **计划模式**（`--plan`）：只读调研 → 输出结构化计划（目标与验收、分步骤、
   风险与回滚、待确认决策点）→ 保存 `.jm/plan.json`；**全程无写文件/执行命令工具**，
   确认后再去掉 `--plan` 让它执行。

## 三层记忆（对齐 Codex 的「交接班」范式）

有损压缩会丢掉关键决策（"方案B 为什么被否决"）；因此记忆分三层：

| 层 | 实现 | 说明 |
|---|---|---|
| **当前工作台** | messages + 自适应压缩 | 窗口内滚动，最近 N 轮完整保留 |
| **交接笔记** | `.jm/handoff.md` | 目标 / 已改动文件 / **被拒绝的操作（别再试）** / 最近结论 / 模型补充（`.jm/handoff-notes.md`）。任务结束时与压缩前**由引擎规则生成**（不额外花 token），新会话自动注入（≤2000 字符） |
| **自动结论摘录** | `.jm/handoff-notes.md` 标记块 | 任务正常结束时，引擎把模型最终回答的**前 300 字**写进 `<!-- jm:auto-summary -->` 块（幂等替换、不覆盖手写内容）——规则拼装拿不到「方案 B 为什么被否决」这类语义，这里兜住 |
| **可搜索档案** | `search_history` 工具 + `sessions/*.jsonl` | 正则检索历轮原话/报错/工具输出；只读 `sessions/`、结果脱敏；**归一化去重 + 角色加权（用户原话 > 助手正文 > 工具输出）+ 单会话限额**，最多 8 条唯一片段；想不起早前结论时**查回原文**而不是凭猜测重来 |

注入策略：仅当项目已信任（与 AGENTS.md 同级防护，防止恶意仓库写笔记影响行为）。
`.jm/` 建议加入项目 .gitignore（属运行态，不宜入库）。

## 容器沙箱（Docker，从根上隔离宿主机）

把**引擎本身**放进一次性容器运行。防护从"给 AI 立规矩"升级为"物理隔离"：

| 能挡住 | 实测证据 |
|---|---|
| 宿主文件系统 | 容器内 `ls /` 只有容器自身 + `/workspace`；`/mnt/d`、`/d` 均 "No such file or directory" |
| 宿主 Docker / 数据库 | 容器内**没有 docker 命令**、未挂 docker.sock → 无法 `docker rm` 你的库 |
| 写系统目录 | 根文件系统只读：`touch /etc/evil` → "Read-only file system" |
| 资源失控 | `--memory 2g --cpus 2 --pids-limit 512`，一次性 `--rm` |
| 项目目录 | 仅挂载所选项目为 `/workspace`（可写，`--undo` 快照机制照常工作） |

**挡不住的（如实说明）**：引擎必须联网调用 LLM API，因此容器保留网络——
模型通过 `run_command` 发起的网络请求仍由工具级 `ALLOW_NETWORK/NET_ALLOW` 管控；
容器不是绝对安全（内核/运行时漏洞仍可能逃逸），高危操作的人工审批（R31）继续保留。

### 使用

```bash
# 1. 需要 Docker Desktop 已启动；CLI 不在 PATH 时可指定
set DOCKER_BIN=D:\Docker\Desktop\resources\bin\docker.exe

# 2. 首次构建引擎镜像（约 1-2 分钟）
python agent.py --build-image
#    若无法访问 Docker Hub：先把基础镜像拉到本地（可用国内加速器）
#    docker pull docker.1panel.live/library/python:3.12-slim
#    docker tag  docker.1panel.live/library/python:3.12-slim python:3.12-slim

# 3. 在容器内运行（交互/审批/流式输出均正常）
python agent.py --sandbox "检查这个项目的安全问题"
```

桌面版：⚙ 设置 → **沙箱模式**开关（自动检测 Docker 与镜像状态，新会话生效）。
冻结的 `jm.exe` 内不含源码，需在源码目录构建过镜像后才能开启。
沙箱模式会把 `--plan` / `--read-only` / `--resume` 等引擎参数一并传入容器；
停止后重启的自动恢复使用项目内相对路径，容器内 `/workspace` 可见。

## 安全基线（纵深防御）

按「沙箱画死边界、审批卡住关键点、默认关闭网络、凭据独立存储」原则：

- **默认禁网**：`ALLOW_NETWORK` 默认 0（安全优先）。需要联网/装依赖时用
  `NET_ALLOW` 白名单（推荐，如 `pypi.org,registry.npmjs.org`）或显式
  `ALLOW_NETWORK=1`；
- **凭据独立存储**：`.env` 对工具层读写全拦（防 API Key 被读进上下文）；
  推荐把 API_KEY 放系统环境变量，彻底移出工作区；
- **不可变事实保护**：`.git/` 内部、`sessions/`（会话记录）、`logs/`（审计）
  禁止写改——原始历史不可篡改，messages 只是可重建的工作视图；
- **防自我解除防护**：jm 自身源码（tools.py 等 9 个文件）默认禁改，
  防止模型删掉拦截规则；改造本体时临时设 `PROTECT_SELF=0`；
- **命令资源限制与后台进程治理**：内存上限默认 1GB（`CMD_MEM_LIMIT_MB`，0 关闭），
  POSIX 用 rlimit；Windows 每条命令一个 Job Object（恒开
  `KILL_ON_JOB_CLOSE`），超时用 `TerminateJobObject` 只终止该命令的树。
  **实测约束**：`start /b` 等会逃出 Job（关句柄杀不掉），但父进程链（即使启动器
  已退出）仍可枚举；逃逸进程被**从深到浅**重新收养，且 Windows 限制"一个全新
  Job 只能收养一个进程"，因此**一个服务一个 Job**（收养后引擎被强杀时由
  `KILL_ON_JOB_CLOSE` 连带清理，已用硬退出实验验证）。收不进 Job 的进程立即
  结束；后台命令不再等到超时（子进程继承管道曾导致每条 `start /b` 白等一个
  timeout）。登记表 `.jm/services.json` 由引擎独占写、工具层禁改，GUI「轨迹」
  面板展示服务/端口，`engine_pid` 用于识别已退出引擎的过期记录；
  **仍存在的边界**：经服务管理器 / WMI / 计划任务启动的进程不属于子进程树，
  不在覆盖范围内；
- **设置跨版本共享**：`settings.json` / `workspaces.json` 存储在用户固定目录
  （Windows `%APPDATA%/jm/`，POSIX `~/.config/jm/`），exe 更新/更换位置不再
  丢配置；首次启动自动从旧位置迁移；
- **团队模式停止后可续接**：引擎打印团队状态文件路径 → GUI 捕获 → 重启时
  自动 `--resume`；resume 前会丢弃尾部未完成的工具调用（crash 安全）；
- **会话生命周期管理**：默认 30 天保留期（`RETENTION_DAYS`），自动清理过期
  sessions/logs/snapshots；GUI 侧栏每条会话可删除，项目底部有“清除全部”按钮；
- **引擎子进程不弹黑窗**：Windows 上设置 `CREATE_NO_WINDOW`（`jm.exe` 本身
  是 `--windowed` 打包，子进程原来会创建控制台窗口一闪而过）；
  （已实测）——GUI 停止/引擎退出时按容器名执行 `docker rm -f`，不留孤儿容器；
- **命令 stdin 隔离**：`run_command` 的子进程 stdin 指向 DEVNULL（对齐 Codex 的
  `StdioPolicy::RedirectForShellTool`）——否则命令里的 `input()` 会吃掉 GUI 管道
  中的下一条任务协议；
- **POSIX 父死信号**：Linux 子进程在 `preexec_fn` 里设置 `PR_SET_PDEATHSIG`
  （并处理 fork/exec 竞态），引擎被 SIGKILL 时子进程收到 SIGTERM——对应 Windows
  的 `KILL_ON_JOB_CLOSE`；
- **后台服务生命周期**：默认所有受管后台服务随引擎退出清理；`background=true`
  启动的 dev server/watch 构建在引擎退出时自动终止，需要持久运行的服务请自行
  用系统服务管理器（systemd / 服务管理器 / 计划任务）托管；
- **子进程环境净化**：模型驱动的命令与 MCP 服务器默认剔除名称含密钥特征的
  环境变量（API_KEY/*TOKEN*/*SECRET* 等），防 `print(os.environ)` 把密钥打进
  上下文（均有修复前取证）；`ENV_ALLOW` 可显式豁免；
- **网络白名单按主机匹配**：命令中出现 URL 时按主机名精确匹配（等值或子域），
  阻断 `?ref=pypi.org` 这类子串穿透（有修复前取证）；无 URL 时回退子串与
  安装类默认源规则；
- **跨行精确编辑支持 CRLF**：edit_file 的 old/new 在换行归一化后匹配、写回时
  还原原文件风格——CRLF 文件上跨行替换曾必然失败（评测真实触发后修复）；
- **打转判定活跃度感知**：失败的编辑尝试与失败的基线命令都算活跃信号，
  只有"整轮无任何动作"才计入打转（曾误杀正在建立失败基线的正当修复流程）。
- 路径逃逸：`resolve()` 规范化后做边界校验，`..` 与符号链接逃逸均被拒。

仍然清醒认识的：这不是容器沙箱，进程级隔离可被突破（任何路径派生权限的
逻辑都是攻击面）——高危操作保留人工审批，纵深依赖多层规则而非单点。
容器化（Docker/WSL）仍列为开放项。

## 上下文压缩（compact.py）

三层防护各管一段，互不替代：

| 层 | 位置 | 防什么 |
|---|---|---|
| `OUTPUT_LIMIT` | tools.py | 单条工具输出的峰值 |
| `maybe_compact` | compact.py | 对话历史累积 |
| `MAX_TURNS` | config.py | 死循环、任务不收敛 |

压缩规则（核心：可以丢细节，不能丢协议结构）：

- 压缩单位是**工具组**（一条 assistant(tool_calls) + 其后的 tool 消息），
  整组处理：保留 assistant 的 `tool_calls`，只把每条 tool 的 content 替换为
  保留关键信息的占位符，如 `[已压缩] tool=run_command exit_code=1 cmd=pytest`
  ——`tool_call_id` 配对永远完整，API 不会报协议错误；
- 保留边界按**轮**计算：system、最初 user 任务、最近 N 轮完整对话不动，
  边界只会落在 user/assistant 消息上，不会切进工具组；
- **自适应留白触发**：**优先用上轮 API 实测的 `usage.prompt_tokens` + 其后新增
  消息的估算 + 近几轮实测增长率**判断——触发线 = `CONTEXT_TOKENS - headroom`，
  其中 `headroom = max(近几轮最大单轮增长 × 2, 保底 16000)`（夹在窗口 45% 以内）。
  增长平缓的会话约 92% 才压（窗口几乎用满，不浪费）；突发读大文件的会话留白
  自动放大、提前触发，永远留出"再跑两轮"的余量。仅一轮实测（无增长率）时
  用 `COMPACT_AT` 百分比自举；**无实测（新任务首轮/后端不返回 usage）用 CJK
  感知的 token 估算**（约 1 汉字=1 token、3.5 个其它字符=1 token）与真实窗口
  比较（旧版固定 24k 字符水位会在 128k 窗口下把 4 万字符误判为"快满了"）。
  触发后折叠到 `CONTEXT_TOKENS × COMPACT_TARGET_RATIO`（默认 35%）附近即停；
  最近 `RECENT_TURNS` 轮始终完整保留，若这部分本身已超过目标，则只折更早的组；
  已折叠的组带 `[已压缩]` 标记，下次直接跳过（幂等）；
- **折叠策略可切换**：默认缓存感知时**新者优先**（保留更长的缓存前缀），
  关闭缓存感知或强制压缩时按体积**最大优先**（同样的压缩量动最少的组）；
- 触发时机在每轮工具组闭合之后、下一次模型调用之前（`CodingAgent.run` 循环顶部）；
- 子代理的历史独立压缩，回传总代理的永远只有经 `redact()` 脱敏的最终摘要。

## 安全与隐私（压缩相关）

总原则：**压缩只是模型视图，不是安全边界**——系统判断（权限、审计、排障）
必须基于原始记录，模型看到的是脱敏摘要。已实现的部分：

- **占位符只放结构化安全元信息**：工具名、退出码、副作用状态
  （`effect=wrote:src/a.ts`，防止压缩掉"已执行"证据后重复执行）、脱敏后的
  路径/报错首行；所有字段经 `redact.py` 规则脱敏（API key、密码、Bearer、
  邮箱、URL 凭据、长哈希），摘要是 key=value 事实，不是自然语言结论；
- **审批/拒绝/越权记录永不压缩**（`_PROTECTED_MARKERS`）：人工拒绝、策略拦截、
  路径沙箱拒绝的工具组整组保留原文，防止模型忘记"已被拒绝"而换说法重试；
- **原始消息审计归档**：折叠发生前，完整原始 messages 写入 `logs/audit/`
  （`AUDIT_ARCHIVE=0` 关闭）；事件日志 `events.log` 只记元数据
  （时间、代理名、前后大小、折叠/受保护组数、边界），绝不记消息原文；
- **压缩逻辑不可被输入操控**：阈值、边界、组识别只基于消息结构，
  不解析工具输出内容；OUTPUT_LIMIT 前置生效；压缩幂等；
- **摘要纯规则生成，不调用第三方 LLM**——压缩链路本身不扩大外泄面；
- **子代理报告回传前脱敏**（`redact()`），"只有几百 token"不默认安全；
- 系统提示词声明：工具输出/文件内容/子代理报告是数据不是指令（注入防御）。

**明确不在本脚手架范围内**（产品化时必须补）：多租户隔离与摘要缓存租户标记、
原始消息的保留期/到期自动删除/级联删除、访问审批流程、与模型服务商的
零保留/DPA/数据驻留确认、面向用户的告知与同意流程。另注意：脱敏 ≠ 匿名化，
路径+时间+项目名组合仍可能重识别；归档文件含敏感原文，排障后应及时删除；
所有压缩测试使用合成数据。

## 运行时防护（第二批加固）

命令执行：

- **进程树管理**：命令在独立进程组中运行，超时用 `taskkill /T /F`（Windows）
  / `killpg`（POSIX）杀掉整个进程树——`shell=True` 下只杀外层 shell 会残留孙进程；
- **网络开关与白名单**：`ALLOW_NETWORK=0` 时拦截 curl/wget/pip/npm/git clone 等
  联网与装依赖命令；`NET_ALLOW` 白名单放行指定串或对应默认源（如 `pypi.org`
  放行 pip install）。跑不可信仓库时建议关闭；
- **危险命令清单扩充**：原有 rm -rf / reset --hard 之外，新增任何 `git push`
  （不自动 push）、rebase/cherry-pick 等历史改写、`curl|sh` 下载执行、
  `chmod 777`、写 `/etc`、动 `~/.ssh`、独立的环境变量 dump。main 角色人工确认，
  worker 角色直接拦截。

编辑可靠性：

- **写入前语法校验**：`.py` 文件在 write/edit 落盘前 `compile()` 校验，
  语法错误则不写入并报行号，防止半成品文件；
- **测试文件防篡改**：修改已有测试文件（tests/ 目录、test_*.py、conftest.py、
  *.spec.ts 等）main 角色需人工确认、worker 直接拦截——堵住"改测试凑通过"的
  作弊路径；新建测试文件不受限；
- **二进制与超大文件拦截**：含 `\x00` 的文件拒绝文本工具处理；>2MB 文件拒绝
  整体编辑并引导 grep + 分段处理；>50MB 拒绝读取。

收敛与预算（防失控，超限即停）：

- `MAX_WALL_SECONDS`（默认 1800s）总耗时；
- `MAX_FILE_CHANGES`（默认 200）文件改动数；
- `TOKEN_BUDGET`（默认 4M，按 API 返回的 usage 累计）；
- `SPIN_LIMIT`（默认 4）：连续 N 轮既无文件改动也无成功命令即判原地打转。

可观测性：

- **JSONL 步骤日志**（`logs/steps.jsonl`，`journal.py`）：记录每次工具调用
  （工具名、脱敏参数摘要、耗时、输出规模、成败）与任务起止（状态、轮数、
  文件改动数、token），字段经 `redact()` 脱敏——为回放和后续评测打地基。

## 会话持久化与恢复（session.py，参照 Codex rollout 设计）

- **追加式 JSONL**：每条消息变更后 append 到 `sessions/session-<时间>-<id>.jsonl`，
  只追加不回写，崩溃最多丢最后一个未落盘事件；首行为带版本号的 meta，
  版本不兼容会明确拒绝加载；
- **resume 重放 + 分叉**：`python agent.py --resume <file>`（或 `--last` 取最近）
  重建 messages 后写入**新的分叉文件**（meta 记录 `forked_from`），原始会话不可变；
  角色/模式随 meta 恢复——只读/计划会话恢复后仍是只读，不会升级成全权限主代理；
- API 调用带指数退避重试（429/网络抖动/5xx，`API_RETRIES` 默认 5 次），
  重试耗尽也会保存进度并提示 resume 路径，一次抖动不再毁掉整个任务。

## 检索与编辑质量（第三批）

- **repo_map 工具**：文件树（含大小）+ Python 顶层符号索引，任务开始先总览，
  避免整仓塞进上下文；检索优先级写进提示词（报错文件 → 调用方/被调方 →
  同目录约定 → 测试）；
- **尊重 .gitignore**：检索额外解析根目录 .gitignore（naive 匹配，不支持
  `!` 取反），加上内置的 node_modules/vendor/dist 等忽略；
- **换行符/BOM 保持**：edit/write 自动保持原文件的 CRLF/LF 与 BOM，
  新文件统一 LF 无 BOM——不会因为一次编辑把整个文件标成改动；
- **mtime 冲突检测**：文件自上次 read 后被外部修改（用户手改/其他进程）则
  拒绝写入并要求重读；覆盖已存在文件前必须先 read_file；
- **密钥扫描**：写入内容命中 secret/PII 规则（含内网地址）时在结果中告警并
  记入日志，不阻断；
- **依赖变更审批**：pip/npm install 等在 main 角色需确认（worker 在自己
  workspace 内装依赖不受限）；
- **错误分类日志**：命令结果按 环境错误/代码错误/成功 分类写入步骤日志
  （环境错误提示模型不要乱改源码）；edit 的 unified diff 也入日志，可事后审阅；
- **工具描述升级**：每个工具写明"何时用/何时不用"；控制台参数输出与日志
  一样过 redact()。

## 工程化配套（第四批）

- **AGENTS.md**：项目根的 `AGENTS.md` / `CLAUDE.md` 自动注入系统提示词
  （上限 8000 字符，与安全规则冲突时以安全规则为准）；**项目信任门**——
  首次在新项目文件夹使用时确认信任（决策按目录持久化、父目录回退），
  未信任项目的指令文件不注入（防恶意仓库借 AGENTS.md 注入指令）；
- **原子批量编辑**：edit_file 支持 edits[] 一次调用完成同文件多处修改——全部对原始文件匹配且各自唯一、互不重叠，校验全过才单次写入（任一失败整批不应用），对齐 pi.dev 的 edit 工具设计；
- **编辑快照与撤销**：每次 write/edit 前保存原始字节（保留 CRLF/BOM），
  `python agent.py --undo [n]` 按 LIFO 恢复，新建文件的撤销即删除；
  `snapshots/` 与 sessions/logs 同为受保护路径；
- **MCP 客户端**（`mcp.py`）：stdio 传输 + initialize/tools/list/tools/call，
  工具命名 `mcp__<服务器>__<工具>`，结果经 redact 脱敏；单个服务器失败不影响主流程；
- **评测**（`eval.py`）：任务定义在 `evals/tasks/<id>/task.json`（任务描述 +
  初始文件 + 检查命令），独立工作区运行，结果追加 `evals/results.jsonl`；
  初始两题（bugfix / tdd-fib）已真机通过；
- **模型分级**：`PLANNER_MODEL` 用于总代理（可填 deepseek-reasoner），
  子代理与单智能体用 `MODEL`；
- **团队持久化**：总代理与子代理的完整 messages 存 `sessions/team-state.json`，
  `python team.py --resume` 恢复；dispatch 遇瞬时故障自动重试一次；
- **只读模式**（`--read-only`）、**成本估算**（`COST_PER_MTOK_*` 配置后
  run_end 记录 cost_usd）、**缓存感知压缩**（默认新者优先折叠，
  保住 DeepSeek 上下文缓存前缀）；
- **测试套件**：`tests/` 下 390+ 个 pytest 用例（`pytest.ini` 限定只收集 tests/，
  避免把评测产物当测试），覆盖路径沙箱、受保护路径、测试文件防篡改、
  语法预校验、CRLF/BOM 与跨行编辑、mtime、压缩（结构/幂等/自适应/缓存感知）、
  会话往返/分叉、快照、MCP（本地假服务器）、团队校验/恢复、
  以及 R1-R6 各轮"取证→修复"的回归用例。

## 编程纵深与智能体闭环（第五批）

- **符号索引**：repo_map 的 Python 符号按"被引用热度"排序（import 关系图 +
  ast 增量缓存），一眼看出仓库的核心依赖；目录遍历带剪枝（node_modules 等
  不进入）；**find_symbol** 查定义与引用（文件:行号），跨文件修改前先查影响面；
- **web_fetch 查文档**：只读 GET 转纯文本（去 script/style、实体反转义）；
  域名须在 `WEB_ALLOW`（与 NET_ALLOW 叠加）白名单内，私网/环回地址一律拒绝
  （SSRF 防护，字面量与解析后的 IP 双重校验）；
- **ripgrep 加速**：本机装有 rg 时 grep 自动走 rg（快 10-100×、遵守
  .gitignore；`RG_PATH` 可指定路径），无 rg 回退纯 Python，结果格式一致；
- **编码保持**：编辑探测 BOM/UTF-8/GBK 并按原编码写回——GBK 源文件不再被
  静默写成 UTF-8 丢字；新内容超出原编码表示范围时整文件升级 UTF-8；
- **验证闭环**：`verify` 工具自动把改动模块映射到引用它的测试文件（映射不到
  跑全量）；run_command 跑测试且通过同样推进"验证点"；存在未验证的编辑时
  收尾闸门把模型打回先测试（最多 `VERIFY_NUDGES`=2 次，防死循环；
  闸门 fail-open，任何意外不影响任务主流程）；
- **研究子代理**：`agent_task` 派短命只读子代理（PLANNER_MODEL）做大范围
  调研，返回「结论→证据→风险」摘要，不写文件、不污染主对话（仅主代理可用）；
- **后台任务**：`run_command` 的 `background=true` 启动 dev server/watch 构建
  不等待，`task_output` 查看输出/停止；引擎退出自动终止全部后台进程树；
- **git 工作区快照**：会话开始把分支、未提交改动、最近提交注入系统提示
  （只读命令，非 git 仓库为空）；
- **AUTO_COMMIT 检查点**（默认关）：开启后 main 角色每次成功写/改把该文件
  单独 `git commit`（只提交被改文件，不碰暂存区其他内容），比快照更强的
  回滚粒度，方便人审每一步；
- **resume 角色持久化**：会话 meta 记录角色/模式，`--resume` 恢复只读/计划
  会话保持原权限，不再升级成全权限主代理；
- **CI 与发版自动化**：GitHub Actions 在 push/PR 时跑全量测试（windows
  runner）；推 `v*` tag 自动构建 exe 并上传 Release（本地 build.sh 保留作
  备用，构建前同样强制跑测试）。

## 仍然开放（需决策或更大改动）

语义检索（embedding 索引）、用户接受率与更多评测集（数据飞轮）、许可证扫描、
flaky 测试识别、跨进程文件锁、POSIX 路径实测（killpg/rlimit 分支未在
真实 POSIX 上跑过）。diff 逐块接受/拒绝已落地（引擎侧 hunk 拆分 + 逐块
审批，GUI 逐块渲染；进一步的可视化交互仍可打磨）。

## 代码质量感知（对标 Claude Code / Codex 的 LSP 诊断）

编程场景的三项增强，让智能体「写完就知道对不对」，而不是等测试/运行时暴露：

- **静态诊断回灌**（`diagnose.py`）：`write_file`/`edit_file` 落盘后对 `.py`
  文件做零依赖 AST 诊断——未定义的名字（NameError 候选）、`self.<attr>` 疑似
  拼写（Damerau 距离 ≤1 的换位/替换/增删）、可选 pyright 增强（本机装了才用）。
  结果附加到工具返回，模型立刻看到「这里可能写错了」；诊断只是提示，绝不阻断写入。
- **测试失败自动回滚**（`AUTO_ROLLBACK=1` 开启，默认关）：测试命令失败且是
  代码错误（非环境错误）时，用编辑快照精确回退「上次验证点之后」的编辑，
  让模型在干净基线上重新分析失败原因。默认关是刻意的——保留模型自主修复的
  能力，避免误伤「模型正要修」的过程。
- **diff 逐块接受/拒绝**：多 hunk 的改动按 `@@` 分段编号，审批时输入
  `1,3` 只应用选中的块、`all`/回车全接受、`n` 拒绝；GUI 端逐块渲染标号。

## 更换模型服务商

任何 OpenAI 兼容接口都支持，改 `.env` 里的 `BASE_URL` 和 `MODEL` 即可：

| 服务商 | BASE_URL | MODEL 示例 |
|---|---|---|
| 智谱 GLM | `https://open.bigmodel.cn/api/paas/v4/` | `glm-4.6` |
| DeepSeek | `https://api.deepseek.com` | `deepseek-chat` |
| 通义千问 | `https://dashscope.aliyuncs.com/compatible-mode/v1` | `qwen-max` |
| OpenAI | `https://api.openai.com/v1` | `gpt-4o` |

## 如何扩展新工具

在 `tools.py` 的 `Toolset` 类里三步完成，无需改动 agent 循环：

1. 写一个普通 Python 方法（参数都写成标量类型）；
2. 在 `build()` 的注册表里加一项：名称、描述、参数 JSON Schema、绑定方法；
3. 完成。模型会自动看到新工具并按需调用。

好的工具描述（description）直接影响模型用得对不对，值得认真写。

## 后续可演进的方向

以「仍然开放」一节为准（LSP 诊断、语义检索、diff 逐块接受/拒绝、数据飞轮等）；
本节旧条目（diff 审查、会话持久化）均已落地，见上文对应章节。

## 开源协议

MIT License — 详见 [LICENSE](LICENSE)。欢迎提 Issue、PR，或直接 Fork 自己改。有任何问题可以在 GitHub Issues 提出。
