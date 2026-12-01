<div align="center">

<img src="assets/social-preview.png" alt="YunCe - turn social DMs into actionable leads" width="100%" />

# YunCe

**Turn Douyin, Xiaohongshu and WeChat Channels DMs into actionable sales leads.**

A local-first social operations workbench for travel agencies, local businesses and content teams: publish in one place, combine conversations in one inbox, extract travel dates / party size / budget, and see who to contact next.

[![Windows demo](https://img.shields.io/badge/download-Windows%20demo-DC5A27?style=for-the-badge)](https://github.com/datouy/FlowOps/releases/latest/download/YunCe-Windows-Portable-0.1.0.zip)
[![Version](https://img.shields.io/badge/version-v0.1.0%20Beta-1f6feb?style=flat-square)](https://github.com/datouy/FlowOps/releases)
[![License](https://img.shields.io/badge/license-MIT-yellow?style=flat-square)](LICENSE)

[Quick start](#-quick-start) · [Platform status](#-platform-status) · [Report an issue](https://github.com/datouy/FlowOps/issues/new/choose) · [Discussions](https://github.com/datouy/FlowOps/discussions)

</div>

## The problem

Content publishing is only half of social operations. Leads arrive through multiple DM inboxes, while customer dates, party sizes, budgets and contact details remain scattered across chats. Teams lose time switching accounts and often do not know which customer needs attention first.

YunCe connects publishing, inbound conversations, lead extraction and follow-up priorities in one local workbench.

## What you get

- One inbox across platform accounts, with conversation ownership kept clear.
- Intent detection and structured lead fields for dates, party size, origin, budget and contact details.
- A daily priority queue with recommended next actions.
- Multi-platform content generation, review, scheduling, publish retries and metrics.
- A local SQLite data store, encrypted credentials and no required cloud account.

![Today dashboard](assets/screenshot-today.png)

![Unified inbox](assets/screenshot-inbox.png)

## 🚀 Quick start

1. Download `YunCe-Windows-Portable-0.1.0.zip` from the [latest release](https://github.com/datouy/FlowOps/releases/latest).
2. Extract the archive and double-click `start.bat`.
3. The sample inbox, leads and follow-up priorities load automatically.

The package includes Python 3.12 and Chromium. Python, Node.js and npm are not required. Sample data is shown only when no real account is connected; real accounts take precedence.

## 🧩 Platform status

`v0.1.0` is a beta. A platform is not labelled verified until a real-account canary has passed.

| Platform | Status | Included in this repository | Current boundary |
| --- | --- | --- | --- |
| Douyin | Beta | Publish, DM sync, workbench replies, analytics | Real-account canary pending |
| Xiaohongshu | Beta | Publish, main-site DMs, replies, analytics | Real-account canary pending |
| WeChat Channels | Beta | Publish, DM sync, replies, analytics | Real-account canary pending |
| Kuaishou | Experimental | Publish, login, partial analytics | No unified DM workbench |
| Weibo / Baijiahao | Experimental | Publishing / articles | Scheduling and analytics vary by platform |
| Other platforms | Unsupported | Some upstream adapters remain in the tree | Not a v0.1.0 commitment |

Platform pages and risk-control policies change. Use only accounts you own or are authorized to operate.

## 🔐 Security and limits

- The service listens on `127.0.0.1` by default.
- Credentials, messages, media and SQLite data remain local and are excluded from Git.
- Scheduled auto-replies create drafts requiring human confirmation.
- Real publishing, QR login and DM sending must be validated in your own environment.
- Platform page changes, stranger-DM restrictions, risk controls and account status can prevent a sync or send.

## 💻 Source setup

<details>
<summary>Windows development setup</summary>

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

Build the portable package with:

```powershell
scripts\build-windows-portable.ps1 -Version 0.1.0
```

</details>

## Feedback

Use [GitHub Issues](https://github.com/datouy/FlowOps/issues/new/choose) for reproducible bugs and feature requests. Remove cookies, phone numbers, customer names and other sensitive data from screenshots and logs.

For product discussion or a guided trial, scan the author's WeChat QR code:

<p align="center">
  <img src="assets/wechat-feedback.jpg" alt="Scan to contact the YunCe author on WeChat" width="280" />
</p>

## License

YunCe is based on [dreammis/social-auto-upload](https://github.com/dreammis/social-auto-upload) and is distributed under the MIT License. Original copyright notices are preserved. YunCe is not affiliated with any social platform or with the upstream author.
