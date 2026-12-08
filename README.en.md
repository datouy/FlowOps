<div align="center">

<img src="assets/screenshot-today.png" alt="FlowOps YunCe operations workspace" width="960" />

# FlowOps (YunCe)

**A self-hosted workspace for multi-platform social media operations**

Manage account authorization, content, review, scheduling, publishing, post verification, direct messages, comments, leads and performance data in one web application.

[![License](https://img.shields.io/badge/license-MIT-yellow?style=flat-square)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![Vue](https://img.shields.io/badge/Vue-3-4FC08D?style=flat-square&logo=vuedotjs&logoColor=white)](https://vuejs.org/)
[![Flask](https://img.shields.io/badge/Flask-API-000000?style=flat-square&logo=flask&logoColor=white)](https://flask.palletsprojects.com/)
[![SQLite](https://img.shields.io/badge/SQLite-local-003B57?style=flat-square&logo=sqlite&logoColor=white)](https://www.sqlite.org/)

</div>

## Overview

FlowOps, displayed as YunCe in the UI, is a local-first social media operations system. It is based on [dreammis/social-auto-upload](https://github.com/dreammis/social-auto-upload) and extends the original uploader into a broader workflow for content, publishing, account health, messages and analytics.

The application uses a Vue 3 frontend, Flask API, SQLite databases and Playwright/Patchright browser automation. Account credentials, messages, media and operational data are stored locally by default.

Platform pages and risk controls change. Capabilities marked as included below are implemented in this repository; real-account publishing and messaging must still be verified in your own environment.

## Features

### Today dashboard

- Account, publishing, comments, direct messages, lead and synchronization summaries.
- Tasks for pending reviews, failed publishes, unanswered messages, scheduled posts, account health and sync errors.
- Navigation from each operational item to its source workspace.

### Content center

- Content library with titles, descriptions, tags, media and publication status.
- AI copy generation and multi-platform content packs, with local-template fallback when AI is unavailable.
- Topic and knowledge libraries used as generation context.
- Review workflow and a publishing calendar.

### Publishing

- Persistent jobs split into item-by-account subtasks.
- Serial execution per account and parallel execution across accounts.
- Preflight checks for accounts, media, covers and disk space.
- Retry failed items without republishing successful items.
- Post-publication verification for Xiaohongshu, WeChat Channels and Douyin.
- A separate publish executor with leases, heartbeats and restart recovery.

### Messages, comments and leads

- Unified direct-message inbox for Douyin, Xiaohongshu and WeChat Channels.
- Account-scoped message and lead storage.
- Direct replies, comment synchronization and supported comment actions.
- Rule-based and AI-assisted reply drafts with limits, schedules and templates.
- Lead fields, follow-up stages, tags and CSV export.
- Inbound DM webhook with idempotency and request signing.

### Team integrations and durable webhooks

- `GET /api/v2/platforms` is the canonical source for platform labels, content limits, scheduling, drafts, image/text support, and remote verification capabilities.
- Webhook subscriptions and events are stored in `db/event_bus.db`. Events enter the outbox before any HTTP call and remain retryable across Web/Executor restarts.
- `GET /api/v2/webhooks` lists redacted subscriptions and outbox counts. Subscribe, unsubscribe, and test emission use `/api/v2/webhooks/subscribe`, `/unsubscribe`, and `/emit`.
- Deliveries use exponential backoff and reach a `dead` state after the retry limit. Signed deliveries include the event, delivery id, attempt number, and HMAC signature headers.
- Subscription management requires team integration permission and only accepts public HTTPS destinations.

### Analytics and materials

- Performance data for platform works, publication records and lead activity.
- Weekly reports with copy and CSV export.
- Keyword search across platform content with download into the local material library.
- Material tags, MD5 deduplication and publication status.

### Accounts and security

- Official browser login flow for supported platforms.
- Per-account browser profiles, fingerprints and optional proxies.
- AES-256-GCM encrypted storage-state files. Persistent Chromium profiles rely on OS permissions or full-disk encryption.
- Account identity deduplication and health reporting.
- Session keepalive scheduling and remaining-session warnings.
- Personal login, roles, account scopes, TOTP and login rate limits.

## Platform capabilities

| Platform | Login | Publishing | Scheduled publish | Post verification | Analytics | Comments | Direct messages |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Xiaohongshu | Yes | Video, image/text | Yes | Yes | Yes | Yes | Yes |
| WeChat Channels | Yes | Video, image/text, draft | Yes | Yes | Yes | Yes | Yes |
| Douyin | Yes | Video, image/text | Yes | Yes | Yes | Yes | Yes |
| Kuaishou | Yes | Video | Yes | Not integrated | Yes | Yes | - |
| Weibo | Yes | Video | Adapter limitation | Not integrated | - | - | - |
| Baijiahao | Yes | Video | Adapter limitation | Not integrated | - | - | - |
| Hupu | Yes | Video | Not integrated | Not integrated | - | - | - |
| YouTube | Yes | Video | Not integrated | Not integrated | - | - | - |
| TikTok | Yes | Video | Not integrated | Not integrated | - | - | - |
| Alipay Lifestyle | Yes | Video | Not integrated | Not integrated | - | - | - |

## Quick start

### Requirements

- Windows 10/11
- Python 3.10+, preferably 3.12
- Node.js 22+ (frontend tests use Vitest 5; CI builds with Node 22)
- Git
- Google Chrome

### Install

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

### Configure

```powershell
Copy-Item social-auto-upload-main\.env.example social-auto-upload-main\.env
```

Set at least:

```text
YUNCE_HOST=127.0.0.1
YUNCE_PORT=5409
FLOWOPS_SECRET_KEY=replace-with-a-long-random-secret
```

AI content generation is optional. Configure `WB_BASE_URL`, `WB_API_KEY` and `WB_MODEL` to use an OpenAI Responses-compatible endpoint.

The official Douyin OpenAPI CLI runs as an isolated project service instead of being installed on the operator's workstation:

- Docker Compose starts a Python 3.13 `douyin-cli` sidecar with no public host port.
- Open Settings -> Douyin Official API in the web app to save the Open Platform app configuration and complete OAuth.
- OAuth secrets and tokens stay in `deploy/data/douyin-cli/`; the browser only receives masked status and API results.
- The sidecar supports official user info, comment list/reply, enterprise IM, and generic official OpenAPI calls. Existing browser publishing and inbox workflows remain independent.
- Set `DOUYIN_CLI_SERVICE_TOKEN` in production and include `deploy/data/douyin-cli/` in encrypted credential backups.

### Run

```powershell
.\start.bat
```

The launcher checks ports `5409` and `5173`, starts the backend and frontend, and opens `http://localhost:5173/`.

To run the services separately, use `run_backend.bat` and `run_frontend.bat`. Use `run_executor.bat` when the publish executor should run in a separate process.

### Build a portable Windows package

```powershell
.\scripts\build-windows-portable.ps1 -Version 0.1.0
```

## Project layout

```text
FlowOps/
├─ start.bat
├─ run_backend.bat
├─ run_frontend.bat
├─ run_executor.bat
├─ deploy/
├─ docs/
├─ scripts/
└─ social-auto-upload-main/
   ├─ sau_backend.py
   ├─ publish_jobs.py
   ├─ publish_status.py
   ├─ publish_executor.py
   ├─ session_keeper.py
   ├─ account_store.py
   ├─ dm_ops.py
   ├─ comment_sync.py
   ├─ comment_ops.py
   ├─ material_hub.py
   ├─ stats_reflow.py
   ├─ myUtils/platform_registry.py
   ├─ uploader/
   └─ sau_frontend/
```

## Deployment and security

- Local use is supported through the root batch files.
- Server deployment is available under `deploy/`, including Docker, split web/executor mode, backup and smoke-test scripts.
- The backend listens on `127.0.0.1` by default. Remote access requires explicit listener and authentication configuration.
- Credentials, databases, media and logs are excluded from Git by default.
- Store `FLOWOPS_SECRET_KEY` safely. Losing it may make existing encrypted login data unreadable.
- Backups separate business data from account material and exclude `.env.deploy` and `db/.master_key` by default. Encrypt the account archive with `GPG_RECIPIENT` and store it separately.

## Current limits

- Automation depends on platform web pages and selectors, which can change without notice.
- Direct-message sync covers Douyin, Xiaohongshu and WeChat Channels. Comment sync covers Douyin, Xiaohongshu, WeChat Channels and Kuaishou.
- Platforms without post verification can only report “submitted, not verified”.
- The current deployment model uses single-host SQLite and is not horizontally scalable across hosts.
- AI-generated content should be reviewed before publication.

## Repositories

- GitHub: <https://github.com/datouy/FlowOps>
- Gitee: <https://gitee.com/tokyi/flowops>

## License

FlowOps is based on [dreammis/social-auto-upload](https://github.com/dreammis/social-auto-upload), follows the MIT License and preserves the upstream copyright notice. See [LICENSE](LICENSE).
