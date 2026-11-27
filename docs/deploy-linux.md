# Ubuntu 24.04：给老师使用的 jm Web 演示版

老师只需打开 HTTPS 网站链接并输入网站账号，不需要 SSH 或服务器密码。本说明不表示服务器已经上线。

## 范围与限制

- 适用于可信老师的短期单账号演示，不是公共多租户执行平台。默认仅一个运行引擎，团队最多两个 worker。
- 预置 bugfix、refactor-dedup、tdd-fib、config-tolerant、secret-scrub；可新建空项目。首版不上传压缩包、不拉任意 Git 仓库、不上传图片；模型配置只在服务器修改。
- 页面保留计划、审批、会话、停止、差异、轨迹与快照。独立自动审查及服务器模型管理不对浏览器开放。
- 容器内 Web 与引擎使用同一低权限账号，并非彼此强隔离。拥有命令执行能力的任务仍可能访问容器内其他进程与数据；不得在容器里存放无关密钥/真实隐私项目，不要给陌生人使用。
- 容器保留模型 API 所需网络；工具层禁网不等于内核级出站防火墙。预算和轮数限制也不能替代 API 提供商费用上限。
- 原桌面版继续使用；之前未提交的本地代码改动没有覆盖。上传包不包含 .env、桌面设置、个人历史、虚拟环境或 exe。

## 一、电脑上上传（Windows PowerShell）

桌面生成的文件名为 `jm-web-deploy.tar.gz`。如果服务器 SSH 以 root 登录：

```powershell
scp "$env:USERPROFILE\Desktop\jm-web-deploy.tar.gz" root@1.92.83.143:/root/
```

SSH 密码只在命令提示中输入。也可用 WinSCP/SFTP 上传相同文件到 /root，不能把整个开发目录无筛选上传。

## 二、服务器上安装运行条件（当前 root 终端）

```bash
apt-get update
apt-get install -y docker.io docker-compose-v2 python3
systemctl enable --now docker
# 确认 Compose 可用；不要跳过这一步。
docker compose version
```

若软件源找不到 docker-compose-v2，按 Docker 官方 Ubuntu 安装文档配置官方软件源并安装 docker-compose-plugin；不要下载来源不明的一键脚本。镜像拉取失败属于网络/仓库问题，不要关闭安全校验或更换未知镜像。

上传包已到 /root 后，解包到独立新目录，避免覆盖现有部署：

```bash
mkdir -p /opt/jm-web-releases
release="/opt/jm-web-releases/$(date +%Y%m%d-%H%M%S)"
mkdir "$release"
tar -xzf /root/jm-web-deploy.tar.gz -C "$release"
cd "$release/jm-web"
python3 configure_web.py
```

交互填写：用户名（如 teacher）、至少16字符网站密码、网站源（先回车使用 http://127.0.0.1:8000）、模型 API_KEY、接口地址和模型名。密钥和网站密码不回显。可留空 API_KEY 先检查登录页面，但不能完成编程任务。

脚本生成两处（都不会覆盖已有配置）：`.env.web`（权限 600，只含非密钥配置与 `/run/secrets/…` 指针）和 `.web-secrets/`（权限 600 的密钥文件，目录 700）。密钥经 compose secrets 挂载到容器 `/run/secrets/`、以 `*_FILE` 间接读取——不进环境变量，`docker inspect` 与容器 `/proc/1/environ` 读不到明文。两处文件都不能提交/截图/发给别人。设置给引擎的密钥仍须由提供商设置费用限额。

启动：

```bash
docker compose -f compose.web.yaml up -d --build
docker compose -f compose.web.yaml ps
docker compose -f compose.web.yaml logs --tail=60 web
curl --fail http://127.0.0.1:8000/healthz
```

预期 healthz 返回 {"ok":true}，容器最终显示 healthy。第一次需要下载镜像与依赖，不承诺固定完成时间。命令会改动服务器、安装软件并下载公共依赖，请在本人服务器操作。

## 三、先私下检查（只有你，不是老师操作）

电脑 PowerShell 新开窗口：

```powershell
ssh -N -L 8000:127.0.0.1:8000 root@1.92.83.143
```

该窗口保持打开，自己浏览器访问 http://127.0.0.1:8000，输入刚设置的网站账号。若电脑8000端口被占用，先停止占用程序；更换转发端口时必须同步 JM_WEB_ORIGIN。

先选 bugfix，点“填入示例任务”再发送，检查输出与 CHECK_OK。使用的是真实模型，会消耗额度。停止后检查网站仍正常，再试历史会话和回滚（回滚前停止引擎）。

## 四、配置老师直接访问的 HTTPS 链接

**不能把 http://公网IP:8000 当成最终入口，也不要开放8000。** 推荐已有域名、DNS A记录指向 1.92.83.143，并拥有与域名匹配且浏览器信任的TLS证书。国内节点公开网站须按云厂商要求核实备案。HTTPS 入口尚未确定时，本步骤不能视为完成。

以下用 jm.example.com 作占位，必须替换为自己的域名；证书路径同样需要替换为实际路径。

```bash
apt-get install -y nginx
cp deploy/nginx-jm.conf.example /etc/nginx/sites-available/jm-web
nano /etc/nginx/sites-available/jm-web
```

在配置中替换域名、证书链 fullchain.pem、私钥 privkey.pem 的绝对路径。证书可用云厂商签发/上传的证书或按证书服务商官方流程申请，不建议让老师忽略自签名证书警告。

```bash
# 如果该路径已存在，先检查现有配置，不要覆盖。
ln -s /etc/nginx/sites-available/jm-web /etc/nginx/sites-enabled/jm-web
nginx -t
```

只有检查成功才执行 `systemctl reload nginx`。然后修改当前发布目录的 .env.web：

```text
JM_WEB_ORIGIN='https://你的真实域名'
JM_WEB_SECURE_COOKIE='1'
```

保留用户名、密码和模型配置。重建容器使新环境生效：

```bash
docker compose -f compose.web.yaml up -d --force-recreate
docker compose -f compose.web.yaml ps
```

华为云安全组放行 TCP 443；使用80证书验证或HTTPS跳转时放行80；SSH22尽量只允许管理员IP；不开放8000、不全部放通。若主机启用了 UFW，也需相应放行，但不要在远程连接中未先允许SSH就开启防火墙。

此时老师浏览器打开 `https://你的真实域名`，用**网站账号**登录。给老师的网站地址不含密码或token；不要提供root账号或API密钥。HTTPS切换后原HTTP隧道页面不再匹配Host/Origin，须访问新域名。

## 五、运行维护与故障定位

始终在本次发布目录中操作（可执行 pwd 记下路径）：

```bash
docker compose -f compose.web.yaml ps
docker compose -f compose.web.yaml logs --tail=100 web
docker compose -f compose.web.yaml restart web
# 结束演示：停止，不删除数据卷。
docker compose -f compose.web.yaml down
```

**不要使用 down -v，除非明确要删除所有演示项目、历史与快照。** 每次重新登录不会丢项目历史，但应用重启会使登录Cookie失效，需要重新登录并在历史中选择会话。

- 页面400：检查真实域名、Host转发、JM_WEB_ORIGIN 是否完全一致（含非默认端口）。
- 登录403：使用页面登录而非跨域请求；检查 HTTPS 与 Secure Cookie 设置。
- 登录429：尝试过多或登录会话已满；退出旧会话或等待失效。
- 502：容器没启动或地址错误；先检查 compose ps/logs，不要开放8000绕过代理。
- 任务没输出：确认 API_KEY/BASE_URL/MODEL，在服务器 logs 查看错误；敏感日志不可直接公开。
- “引擎已达上限”：先停止旧会话，2GB服务器不要强行增并发。
- 模型提示工具/协议不兼容：使用支持 Chat Completions 工具调用的兼容模型，不是任意聊天接口都支持。
- 构建时内存不足：不要在同机再跑大型构建；先释放无关负载或升级内存，不能认为2GB能跑所有项目。

数据存放在 Compose 名称 jm-demo 对应的 jm-data 卷中，升级时保持同一 Compose 名称，先停止并备份数据卷与 .env.web；确认新版本工作后再清理旧发布目录。数据无磁盘配额，需监控磁盘并在试用后归档或删除。

## 六、验收清单

- [ ] 登录错误密码被拒绝，正确账号可登录，退出后接口失效。
- [ ] HTTPS浏览器无证书警告，8000无法公网访问。
- [ ] 示例任务真实执行后出现检查结果，确认代码确实改变。
- [ ] 审批拒绝/批准、停止、刷新续接、历史恢复、改动与回滚可操作。
- [ ] Docker进程非root、无宿主敏感目录或Docker socket挂载。
- [ ] 模型费用限额、任务并发和磁盘监控已设置。

本地自动测试可使用 `python -m pip install -r requirements-web-test.txt` 后运行 `python -m pytest -q`。离线桩测试不是在线模型验收。当前开发机Windows，Linux容器构建及华为云实机验收须在部署环境继续进行，不能称为已完成。
