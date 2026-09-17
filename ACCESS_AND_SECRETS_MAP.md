# Access 与 Secrets 迁移地图

> 本文件只记录名称、位置、权限范围和迁移方法。禁止记录任何值、Token、密码、Cookie、OAuth Secret 或恢复码。

| 服务 | 用途 | 最小权限 | 配置位置 / 名称 | 环境 | 新 Agent/电脑配置 | 验证 |
|---|---|---|---|---|---|---|
| GitHub 私有仓库 | clone、push、Actions、分支状态 | 仓库 Contents read/write；Actions read/dispatch；Administration 仅配置 Variables/Secrets 时临时需要 | 用户 GitHub 登录或 fine-grained PAT；不写入仓库 | 开发机/Agent | 所有者在 GitHub CLI/系统凭据管理器完成登录，授权单一仓库 | `git fetch --all`，读取各分支；在授权变更时 push 测试提交 |
| GitHub Actions 内建令牌 | 工作流读写状态分支、Release | workflow YAML 的 `permissions`；通常 contents:write/actions:read | `GITHUB_TOKEN` / 工作流中的 `github.token` | Actions runner | 自动颁发，无需复制 | 工作流能恢复/保存且审计记录存在 |
| AI Provider | 单一真实 Responses API | 仅模型调用；无账号管理权限 | GitHub Actions Secret `AI_API_KEY`；环境名 `AI_PROVIDER`、`AI_BASE_URL`、`MODEL_FAST`、`MODEL_MAIN`、`MODEL_REASONING` | 仅受控 AI Actions | 所有者在 Repo Settings → Secrets and variables → Actions 添加/轮换；绝不发给 Agent | 只在获批 workflow 中做一次受控调用；Usage 记录 provider/model，日志无 Secret |
| GitHub Repository Variables | 云端运行闸门 | 修改变量需要 repo admin | `CLOUD_ZERO_COST_CONFIRMED`、`CONTENT_OS_PAUSED` | Actions | 所有者在 Actions Variables 设置；值按 Runbook/控制策略 | job 条件与 `cloud_control_gate.py` 结果符合预期 |
| Cloudflare 账号/Pages | 静态站、Functions、部署日志 | Pages 项目编辑；无需全账号权限 | Cloudflare Dashboard 项目 `meihua-control-center`，GitHub integration | Cloudflare | 所有者登录并授权该 Pages 项目和私有仓库 | HTTPS 可访问、deployment 成功、Functions 路由存在 |
| Cloudflare Access | 保护 `/api/*` 与操作员身份 | Access app/policy 管理 | Function env `CF_ACCESS_TEAM_DOMAIN`、`CF_ACCESS_AUD`、`CONTROL_ALLOWED_EMAIL` | Pages Production Functions | 所有者在 Zero Trust 创建/维护 Self-hosted app 与允许身份，在 Pages Variables 中配置 | 登录后 `/api/login` 重定向至 System；未登录返回 401/503，不泄漏数据 |
| GitHub Control Token | Functions 读取状态、写控制平面、dispatch | fine-grained、仅本仓库；Contents read/write、Actions read/write/dispatch，避免额外 scopes | Cloudflare Pages 加密 Secret `GITHUB_CONTROL_TOKEN` | Pages Production Functions | 所有者生成 token 后直接存入 Cloudflare Secret；不得复制给 Agent或写日志 | `/api/live` 可读；一次获批的 pause/resume 使用 version lock 成功并有 receipt |
| 私有 GitHub Release | 长期原图资产 | 由同一 repo token 读取/工作流写入 | 无独立静态 Secret；使用 Actions token或 `GITHUB_CONTROL_TOKEN` | Actions / Functions asset proxy | 随 GitHub 权限迁移 | `/api/asset` 登录后返回合法图片类型；仓库仍 private |
| Cloudflare-GitHub Git integration | Pages 自动部署 | 仅该私有仓库与指定分支 | Cloudflare 内部 OAuth 安装，不导出 Secret | Cloudflare | 所有者重新连接 GitHub App，选择仓库和 `control-center-pages` | push 后出现生产 deployment |

AI Base URL 与模型名不是 Secret，但未经所有者批准不得更改。供应商价格未有可靠明细时不得硬编码单价；Actual Cost 只接受供应商返回值。

## 权限迁移原则

1. 新 Agent 先只读，验证文档与代码。
2. 所有者在各服务原生界面完成授权，Agent不得索取 Secret 文本。
3. 使用最小范围、可撤销凭据；生产与本地凭据分离。
4. 授权后用最小无破坏动作验证；真实 AI、预算变更和发布仍需单独批准。
5. 怀疑泄露时立即暂停、轮换、审计日志；不得把旧值写入事故报告。

## 最终权限补充

| 服务/控制 | 用途 | 最小权限或状态 | 配置位置 / 名称 | 新环境验证 |
|---|---|---|---|---|
| Weekly Autonomous Control | 长期授权周任务创建与恢复，不是 Secret | 仅经 Access 认证的所有者可切换 | 私有 `control-center-pages:control-plane.json` 字段 `autonomous_operation`；同时受 `paused`、`ai_enabled`、`publishing_disabled` 约束 | 登录 Control Center System 读取状态；OFF/ON 写入应产生 receipt；禁止为验证触发 AI |
| Weekly Actions scheduler | 无本地电脑时每日唤醒 | Actions schedule 可运行；仓库保持 private；workflow `contents:write/actions:write` | `.github/workflows/weekly-content-cycle.yml` | Actions 页面可见 cron run；OFF 时只检查控制状态、不创建业务任务 |
| Durable business branch | 跨 run、跨电脑恢复业务状态 | Actions 内建 token 对单仓库 contents:write | `content-os-data:business-state.json` | clone/fetch 后校验 `meihua-portable-v1` 与 sha256；不得打印完整文件到日志 |
| Durable image Releases | 合格原图长期保存 | 单仓库 Release read/write；Function 只需读取 | 私有 GitHub Release assets；业务记录保存 asset ID | 认证 `/api/asset` 返回允许的图片 MIME、ETag 和 private cache；不得公开 Release URL/token |

Cloudflare Pages 当前还依赖 GitHub 集成对 `control-center-pages` 的自动部署授权。新 Agent 若只获得仓库权限，可以修改和 push，但不能查看 Cloudflare deployment 日志、Access policy 或 Production Variables；这三项仍需所有者在 Cloudflare 原生界面单独授权。

日常 Autonomous ON 不构成对以下事项的授权：更换 Provider/Base URL/模型、提高预算、创建或轮换 Secret、修改 Access policy、真实 AI 诊断调用、真实平台发布、删除长期数据。正常 Weekly Automation 只能在已经配置的现有 Guardrails 与账户额度内运行。
