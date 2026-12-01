<div align="center">

<img src="assets/social-preview.png" alt="云策 YunCe - 把私信变成可跟进的线索" width="100%" />

# 云策 YunCe

**把抖音、小红书、视频号的私信，变成可以跟进的销售线索。**

面向旅行社、本地生活商家和内容运营团队的本地部署运营台：统一发布内容、汇总私信、自动提取出行日期 / 人数 / 预算，并告诉你今天先联系谁。

[![Windows 体验包](https://img.shields.io/badge/下载-Windows%20体验包-DC5A27?style=for-the-badge)](https://github.com/datouy/FlowOps/releases/latest/download/YunCe-Windows-Portable-0.1.0.zip)
[![版本](https://img.shields.io/badge/version-v0.1.0%20Beta-1f6feb?style=flat-square)](https://github.com/datouy/FlowOps/releases)
[![License](https://img.shields.io/badge/license-MIT-yellow?style=flat-square)](LICENSE)
[![Platform](https://img.shields.io/badge/platform-Windows%2010%20%7C%2011-0078D6?style=flat-square&logo=windows)](https://www.microsoft.com/windows)

[下载体验](#-三步开始) · [查看功能](#-你会得到什么) · [平台状态](#-平台状态) · [反馈问题](https://github.com/datouy/FlowOps/issues/new/choose) · [讨论区](https://github.com/datouy/FlowOps/discussions)

</div>

## 😣 现在的运营方式，常常漏在发布之后

- 抖音、小红书、视频号各有一套私信后台，客户和账号经常对不上。
- 每天消息很多，却不知道谁最想买、谁已经留资、谁该立即回复。
- 出行日期、人数、预算、联系方式散落在聊天记录里，靠人工复制。
- 多账号团队没有统一待办，负责人也不知道今天谁跟进了哪些客户。

云策把“内容发布”接到“私信承接”和“线索跟进”上：**发布只是入口，少漏客户才是结果。**

## ✨ 你会得到什么

- **一个统一收件箱**：按平台、账号、意向和跟进状态查看私信与评论。
- **自动识别高意向客户**：从聊天中提取日期、人数、出发地、预算、公司和联系方式。
- **每天明确的下一步**：按“立即联系 / 优先跟进 / 今日跟进”排序，不靠人脑记。
- **一次管理多平台内容**：AI 文案、内容包、审核、定时发布、失败重试和数据回流。
- **本地掌握数据**：账号、消息、素材和线索默认保存在本机，不依赖云数据库。

| 以前 | 使用云策后 |
| --- | --- |
| 来回切换三个平台查私信 | 一个收件箱统一下发、同步和回复 |
| 靠人工标记“这个客户很重要” | 意向评分、线索字段和优先动作自动生成 |
| 报价信息分散在聊天记录 | 日期、人数、预算、联系方式统一沉淀 |
| 团队不知道今天先做什么 | 今日待办直接列出待回复、待审核和待跟进客户 |

![今日运营驾驶舱](assets/screenshot-today.png)

![统一私信与线索工作台](assets/screenshot-inbox.png)

## 🚀 三步开始

1. 从 [最新 Release](https://github.com/datouy/FlowOps/releases/latest) 下载 `YunCe-Windows-Portable-0.1.0.zip`。
2. 解压到一个普通目录，双击 `start.bat`。
3. 浏览器自动打开后，直接查看内置的示例会话、线索和今日跟进。

体验包已经包含 Python 3.12 和 Chromium，不需要安装 Python、Node.js 或 npm。没有真实账号时展示示例数据；连接真实平台账号后，真实账号优先于示例数据。

> 示例聊天、电话和公司均为假数据，仅用于展示工作流。真实发布、二维码登录和私信发送仍需使用你自己的平台账号验证。

## 🧭 适合谁

**当前最合适：** 同时运营抖音、小红书、视频号，每天收到几十到几百条咨询，需要多人跟进客户的旅行社、本地生活商家、教育/研学机构和代运营团队。

**暂时不太合适：** 只需要单个平台定时发布、没有私信获客需求，或希望通过未授权批量账号大量群发广告的团队。

## 🧩 平台状态

`v0.1.0` 是体验版。平台页面和风控规则会变化，因此本项目不会把尚未用真实账号完成冒烟验证的能力标成“已验证”。

| 平台 | 当前状态 | 仓库包含的能力 | 真实边界 |
| --- | --- | --- | --- |
| 抖音 | Beta | 发布、私信同步、工作台回复、数据回流 | 真实账号 canary 待完成 |
| 小红书 | Beta | 发布、主站私信、工作台回复、数据回流 | 真实账号 canary 待完成 |
| 视频号 | Beta | 发布、私信同步、工作台回复、数据回流 | 真实账号 canary 待完成 |
| 快手 | 实验性 | 发布、登录、部分数据能力 | 无私信工作台；远端终态有限 |
| 微博 | 实验性 | 发布/文章 | 定时和数据能力受平台后台限制 |
| 百家号 | 实验性 | 发布/文章 | 定时和数据能力受平台后台限制 |
| 其他平台 | 未支持 | 上游仓库存在部分适配器，但未纳入当前产品路径 | 不作为本版本承诺 |

完成真实账号验证后，状态才会从 Beta 升级为“已验证”。欢迎在 [平台兼容性 Issue](https://github.com/datouy/FlowOps/issues/new?template=platform_compatibility.yml) 提交可复现结果。

## 🔄 工作流

```mermaid
flowchart LR
  A[内容与素材] --> B[审核/排期]
  B --> C[多平台发布]
  C --> D[统一私信收件箱]
  D --> E[意向识别与字段提取]
  E --> F[线索评分与今日跟进]
  F --> G[回复、留资和成交复盘]
```

核心模块包括：

- 内容生产：AI 文案、平台化内容包、封面、合规检查和素材库。
- 发布执行：任务队列、账号隔离、失败重试、发布日历和发布记录。
- 私信承接：多账号统一收件箱、自动回复草稿、线索字段和跟进阶段。
- 团队协作：成员账号、角色权限、审核流、任务归属和审计记录。
- 本地安全：AES-256-GCM 凭据加密、本机回环监听、SQLite 自动备份。

## 🛡️ 安全与边界

- 默认只监听 `127.0.0.1`，不会直接把工作台暴露到局域网或公网。
- 真实 Cookie、消息、素材和数据库不会提交到 Git；体验包只包含生成的演示数据。
- 定时同步触发的自动回复只生成待人工发送草稿；真实发送需要明确操作。
- 平台页面改版、陌生人私信限制、风控和账号权重仍可能导致同步或发送失败。
- 请只操作你拥有或获得授权的账号，并遵守平台规则和适用的数据保护要求。

## 💻 从源码运行

<details>
<summary>Windows 开发环境安装</summary>

需要 Python 3.12、Node.js 18+、Git 和 Google Chrome。

```powershell
git clone https://github.com/datouy/FlowOps.git
cd FlowOps
python -m venv .venv
.venv\Scripts\pip install -r social-auto-upload-main\requirements.txt
.venv\Scripts\python -m playwright install chromium
.venv\Scripts\python -m patchright install chromium
cd social-auto-upload-main\sau_frontend
npm ci
npm run build
cd ..\..
Copy-Item social-auto-upload-main\.env.example social-auto-upload-main\.env
.\start.bat
```

构建 Windows 便携包：

```powershell
scripts\build-windows-portable.ps1 -Version 0.1.0
```

</details>

## 🤝 反馈与交流

遇到问题时，请优先使用 [GitHub Issues](https://github.com/datouy/FlowOps/issues/new/choose)。提交前请隐藏 Cookie、手机号、微信号、客户姓名和聊截图中的敏感信息。

产品交流、试用反馈和真实平台兼容性验证，可以扫码添加作者微信：

<p align="center">
  <img src="assets/wechat-feedback.jpg" alt="扫码添加云策作者微信" width="280" />
</p>

## 📄 许可证与上游

本项目基于 [dreammis/social-auto-upload](https://github.com/dreammis/social-auto-upload) 二次开发，遵循 MIT License，保留原项目版权声明。云策新增的运营、私信、线索、权限和稳定性部分由 YunCe contributors 维护。

本项目与各内容平台及上游作者没有隶属关系。平台名称和商标归各自权利人所有。
