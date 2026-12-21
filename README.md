<div align="center">

<img src="assets/screenshot-today.png" alt="FlowOps 云策运营工作台" width="960" />

# FlowOps（云策）

**一个自托管的多平台新媒体运营工作台**

账号授权、内容生产、审核排期、多平台发布、结果回查、私信与评论处理、运营数据集中在一个 Web 应用里。

[![License](https://img.shields.io/badge/license-MIT-yellow?style=flat-square)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![Vue](https://img.shields.io/badge/Vue-3-4FC08D?style=flat-square&logo=vuedotjs&logoColor=white)](https://vuejs.org/)
[![Flask](https://img.shields.io/badge/Flask-API-000000?style=flat-square&logo=flask&logoColor=white)](https://flask.palletsprojects.com/)
[![SQLite](https://img.shields.io/badge/SQLite-local-003B57?style=flat-square&logo=sqlite&logoColor=white)](https://www.sqlite.org/)

[项目简介](#项目简介) · [核心功能](#核心功能) · [平台能力](#平台能力) · [快速开始](#快速开始) · [项目结构](#项目结构)

</div>

## 项目简介

FlowOps 是面向多账号新媒体运营的本地部署系统，界面名称是「云策」。它基于开源项目 [dreammis/social-auto-upload](https://github.com/dreammis/social-auto-upload) 二次开发，当前仓库的重点已经从单个平台的浏览器上传，扩展为一套完整的运营工作流。

系统由 Vue 3 前端、Flask 后端、SQLite 本地数据库和 Playwright/Patchright 浏览器自动化组成。账号登录态、消息、素材和运行数据默认保存在本机，不依赖云端账号或远程数据库。

> 本 README 描述当前仓库已经接入的功能。平台页面、风控规则和账号权限会变化，真实发布、评论操作和私信发送仍需要使用自己的账号以实际运行结果为准。

## 核心功能

### 1. 今日运营台

页面：`/#/today`

- 汇总账号矩阵、待发布任务、发布异常、待回复私信、线索跟进、同步健康和近 7 日播放数据。
- 待办区集中提示待审核内容、失败发布、待回复消息、今日定时任务、账号状态和私信同步异常。
- 支持从待办直接跳转到对应的内容、私信、账号或发布记录页面。

### 2. 内容中心

页面：`/#/content`

- **内容库**：保存标题、正文、话题、素材和发布状态，可从内容库发起发布。
- **AI 文案**：按平台和行业生成标题、正文、话题和发布建议；AI 不可用时使用本地模板兜底。
- **AI 内容包**：一次生成多个平台的差异化文案，支持后台任务和进度查询。
- **选题库与知识库**：沉淀选题和业务资料，供内容生成时作为上下文。
- **审核**：内容可先提交审核，审核通过后进入发布流程。
- **发布日历**：按日期查看和调整定时发布任务。

### 3. 多平台发布

- 发布任务持久化到 SQLite，接口返回任务 ID，不阻塞等待整个上传过程。
- 一个发布任务会拆成“素材 × 账号”的子任务；同一账号串行，不同账号可并发。
- 发布前检查账号状态、素材、封面、磁盘空间和平台参数。
- 已成功的子任务不会因重试而再次发布；失败项可以单独重试。
- 支持取消任务、查看每个账号和素材的结果、记录失败原因。
- 抖音、小红书和视频号支持发布后回查作品状态和回填作品链接。
- Web 服务和发布执行器可以分进程运行：`FLOWOPS_PROCESS_ROLE=web|executor|all`。
- 执行器使用租约、心跳和重启恢复机制，避免同一任务被多个进程重复领取。

### 4. 私信、评论与线索

页面：`/#/inbox`

- **统一私信**：集中查看抖音、小红书、视频号私信，并显示消息所属账号。
- **多账号隔离**：会话、消息、同步游标和线索按平台账号分别保存。
- **后台同步**：可设置同步间隔、会话数量和回补天数，重复消息会去重。
- **工作台回复**：使用会话对应的平台账号发送回复，并保存发送结果或失败原因。
- **评论管理**：同步抖音、小红书、视频号、快手的评论；评论详情页可执行回复、点赞、删除和置顶等平台支持的操作。
- **自动回复规则**：支持关键词、平台、优先级、冷却时间、发送时段、每日上限、固定模板和 AI 回复。
- **线索整理**：保存联系人、意向、标签、跟进阶段、备注和结构化字段，可导出 CSV。
- **Webhook 接入**：外部系统可通过 `/dm/inbound` 写入私信事件，支持幂等去重和请求签名。

### 5. 团队集成与 Webhook

- 平台名称、标题/正文上限、图文、草稿、定时和发布后回查能力由 `GET /api/v2/platforms` 统一返回，前端不再维护第二份平台表。
- `POST /api/v2/webhooks/subscribe` 创建持久订阅；事件先写入 `db/event_bus.db` 的 outbox，再由 Web 或独立 Executor 投递，进程重启不会丢事件。
- `GET /api/v2/webhooks` 查看脱敏订阅和 outbox 状态；`POST /api/v2/webhooks/unsubscribe` 停用订阅；`POST /api/v2/webhooks/emit` 适合联调。
- 投递使用指数退避和最大尝试次数，超过上限进入 `dead`；配置 secret 时通过 `X-FlowOps-Signature` 发送 HMAC-SHA256，并携带事件、投递编号和尝试次数请求头。
- 订阅管理属于团队集成权限，目标地址必须是公网 HTTPS；回环地址、内网地址和非 HTTPS 地址会被拒绝。

### 6. 数据与复盘

页面：`/#/insights`

- 查看发布作品的播放、点赞、评论等回流数据。
- 将平台作品与本地发布记录匹配，查看发布结果和作品链接。
- 查看线索来源和后续跟进情况。
- 生成经营周报，支持复制和 CSV 导出。

### 7. 素材中心

页面：`/#/material-hub`

- 按关键词搜索平台公开素材，并将选中的图片或视频下载到本地素材库。
- 当前接入抖音、小红书、快手和微博搜索；视频号没有可用的网页搜索入口，页面会明确标记为不支持。
- 下载后的素材进入统一素材表，可继续用于发布。
- 素材管理支持标签、MD5 去重、发布状态和未使用时长筛选。

### 8. 账号与安全

页面：`/#/settings`

- 通过内嵌浏览器窗口完成平台官方扫码、验证码或密码登录。
- 一个平台账号对应独立的浏览器 Profile、指纹和可选代理；视频号的多频道也按频道身份分别保存。
- 登录态、消息和数据库保存在本机；storage state 使用 AES-256-GCM 加密。持久浏览器 Profile 依赖操作系统磁盘权限或全盘加密保护。
- 账号按平台侧身份去重，重新登录已有账号会更新原记录，避免覆盖成其他账号。
- 账号健康检查会记录状态、检查时间、失效原因和会话剩余天数。
- 会话保活支持按平台设置触达间隔、活跃时段、抖动和并发上限，避免所有账号同时访问平台。
- 支持单令牌访问、个人账号登录、角色权限、账号范围、TOTP 双因素认证和请求限制。

## 平台能力

下表对应当前代码中的平台注册表和适配器。标记“支持”表示已经接入对应代码路径；真实账号是否可用仍受平台页面、账号类型和风控影响。

| 平台 | 登录 | 发布内容 | 定时发布 | 发布后回查 | 数据回流 | 评论 | 私信 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 小红书 | 支持 | 视频、图文 | 支持 | 支持 | 支持 | 支持 | 支持 |
| 视频号 | 支持 | 视频、图文、草稿 | 支持 | 支持 | 支持 | 支持 | 支持 |
| 抖音 | 支持 | 视频、图文 | 支持 | 支持 | 支持 | 支持 | 支持 |
| 快手 | 支持 | 视频 | 支持 | 未接入 | 支持 | 支持 | - |
| 微博 | 支持 | 视频 | 平台适配器不支持 | 未接入 | - | - | - |
| 百家号 | 支持 | 视频 | 平台适配器不支持 | 未接入 | - | - | - |
| 虎扑 | 支持 | 视频 | 未接入 | 未接入 | - | - | - |
| YouTube | 支持 | 视频 | 未接入 | 未接入 | - | - | - |
| TikTok | 支持 | 视频 | 未接入 | 未接入 | - | - | - |
| 支付宝生活号 | 支持 | 视频 | 未接入 | 未接入 | - | - | - |

补充说明：

- “发布后回查”表示能继续确认平台作品状态，而不是只根据上传器返回值判断成功。
- 未接入回查的平台只能记录为“已提交，未验证”。
- 评论和私信的自动化依赖平台创作者后台或网页端页面，页面改版可能导致选择器失效。
- 视频号的多个频道可从同一微信登录会话中发现，但发布、私信和账号状态按频道分别管理。

## 快速开始

### 环境要求

- Windows 10/11
- Python 3.10+，建议 3.12
- Node.js 22+（前端测试使用 Vitest 5；生产构建也可在 CI 的 Node 22 环境执行）
- Git
- Google Chrome

### 1. 克隆并安装依赖

```powershell
git clone https://github.com/datouy/FlowOps.git
cd FlowOps

python -m venv venv
venv\Scripts\python -m pip install -r social-auto-upload-main\requirements.lock
venv\Scripts\python -m playwright install chromium
venv\Scripts\python -m patchright install chromium

cd social-auto-upload-main\sau_frontend
npm ci
npm run build
cd ..\..
```

### 2. 创建配置

```powershell
Copy-Item social-auto-upload-main\.env.example social-auto-upload-main\.env
```

至少检查以下配置：

```text
YUNCE_HOST=127.0.0.1
YUNCE_PORT=5409
FLOWOPS_SECRET_KEY=换成一串足够长的随机口令
```

`FLOWOPS_SECRET_KEY` 用于派生账号登录态的加密密钥。生产使用或迁移机器前应明确保存这个值，否则已保存的登录态可能无法解密。

AI 文案功能可选配置 OpenAI Responses 兼容接口：

```text
WB_BASE_URL=https://你的服务地址/v1
WB_API_KEY=你的密钥
WB_MODEL=模型名称
```

抖音官方 OpenAPI 由项目内置的 `douyin-cli` 独立服务提供，不需要在操作电脑上安装：

- Docker 部署会自动启动 `douyin-cli` 容器，OpenAPI 配置和 token 保存在 `deploy/data/douyin-cli/`。
- 在「设置 → 抖音官方 API」填写开放平台的 `client_key`、`client_secret`、回调地址和 scope，再完成 OAuth。
- 主站只通过内网把参数交给官方 CLI，浏览器端不会收到 `client_secret`、`access_token` 或 `refresh_token`。
- 可调用官方用户信息、评论列表、评论回复、企业号私信和通用 OpenAPI；现有创作者后台发布、私信同步和评论自动化保持独立。
- 生产环境应在 `.env.deploy` 设置 `DOUYIN_CLI_SERVICE_TOKEN`，并保证 `deploy/data/douyin-cli/` 与账号凭据一起加密备份。

### 3. 启动

双击根目录的 `start.bat`，或在 PowerShell 中运行：

```powershell
.\start.bat
```

启动脚本会检查 `5409` 和 `5173` 端口，启动后端与前端，并打开 `http://localhost:5173/`。

也可以分开启动：

```powershell
.\run_backend.bat
.\run_frontend.bat
```

需要把发布执行器独立出去时：

```powershell
.\run_executor.bat
```

### 4. 构建 Windows 便携包

```powershell
.\scripts\build-windows-portable.ps1 -Version 0.1.0
```

脚本会构建前端、收集运行依赖并生成 Windows 便携包。构建产物位于脚本配置的 `release` 目录。

## 项目结构

```text
FlowOps/
├─ start.bat                         # 一键启动后端与前端
├─ run_backend.bat                   # 单独启动后端
├─ run_frontend.bat                  # 单独启动前端
├─ run_executor.bat                  # 单独启动发布执行器
├─ deploy/                           # Docker、裸机部署、备份与冒烟脚本
├─ docs/                             # 账号、保活、发布调度和素材模块设计文档
├─ scripts/                          # 构建 Windows 便携包
└─ social-auto-upload-main/
   ├─ sau_backend.py                 # Flask API
   ├─ publish_jobs.py                # 发布任务、子任务、重试与恢复
   ├─ publish_status.py              # 发布后状态回查
   ├─ publish_executor.py            # 独立发布执行器
   ├─ session_keeper.py              # 账号会话保活调度
   ├─ account_store.py               # 账号身份、健康度与授权审计
   ├─ dm_ops.py                      # 私信、自动回复与线索
   ├─ comment_sync.py                # 评论同步
   ├─ comment_ops.py                 # 评论回复、点赞、删除与置顶
   ├─ material_hub.py                # 跨平台素材搜索与下载
   ├─ stats_reflow.py                # 平台作品数据回流
   ├─ myUtils/platform_registry.py   # 平台元数据与发布入口
   ├─ uploader/                      # 平台浏览器自动化实现
   └─ sau_frontend/                  # Vue 3 + Element Plus 前端
```

## 技术文档

- [发布调度与任务模型](docs/发布调度与任务模型.md)
- [账号体系与登录优化](docs/账号体系与登录优化.md)
- [账号会话保活方案](docs/账号会话保活方案.md)
- [素材搜索模块](docs/素材搜索模块.md)
- [蚁小二对照：账号保活与发布](docs/蚁小二一比一对照-保活与发布.md)
- [2026-12-21 优化记录与回归证据](docs/optimization-2026-12-21.md)

## 部署与运行

仓库提供两套主要部署方式：

- 本机运行：使用根目录的三个 `.bat` 脚本。
- 服务器运行：使用 `deploy/docker-compose.yml`；需要拆分 Web 与发布执行器时叠加 `deploy/docker-compose.split.yml`。

服务器 Docker 编排包含两个服务：`yunce` 是主站，`douyin-cli` 是仅内网可见的官方 OpenAPI CLI 服务。后者使用 Python 3.13，不暴露宿主机端口；主站通过 `DOUYIN_CLI_BASE_URL=http://douyin-cli:8790` 调用它。

服务器部署前请阅读脚本和环境变量模板，重点配置访问控制、凭据加密密钥、数据库目录、日志目录和反向代理。默认配置只监听本机回环地址。

## 安全说明

- 默认监听 `127.0.0.1`。需要远程访问时，必须同时配置监听地址、远程访问开关和登录认证。
- `.env`、SQLite 数据库、账号登录态、上传素材和日志默认不进入 Git。
- storage state 凭据使用 AES-256-GCM 加密，接口返回凭据信息时只显示名称、域名和键名，不返回值；Chromium Profile 需要全盘加密或独立加密卷。
- 抖音官方 OpenAPI 的 `client_secret` 和 token 只保存在 `douyin-cli` 服务卷中；接口只返回脱敏后的配置状态。
- 备份脚本把业务数据与账号目录分开归档，默认不打包 `.env.deploy` 和 `db/.master_key`。账号包建议使用 `GPG_RECIPIENT` 加密并单独保管。
- 登录失败限制、成员会话撤销、账号范围隔离和发布权限快照共同限制团队成员可以操作的数据。
- 自动化操作会使用真实账号进行发布、评论或发送消息。首次使用建议先在测试账号和测试内容上验证。
- 请只操作拥有或获得授权的账号，并遵守平台规则和适用法律。

## 已知限制

- 本项目通过浏览器自动化驱动平台网页，平台改版后部分页面和选择器可能需要同步调整。
- 私信同步覆盖抖音、小红书和视频号；评论同步覆盖抖音、小红书、视频号和快手。
- 平台可能限制陌生人私信、折叠会话、撤回消息或特定媒体类型，未展示的数据无法读取。
- 非回查平台的发布结果只能停留在“已提交，未验证”。
- 数据存储和任务调度以单机 SQLite 为基础，当前部署模型不支持跨主机水平扩容。
- AI 生成的文案和回复需要人工复核，尤其是价格、库存、效果和服务承诺。

## 仓库地址

- GitHub：<https://github.com/datouy/FlowOps>
- Gitee：<https://gitee.com/tokyi/flowops>

## 许可证与上游

本项目基于 [dreammis/social-auto-upload](https://github.com/dreammis/social-auto-upload) 二次开发，遵循 MIT License，并保留原项目版权声明。本项目与各内容平台及上游作者没有隶属关系。

完整的第三方版权和许可信息见 [LICENSE](LICENSE)。
