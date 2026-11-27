"""配置：从环境变量或项目根目录的 .env 文件读取，适配任何 OpenAI 兼容接口。"""
import os
import sys
from pathlib import Path

# 版本号：桌面版"检查更新"以此与 GitHub Releases 最新 tag 对比
VERSION = "0.2.3"

# jm 安装目录（凭据/信任决策等随安装目录走，不污染目标项目）
_HERE = Path(sys.executable).parent if getattr(sys, "frozen", False) \
    else Path(__file__).resolve().parent


def _load_dotenv(path) -> None:
    if os.environ.get("JM_WEB_ENGINE") == "1":
        return  # Web 引擎只使用服务器明确注入的配置，绝不读取项目 .env
    p = Path(path)
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


# 必须在下方所有常量绑定之前加载：_load_dotenv 是 setdefault 语义（真实环境
# 变量优先），.env 只补充未设置的项——若放在常量之后，RETENTION_DAYS/
# HOOKS_ENABLE/TRUST_ENABLE/STREAM 等将永远拿不到 .env 的值（静默失效）。
# 当前目录的 .env 只补充覆盖剩余未设置的项（在任意项目文件夹启动也能找到 Key）
_load_dotenv(_HERE / ".env")
_load_dotenv(".env")

# 项目信任门：首次在新项目文件夹使用时确认是否信任（其 AGENTS.md 才会注入）。
# 设 0 可整体关闭（全部视为已信任，不推荐）
TRUST_ENABLE = os.environ.get("TRUST_ENABLE", "1") != "0"

# 审批模式（会话级可在桌面版选择，CLI 用 --approval-mode yolo）：
# ask = 危险操作人工确认（默认）；yolo = 自动批准确认类提示（完全权限，
# 仍受路径沙箱/网络开关约束；子代理不继承 yolo）
APPROVAL_MODE = os.environ.get("APPROVAL_MODE", "ask")

# 流式输出：模型回复增量实时显示（打字机效果，引擎经 @@PI-DELTA@@ 协议行
# 推送增量，GUI 打字机渲染、终端直接打印）。设 0 恢复一次性返回
STREAM = os.environ.get("STREAM", "1") != "0"
DELTA_SENTINEL = "@@PI-DELTA@@"
# 工具调用事件行：界面据此渲染可折叠面板（长参数不再硬截断）
TOOL_SENTINEL = "@@PI-TOOL@@"
# 编辑完成事件行：界面据此渲染紧凑的「编辑 <文件> +N -N」彩色列表
EDIT_SENTINEL = "@@PI-EDIT@@"
# 计划事件行：界面据此刷新计划卡片
PLAN_SENTINEL = "@@PI-PLAN@@"
# 活动状态事件（thinking/idle）：界面据此显示旋转指示器
STATUS_SENTINEL = "@@PI-STATUS@@"
# 推理内容增量（deepseek-reasoner 等返回 reasoning_content 时）
THINK_SENTINEL = "@@PI-THINK@@"
# 执行模式下"计划未完成"最多强推几次（有界，防死循环）
PLAN_ENFORCE_NUDGES = int(os.environ.get("PLAN_ENFORCE_NUDGES", "3"))

# 收尾闸门："编辑未通过测试验证"最多强推几次先跑测试（有界，防死循环）
VERIFY_NUDGES = int(os.environ.get("VERIFY_NUDGES", "2"))

# 诊断兜底闸门：收尾时若仍有"未解决"的静态诊断（模型忽略了编辑时的诊断
# 回灌），点名提醒几次（有界，防误报死循环）。诊断是提示非硬错误。
DIAG_NUDGES = int(os.environ.get("DIAG_NUDGES", "1"))

# 测试失败自动回滚：测试命令失败且是代码错误（非环境错误）时，自动把
# 上次验证点之后的编辑回退（用快照精确恢复）。默认关——保留模型自主修复的
# 能力，避免误伤「模型正要修」的过程；设 1 开启。
AUTO_ROLLBACK = os.environ.get("AUTO_ROLLBACK", "0") != "0"

# 编辑后自动校验：源码（非测试）编辑落盘后立刻跑受影响的测试，把结果附到
# 工具返回，让错误反馈不滞后一整轮。默认关——每编辑一次跑测试太慢，属显式
# opt-in；设 1 开启。
VERIFY_ON_EDIT = os.environ.get("VERIFY_ON_EDIT", "0") != "0"

# JS/TS 静态诊断：.ts/.tsx 编辑后跑 tsc --noEmit（仅当项目有 tsconfig.json 且
# 本机可解析到 tsc；限时、失败静默）。默认关——tsc 冷启动秒级，与 Python 的
# ast 毫秒级不同，只在有 TS 工程时显式开启。
TS_DIAG = os.environ.get("TS_DIAG", "0") != "0"

# 自动检查点：main 角色每次成功写/改文件后把该文件单独 git commit（默认关）。
# 只提交被改的那个文件（git commit -- <path>），不碰暂存区其他内容；
# 非 git 仓库/未配 git 身份/内容无变化时静默跳过（snapshots 仍然兜底）
AUTO_COMMIT = os.environ.get("AUTO_COMMIT", "0") != "0"

# 用户钩子（hooks.json）与权限规则（permissions.json），均放 jm 安装目录；
# 文件不存在时零开销。设 0 关闭对应层（内建防护不受影响）
HOOKS_ENABLE = os.environ.get("HOOKS_ENABLE", "1") != "0"
PERMISSIONS_ENABLE = os.environ.get("PERMISSIONS_ENABLE", "1") != "0"

# 图像输入：单张大小上限（MB）与单条消息张数上限；引擎侧强制校验
MAX_IMAGE_MB = int(os.environ.get("MAX_IMAGE_MB", "4"))
MAX_IMAGES = int(os.environ.get("MAX_IMAGES", "4"))

# 保留期清理：sessions/logs/snapshots 中超过 N 天未修改的文件在启动时删除。
# 默认 30 天；设 0 关闭（mtime 判定保证活跃文件天然安全）
RETENTION_DAYS = int(os.environ.get("RETENTION_DAYS", "30"))


# GUI → 引擎的任务传输协议：多行任务经 JSON 转义为单行（input() 只能读单行），
# 哨兵前缀标识协议行；普通终端输入不含哨兵，完全向后兼容
TASK_SENTINEL = "@@PI-TASK@@"


def force_utf8_stdio():
    """入口统一强制标准流 UTF-8。必须三个流都设：
    - stdout/stderr：PyInstaller windowed bootloader 剥离 PYTHON* 环境变量，
      输出退回 GBK（乱码根因，已取证）；
    - stdin：GUI 管道写入的 UTF-8 输入被 GBK locale 解读成乱码 + surrogateescape
      （\\udc80），随请求发给 API 时炸 UnicodeEncodeError（已取证）。"""
    import sys
    for stream in (sys.stdout, sys.stderr, sys.stdin):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


# 凭据/配置优先从 jm 安装目录读取（在任意项目文件夹启动也能找到 Key，不污染目标项目；
# 打包成 exe 后随 exe 所在目录走）；PI_DIR 环境变量可整体重定向
# （测试隔离依赖它：conftest 设 PI_DIR 后信任写入进临时目录而不是生产库）
PI_DIR = Path(os.environ.get("PI_DIR") or _HERE)

# 默认指向智谱 GLM；换服务商只需在 .env 里改这三个变量（见 README.md）
API_KEY = os.environ.get("API_KEY") or os.environ.get("OPENAI_API_KEY", "")
BASE_URL = os.environ.get("BASE_URL", "https://open.bigmodel.cn/api/paas/v4/")
MODEL = os.environ.get("MODEL", "glm-4.6")


def reload() -> None:
    """重读凭据/模型/常用调优配置。-C 切换项目目录后 _load_dotenv 只写 os.environ，
    import 时已绑定的模块常量不会自己变——目标项目 .env 的密钥/模型/上下文窗口等
    会被静默忽略。这里重绑所有会随项目 .env 变化的常量（默认值须与上方模块级
    定义保持一致）。"""
    global API_KEY, BASE_URL, MODEL, PLANNER_MODEL, REASONING_EFFORT, \
        CONTEXT_TOKENS, MAX_TURNS, NUM_WORKERS, SPIN_LIMIT, OUTPUT_LIMIT, \
        PROTECT_SELF, ALLOW_NETWORK, NET_ALLOW, WEB_ALLOW, ENV_ALLOW, \
        COMPACT_AT, COMPACT_TARGET_RATIO, RECENT_TURNS, VERIFY_NUDGES, \
        DIAG_NUDGES, AUTO_ROLLBACK, AUTO_COMMIT, VERIFY_ON_EDIT, TS_DIAG
    API_KEY = os.environ.get("API_KEY") or os.environ.get("OPENAI_API_KEY", "")
    BASE_URL = os.environ.get("BASE_URL", "https://open.bigmodel.cn/api/paas/v4/")
    MODEL = os.environ.get("MODEL", "glm-4.6")
    PLANNER_MODEL = os.environ.get("PLANNER_MODEL") or MODEL
    REASONING_EFFORT = os.environ.get("REASONING_EFFORT", "")
    CONTEXT_TOKENS = int(os.environ.get("CONTEXT_TOKENS", "200000"))
    MAX_TURNS = int(os.environ.get("MAX_TURNS", "40"))
    NUM_WORKERS = int(os.environ.get("NUM_WORKERS", "6"))
    SPIN_LIMIT = int(os.environ.get("SPIN_LIMIT", "6"))
    OUTPUT_LIMIT = int(os.environ.get("OUTPUT_LIMIT", "8000"))
    PROTECT_SELF = os.environ.get("PROTECT_SELF", "1") != "0"
    ALLOW_NETWORK = os.environ.get("ALLOW_NETWORK", "0") != "0"
    NET_ALLOW = [s.strip() for s in os.environ.get("NET_ALLOW", "").split(",") if s.strip()]
    WEB_ALLOW = [s.strip() for s in os.environ.get("WEB_ALLOW", "").split(",") if s.strip()]
    ENV_ALLOW = [s.strip() for s in os.environ.get("ENV_ALLOW", "").split(",") if s.strip()]
    COMPACT_AT = float(os.environ.get("COMPACT_AT", "0.6"))
    COMPACT_TARGET_RATIO = min(0.8, max(0.1, float(
        os.environ.get("COMPACT_TARGET_RATIO", "0.45"))))
    RECENT_TURNS = int(os.environ.get("RECENT_TURNS", "8"))
    VERIFY_NUDGES = int(os.environ.get("VERIFY_NUDGES", "2"))
    DIAG_NUDGES = int(os.environ.get("DIAG_NUDGES", "1"))
    AUTO_ROLLBACK = os.environ.get("AUTO_ROLLBACK", "0") != "0"
    AUTO_COMMIT = os.environ.get("AUTO_COMMIT", "0") != "0"
    VERIFY_ON_EDIT = os.environ.get("VERIFY_ON_EDIT", "0") != "0"
    TS_DIAG = os.environ.get("TS_DIAG", "0") != "0"

# 单次任务最多允许的模型往返轮数（每轮可含多个工具调用）
MAX_TURNS = int(os.environ.get("MAX_TURNS", "40"))

# 多智能体模式下子代理的数量上限（按需创建，不会全部实例化）
NUM_WORKERS = int(os.environ.get("NUM_WORKERS", "6"))

# 上下文压缩（接近满即压缩，留白按实测增长率自适应，不浪费窗口）：
# 有上轮 API 实测 prompt_tokens 时，headroom = max(近几轮最大单轮增长 ×
# COMPACT_GROWTH_LOOKAHEAD, COMPACT_HEADROOM_FLOOR)，触发线 = 窗口 - headroom；
# 无增长数据时退回 COMPACT_AT 百分比自举；无实测（新任务首轮/后端不返回 usage）
# 退回 **CJK 感知的 token 估算**（约 1 汉字=1 token、3.5 个其它字符=1 token），
# 与真实窗口比较——旧版用固定 24k 字符兜底，会在 128k 窗口下提前压缩。
# CONTEXT_TOKENS 填所用模型的真实窗口：glm-4.6 约 20 万，Gemini/Qwen-long 可填 100 万
CONTEXT_TOKENS = int(os.environ.get("CONTEXT_TOKENS", "200000"))
COMPACT_AT = float(os.environ.get("COMPACT_AT", "0.6"))   # 自举期的触发比例
COMPACT_GROWTH_LOOKAHEAD = int(os.environ.get("COMPACT_GROWTH_LOOKAHEAD", "2"))
COMPACT_HEADROOM_FLOOR = int(os.environ.get("COMPACT_HEADROOM_FLOOR", "16000"))
COMPACT_HEADROOM_MAX_RATIO = float(os.environ.get("COMPACT_HEADROOM_MAX_RATIO", "0.45"))
# 折叠目标：压到窗口的这个比例（token）。太小会丢失过多上下文（旧值 12k 字符
# 在 128k 窗口下仅约 4k token，一次压缩几乎清空历史）。默认 0.45 偏保守——
# 主打编程场景宁可多留上下文，避免折叠后丢失关键细节导致"重蹈覆辙"。
COMPACT_TARGET_RATIO = min(0.8, max(0.1, float(
    os.environ.get("COMPACT_TARGET_RATIO", "0.45"))))
RECENT_TURNS = int(os.environ.get("RECENT_TURNS", "8"))

# 压缩审计：原始消息在折叠前完整归档（模型只看压缩视图，审计/排障看原始记录）。
# 归档含敏感原文，排障后应及时删除；设 AUDIT_ARCHIVE=0 可关闭
AUDIT_ARCHIVE = os.environ.get("AUDIT_ARCHIVE", "1") != "0"
AUDIT_DIR = os.environ.get("AUDIT_DIR", "logs/audit")

# 网络：默认禁用（安全优先——跑不可信仓库/任务时的正确默认）。
# 需要联网或装依赖时设 ALLOW_NETWORK=1，或用 NET_ALLOW 白名单精确放行
# （命令中出现白名单串、或安装类命令的默认源在白名单内，才放行）
ALLOW_NETWORK = os.environ.get("ALLOW_NETWORK", "0") != "0"
NET_ALLOW = [s.strip() for s in os.environ.get("NET_ALLOW", "").split(",") if s.strip()]

# web_fetch（查文档工具）的域名白名单，与 NET_ALLOW 叠加生效（逗号分隔）。
# 私网/环回地址一律拒绝（SSRF 防护）；ALLOW_NETWORK=1 时放开全部公网域名
WEB_ALLOW = [s.strip() for s in os.environ.get("WEB_ALLOW", "").split(",") if s.strip()]

# 子进程环境净化：名称含密钥特征的变量（API_KEY/*TOKEN*/*SECRET* 等）默认剔除，
# 此处可显式豁免需要透传的变量名（逗号分隔）
ENV_ALLOW = [s.strip() for s in os.environ.get("ENV_ALLOW", "").split(",") if s.strip()]

# 受保护路径：.env 读写全拦（凭据独立存储）；.git/sessions/logs 禁写（不可变事实）；
# jm 自身源码禁写（防"改掉 tools.py 自我解除防护"），改造本体时设 PROTECT_SELF=0
PROTECT_SELF = os.environ.get("PROTECT_SELF", "1") != "0"

# 命令内存上限（MB，0 = 不限制）；Windows 用 Job Object、POSIX 用 rlimit，失败优雅降级
CMD_MEM_LIMIT_MB = int(os.environ.get("CMD_MEM_LIMIT_MB", "1024"))

# 收敛与预算：连续无进展（无任何写/命令动作）轮数、耗时/改动数/token 上限
SPIN_LIMIT = int(os.environ.get("SPIN_LIMIT", "6"))
MAX_WALL_SECONDS = int(os.environ.get("MAX_WALL_SECONDS", "1800"))
MAX_FILE_CHANGES = int(os.environ.get("MAX_FILE_CHANGES", "200"))
TOKEN_BUDGET = int(os.environ.get("TOKEN_BUDGET", "4000000"))

# 步骤日志（JSONL，字段经 redact 脱敏），设 STEP_LOG=0 关闭；超过 LOG_ROTATE_MB 自动轮转
STEP_LOG = os.environ.get("STEP_LOG", "1") != "0"
LOG_DIR = os.environ.get("LOG_DIR", "logs")
LOG_ROTATE_MB = float(os.environ.get("LOG_ROTATE_MB", "10"))

# 会话持久化：追加式 JSONL，崩溃/中断后可 --resume 续跑
SESSION_AUTOSAVE = os.environ.get("SESSION_AUTOSAVE", "1") != "0"
SESSION_DIR = os.environ.get("SESSION_DIR", "sessions")

# API 调用指数退避重试次数（429/网络抖动/5xx）
API_RETRIES = int(os.environ.get("API_RETRIES", "5"))
# 单次请求超时（秒）：http 连接/读超时。不设上限时，半开连接可能让一次调用
# 无限挂起（界面只能一直等）；超时后按 API_RETRIES 退避重试。
API_TIMEOUT = int(os.environ.get("API_TIMEOUT", "120"))

# 模型分级：总代理/规划用 PLANNER_MODEL（可填 deepseek-reasoner），子代理与单智能体用 MODEL
PLANNER_MODEL = os.environ.get("PLANNER_MODEL") or MODEL
# 推理强度（支持 o1/o3/deepseek-reasoner）：low / medium / high；空 = 不设置
REASONING_EFFORT = os.environ.get("REASONING_EFFORT", "")

# 编辑快照与撤销（--undo）：关闭则编辑前不再保存原内容
SNAPSHOT_ENABLE = os.environ.get("SNAPSHOT_ENABLE", "1") != "0"

# MCP：启用并从 MCP_CONFIG（mcp.json）加载外部工具服务器
MCP_ENABLE = os.environ.get("MCP_ENABLE", "1") != "0"
MCP_CONFIG = os.environ.get("MCP_CONFIG", "mcp.json")

# 成本估算（每百万 token 的美元单价，0 = 不估算；deepseek-chat 约 0.27/1.10）
COST_PER_MTOK_IN = float(os.environ.get("COST_PER_MTOK_IN", "0"))
COST_PER_MTOK_OUT = float(os.environ.get("COST_PER_MTOK_OUT", "0"))

# 压缩选择策略：1 = 新者优先（保留更长的缓存前缀，省钱）；0 = 最大优先（信息损失最小）
COMPACT_CACHE_AWARE = os.environ.get("COMPACT_CACHE_AWARE", "1") != "0"

# 工具输出截断上限（字符），防止长输出撑爆上下文
OUTPUT_LIMIT = int(os.environ.get("OUTPUT_LIMIT", "8000"))
