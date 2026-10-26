## v0.2.2

编程纵深 + 智能体闭环 + 工程化三批更新（CI 全绿，325 个测试）。

### 编程能力

- **符号索引**：repo_map 的 Python 符号按"被引用热度"排序（import 关系图），
  目录遍历带剪枝；新增 `find_symbol` 查定义与引用，跨文件修改前查影响面
- **web_fetch 查文档**：只读 GET 转纯文本；`WEB_ALLOW` 域名白名单 + SSRF 防护
  （私网/环回地址字面量与解析 IP 双重校验）
- **ripgrep 加速**：grep 自动走 rg（无则回退纯 Python，结果格式一致）
- **编码保持**：编辑探测 BOM/UTF-8/GBK 并按原编码写回，GBK 源文件不再丢字

### 智能体闭环

- **验证闭环**：`verify` 工具自动映射改动→测试文件；未验证的编辑会被收尾
  闸门打回（有界 2 次，fail-open）；run_command 跑测试通过同样计入验证点
- **研究子代理**：`agent_task` 派只读子代理做大范围调研，不污染主对话
- **后台任务**：`run_command(background=true)` + `task_output`，引擎退出自动清理
- **git 工作区快照**：会话开始注入分支/未提交改动/最近提交
- **AUTO_COMMIT 检查点**（默认关）：每次写/改单独 git commit，只提交被改文件
- **resume 角色持久化**：只读/计划会话恢复后保持原权限，不再升级成全权限

### 工程化

- **CI**：GitHub Actions 在 push/PR 时跑全量测试（windows runner）
- **发版自动化**：推 `v*` tag 自动构建 exe 并上传 Release；build.sh 本地构建
  前同样强制跑测试
- 引擎派生的钩子/MCP 子进程强制 UTF-8（修复 cp1252 等 locale 机器上被
  fail-closed 误拦的问题）
- README 同步：新工具一览、第五批特性、过时章节修正

### 界面

- 紧凑编辑流（「✏ 编辑 app.py +2 -1」）、卡片式输入框、模型快速切换菜单、
  计划卡片可关闭、载入会话不再刷启动横幅
