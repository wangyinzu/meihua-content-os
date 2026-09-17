# Spark Handoff Launch Package

> 基线：`main:b579c5b`、`control-center-pages:9d72221`、`content-os-data:c3527bb`。仓库为 `wangyinzu/meihua-content-os`，生产站点为 `https://meihua-control-center.pages.dev`。本文件不包含任何凭证值。

## Phase 1 - Read-Only Audit

### 交给 Spark 的材料

Spark 通过 GitHub 私有仓库只读访问取得以下文件和分支，不需要单独发送压缩包：

1. `PROJECT_HANDOFF.md`
2. `SPARK_AUDIT_BRIEF.md`
3. `AGENT_ONBOARDING.md`
4. `OPERATIONS_RUNBOOK.md`
5. `ACCESS_AND_SECRETS_MAP.md`
6. `MIGRATION_CHECKLIST.md`
7. 本文件 `SPARK_HANDOFF_LAUNCH_PACKAGE.md`
8. `main`：后端、测试、规则、GitHub Actions。
9. `control-center-pages`：Web App、Functions、控制协议和部署源。
10. `content-os-data`：只读审计 `business-state.json`、提交历史和恢复结构。
11. `control-center-live`：历史分支，仅用于差异审计。

### Phase 1 权限

| 对象 | 应授予 | 说明 |
|---|---|---|
| GitHub 私有仓库 | Repository role: **Read**，仅 `wangyinzu/meihua-content-os` | 可 clone/fetch、读全部分支、commits、Actions 运行日志和可见 artifacts；不能 push、dispatch、改 Variables/Secrets 或仓库设置。 |
| GitHub Actions | 随仓库 Read 的只读查看 | 只看 workflow 文件、历史 runs、日志、结论和 artifacts；不点 Re-run、Run workflow、Cancel。 |
| `content-os-data` | GitHub Read | 只读 branch 和 `business-state.json`；不得手改、提交或恢复到生产。 |
| Control Center | 公开站点页面观察；必要状态由所有者提供已脱敏导出或屏幕共享 | 当前 Access 身份同时可到达 `/api/live` 和 `/api/control`，没有独立只读角色，因此 Phase 1 不把 Spark 身份加入 Access allow policy。 |
| Cloudflare | 默认不授予 | 代码、Functions 和 Pages 配置可由仓库审计。若必须独立核对 deployment 日志，可临时授予仅分析/只读角色，但不要授予 Pages 编辑、Workers 编辑、Access 管理或 DNS 编辑。 |
| AI Provider | 不授予 | 只审计 adapter、Guardrails、Usage 记录和 Secret 引用；不进入供应商控制台。 |

### Phase 1 明确禁止

- 不提供任何 API Key、PAT、Cloudflare Token、密码、Cookie、OAuth Secret、恢复码或现有凭证值。
- 不授予 GitHub Write/Maintain/Admin、Actions dispatch、Secrets/Variables 管理权限。
- 不授予 Cloudflare Pages/Workers 编辑、部署、Access policy、DNS 或账号管理权限。
- 不添加 Spark 身份到当前 Control Center Access allow policy。
- 不允许修改代码、分支、数据、Release assets、生产状态、Autonomous Operation、AI Gate 或 Publishing 状态。
- 不触发 Actions、AI、Discovery、URL Import、部署或真实发布。

### Phase 1 授权步骤

1. GitHub 打开仓库 `Settings` -> `Collaborators and teams`（组织仓库则为 `Manage access`）。
2. 选择 `Add people`，添加 Spark 使用的 GitHub 身份，Repository role 选择 `Read`。
3. 不创建 PAT 给 Spark，不把已有 Token 发给 Spark。
4. Spark 接受邀请后 clone 仓库并执行 `git fetch --all --prune`。
5. Phase 1 完成后可立即从同一页面移除该身份，或在进入 Phase 2 时调整角色。

### Phase 1 Prompt

```text
你正在执行 MEIHUA Content OS 的 Phase 1 Read-Only Audit。你没有任何历史聊天，也不得依赖 Codex。仓库是私有的 wangyinzu/meihua-content-os；先记录并核对 main、control-center-pages、content-os-data、control-center-live 的当前 HEAD。首先阅读 PROJECT_HANDOFF.md、SPARK_AUDIT_BRIEF.md、AGENT_ONBOARDING.md、OPERATIONS_RUNBOOK.md、ACCESS_AND_SECRETS_MAP.md、MIGRATION_CHECKLIST.md、SPARK_HANDOFF_LAUNCH_PACKAGE.md，但不要相信其中结论，必须用代码、Git 历史、workflow、配置引用、测试和只读生产证据独立核验。

从零建立产品目标、V1边界、系统架构、数据流、状态真相源和部署关系。逐项审计：Weekly Automation；周四补库、周五至周日生产、周一交付；7天 x 主稿/备选共14篇；Autonomous Operation；No-Codex Survival；run-owned AI Gate；Guardrails、预算、Token、频率、有限重试、幂等；checkpoint/recovery；Provider timeout/recoverable；Discovery、Source Registry、URL Import；Asset Library、Fact Registry、九图与长期资产；Control Center 六个页面、实时 API、图片代理和控制协议；Cloudflare Pages/Functions/Access；GitHub Actions；content-os-data persistence；Review Gate、ready_to_publish、Publish Package、Human Last Mile；Content Memory、Strategy Memory、Analytics、Learning Loop。

主动寻找：假自动化；只有 UI 没有后端；隐藏的 Codex、本地电脑或短期 artifact 依赖；跨周调度无法存活；数据或图片丢失；Mock 与 Production 混淆；Secret 进入代码、日志、前端或响应；AI Gate 无法关闭；预算/调用失控；成功 AI 工作被重复；恢复覆盖新状态；未授权发布；Access 绕过；部署分支与线上不一致。

在无 Secret 环境运行安全的只读/本地测试，不触发任何 workflow、AI、Discovery、URL Import、部署或生产写入。对每个核心能力标记 Verified / Partially Verified / Unverified / Failed，并给出文件、提交、测试、运行记录或生产证据；区分“代码链路验证”“云端部署可达”“真实 AI 生产完成”。记录所有证据缺口，不把 Mock 成功写成真实生产成功。

最终提交一份面向非程序员的《新维护者接管审计报告》，包含：明确结论、能力状态表、关键证据、风险严重度、数据与安全边界、仍需所有者提供的只读证据，以及是否建议进入 Phase 2。Phase 1 严禁修改代码、数据、分支、部署、Secrets、生产状态、Autonomous Operation、AI Gate、预算或 Publishing。
```

## Phase 2 - Full Maintainer Takeover

只有所有者确认 Phase 1 报告可接受后进入。原则是 Spark 获得执行维护所需的身份权限，但 Secret 值继续由所有者直接存入 GitHub/Cloudflare；Spark 不需要读取或导出值。

### Access Matrix

| 服务/对象 | 用途 | Phase 1 | Phase 2 最小权限 | Secret/变量名称 | 实际存储位置 | 重新授权 | 验证 | 撤销 |
|---|---|---|---|---|---|---|---|---|
| GitHub repository | clone、分支、PR、维护 | Read | Write；需要改仓库设置时由所有者临时执行，不常驻 Admin | 登录会话或 Spark 自有 fine-grained PAT；不复用现有 PAT | Spark 的 GitHub/系统凭据库，不进仓库 | Repository `Settings` -> `Collaborators and teams` -> 将身份改为 Write | 新安全分支 push 成功；不能读取 Secret 值 | 降回 Read 或 Remove access；撤销 Spark 自有 PAT |
| `main` | 后端、测试、workflows | Read | 建分支、PR/push；受分支保护时经 PR | 无额外 Secret | GitHub | 随 repo Write | 最小文档变更分支、225 测试 | 删除演习分支、revert/关闭 PR、降权 |
| `control-center-pages` | Web App、Functions、部署源 | Read | 建分支、push/PR；生产部署仍走现有 Git 集成 | 无额外 Secret | GitHub | 随 repo Write | 26 项 API 测试；安全分支 push；预览或生产部署按批准范围核验 | revert commit；Cloudflare rollback；降权 |
| `content-os-data` | 长期业务状态 | Read | 日常不手写；只允许既有 persistence/workflow 的受控写入 | `GITHUB_TOKEN` 自动令牌 | GitHub Actions 临时颁发 | workflow YAML 保持 `contents:write`；无需给 Spark值 | portable hash、提交 receipt、旧状态未覆盖新状态 | 暂停 workflow、撤销 repo Write；按 runbook 恢复 |
| GitHub Actions | scheduler、测试、恢复、投影 | Read runs/logs | Actions Read + workflow dispatch（由 repo Write 提供）；Secrets 管理由所有者保留 | `GITHUB_TOKEN` / `github.token` | 每次 Actions run 自动颁发 | 不手工迁移；工作流声明 permissions | 仅运行无 AI、无发布的接管演习 workflow；检查 run/receipt | 取消 Spark repo Write；禁用对应 workflow |
| Actions Secret | 真实 AI 工作流 | 无 | Spark 不读取值；所有者可保留/更新；真实 AI 另行逐次授权 | `AI_API_KEY` | GitHub repo `Settings` -> `Secrets and variables` -> `Actions` -> Secrets | 所有者本人在网页新增/轮换，不把值交给 Spark | 仅在未来获批的受控真实 AI run 验证；日志必须脱敏 | Delete/rotate Secret；关闭 AI Gate |
| Actions Variables | 云端采集/暂停闸门 | 只读名称和代码引用 | Spark可提出修改；变量写入建议由所有者执行或临时授予 Admin | `CLOUD_ZERO_COST_CONFIRMED`, `CONTENT_OS_PAUSED` | GitHub repo Actions Variables | 所有者在 `Settings` -> `Secrets and variables` -> `Actions` -> Variables | workflow gate 与 System 状态一致 | 恢复原值；撤销 Admin |
| AI Provider 配置 | 单一 Provider、模型和 endpoint | 读代码引用 | 可改 adapter/config 的代码；供应商账号管理仍由所有者 | `AI_PROVIDER`, `AI_BASE_URL`, `MODEL_FAST`, `MODEL_MAIN`, `MODEL_REASONING` | workflow/env 配置；具体以当前 workflow 为准 | 代码变更走 PR；供应商侧授权由所有者执行 | Mock/contract 测试；真实调用需单独批准 | revert 配置；移除账号成员 |
| AI Provider 控制台 | 额度、账单、Key 管理 | 无 | 默认仍不授予；若需要，可给 Usage/Billing Read，Key Admin 由所有者保留 | Provider API Key（不记录值） | Provider Secret store + GitHub `AI_API_KEY` | 所有者在供应商原生控制台邀请独立成员或自行操作 | 查看 Usage 与系统记录对账；不得创建测试调用 | 移除成员、轮换 Key、撤销会话 |
| Cloudflare account / Pages | 托管站点、deployment 日志 | 默认无 | 仅目标账号/项目的 Pages/Workers 编辑权限；不授予 Billing/全局 Admin | 无需导出 Token | Cloudflare 账号成员授权 | Dashboard -> Manage Account -> Members -> Invite；限制到相关账号并选择能管理 Pages/Workers 的最小角色 | 查看 `meihua-control-center`；检查 deployments；做批准的最小部署演习 | Members 中移除或降为只读；rollback deployment |
| Cloudflare Pages | 静态站部署 | 无或只读 | 编辑 `meihua-control-center` 项目、查看部署、执行 rollback | GitHub integration OAuth（不可导出） | Cloudflare Pages 项目内部 | Pages 项目 `Settings` -> `Builds & deployments`；必要时由所有者重新连接 GitHub App，仅选该私库 | push `control-center-pages` 后 deployment 对应 commit；HTTPS 通过 | Disconnect Git integration 或移除成员；rollback |
| Cloudflare Functions | `/api/live`、`/api/control`、`/api/asset` | 读仓库源码 | 随 Pages 项目部署与日志权限 | 见下列 Pages Variables/Secrets | Pages Production environment | 随 Pages 权限；Secret 值仍由所有者维护 | 未认证被拦截；认证后 live 可读；asset MIME/ETag 正确 | rollback Pages；移除成员 |
| Cloudflare Access | `/api/*` 身份边界 | 不授予 | 仅在确需维护 policy 时授予 Access 应用管理权限；日常代码维护无需 | `CF_ACCESS_TEAM_DOMAIN`, `CF_ACCESS_AUD`, `CONTROL_ALLOWED_EMAIL` | Pages Production Variables；Access app/policy 在 Zero Trust | Zero Trust -> Access -> Applications -> 当前 self-hosted app；账号成员权限在 Manage Account -> Members | 未允许身份无法访问；允许身份 JWT aud/email 正确 | 从 policy 移除身份；撤销成员；轮换 Access 配置 |
| Control Center authenticated API | 实时状态与受审计控制 | 不授予（当前无只读角色） | 将 Spark 独立邮箱加入 Access allow policy 后可操作；首次演习只读 `/api/live`，不得调用 `/api/control` | 无浏览器端 Secret；依赖 Access 身份 | Cloudflare Access | 所有者在 Access app policy 中加入 Spark 独立身份；不要共享自己的登录/Cookie | Spark 独立登录；`/api/live` 成功；所有写入必须有 owner 批准和 receipt | 从 Access policy 移除 Spark 邮箱；撤销会话 |
| GitHub Control Token | Functions 读取私库状态、写控制平面、dispatch | 无 | Spark不读取值；所有者维护即可 | `GITHUB_CONTROL_TOKEN` | Cloudflare Pages Production **encrypted Secret** | 所有者生成仅该仓库的 fine-grained token：Contents read/write、Actions read/write；直接粘贴到 Cloudflare，不经聊天 | `/api/live` 可读；未来获批控制产生 versioned receipt；日志无值 | Cloudflare 删除 Secret；GitHub revoke token；立即轮换 |
| Pages Production Variables | Access 验证和允许身份 | 无 | Spark可看名称/非敏感配置；变更需 owner 批准 | `CF_ACCESS_TEAM_DOMAIN`, `CF_ACCESS_AUD`, `CONTROL_ALLOWED_EMAIL` | Cloudflare Pages -> `meihua-control-center` -> Settings -> Variables and Secrets -> Production | 所有者或获批 Pages 管理者录入；Secret 类型保持加密项加密 | deployment 后 Access 登录与 401/403 路径正确 | 恢复旧值、rollback、撤销成员 |
| Cloudflare-GitHub integration | 私库自动部署 | 无 | 保持现有安装；必要时由所有者重新授权 | OAuth installation，不可导出 | Cloudflare/GitHub App 内部 | Cloudflare Pages `Builds & deployments` 重新连接；GitHub 仅授权该仓库 | commit 与 deployment SHA 一致 | GitHub Settings -> Applications 撤销，或 Pages disconnect |
| Durable Release assets | 长期原图 | GitHub Read 可审计元数据 | workflow/Function 受控读写；Spark不直接下载 Token | 使用 `GITHUB_TOKEN` 或 `GITHUB_CONTROL_TOKEN`，无独立 Secret | Private GitHub Releases | 随既有 GitHub/Cloudflare授权 | 认证 `/api/asset` 返回合法 MIME、ETag；链接不公开 | 撤销 token/权限；暂停 workflow |
| 当前域名/HTTPS | 公开入口 | 公开访问 | Pages 项目维护 | 无 | `https://meihua-control-center.pages.dev` | 无购买域名或 DNS 迁移；随 Pages 项目存在 | HTTPS、Pages certificate、Toronto/北美响应 | rollback/暂停 Pages；无需处理第三方 DNS |
| DNS | 当前无自定义域名依赖 | 无 | 无需授权 | 无 | Cloudflare Pages 默认 `pages.dev` | 不适用 | Pages 默认域名解析正常 | 不适用 |

### Phase 2 网页授权顺序

1. **GitHub**：仓库 `Settings` -> `Collaborators and teams` -> 将 Spark 身份由 Read 改为 Write。不要给 Admin。
2. **Cloudflare**：Dashboard -> `Manage Account` -> `Members` -> `Invite`，仅选择当前账号及能维护 Pages/Workers 的最小角色。不要给 Billing 或 Super Administrator。
3. **Cloudflare Access（确需维护时）**：Zero Trust -> `Access` -> `Applications` -> 当前 self-hosted application -> Policies，把 Spark 的独立邮箱加入允许策略。不要共享你的 Cookie 或一次性验证码。
4. **Secrets**：GitHub `Settings` -> `Secrets and variables` -> `Actions` 与 Cloudflare Pages `Settings` -> `Variables and Secrets` 由你本人维护。Spark只确认名称存在，不查看值。
5. **AI Provider**：默认不邀请。需要核对账单时只给 Usage/Billing Read；Key 创建、轮换和额度管理仍由你本人完成。

### Phase 2 Prompt

```text
Phase 1 审计已由所有者确认通过。现在执行 MEIHUA Content OS 的 Phase 2 Full Maintainer Takeover。以远端当前 main、control-center-pages、content-os-data 和生产配置为事实来源，先确认授权范围，不索取、读取、导出或记录任何 Secret 值。

第一次操作必须是最小、可逆、无业务影响的接管演习：
1. 只读获取最新生产状态、Actions 状态、三个生产分支 HEAD 和 Control Center deployment SHA；确认 Publishing OFF，记录 Autonomous Operation 与 AI Gate，但不得修改它们。
2. 从最新 main 创建独立安全分支 spark-takeover-drill-YYYYMMDD，不直接提交到生产分支。
3. 只做一个无业务影响的文档变更，例如在接管演习记录中加入 UTC 时间、基线 commit 和“NO AI / NO PUBLISH”；不得改代码、数据、workflow、预算、控制平面或 Secret。
4. 在无 Secret 环境运行 Python 225 项与 Control Center 26 项测试，并执行 git diff/Secret 扫描。
5. push 安全分支，确认 GitHub 权限、审计记录和 branch isolation；优先使用 PR/preview。不得触发真实 AI、Discovery、URL Import 或真实发布。
6. 按现有 Cloudflare Git 集成查看与该提交对应的预览部署；若现有配置只对 control-center-pages 生产分支部署，不要为了演习改生产配置，只验证当前生产 deployment 与 Git commit 的映射。
7. rollback：关闭未合并 PR、删除演习分支；若产生预览 deployment 则保留审计记录并停止使用。确认 main、control-center-pages、content-os-data、生产站点和控制状态均未改变。

演习后提交 Maintainer Takeover Report：读取到的基线、授权验证、测试结果、push/preview 证据、rollback 证据、未获得的权限、所有生产状态未改变的证明。后续维护遵守 OPERATIONS_RUNBOOK.md 和 ACCESS_AND_SECRETS_MAP.md。除非所有者另行明确授权，不调用真实 AI，不真实发布，不改变 Autonomous Operation、AI Gate、Guardrails、Provider、模型、预算、Secrets、Access policy 或长期业务数据。
```

## 所有者执行清单

1. **现在给 Spark**：GitHub 私库 Read 权限；让它从仓库读取七份交接文件和四个分支。不给 Cloudflare、Control Center 登录、Secret 或写权限。
2. **Phase 1 后检查**：看它是否逐项给出 `Verified / Partially Verified / Unverified / Failed`、证据、风险和 Phase 2 建议；重点看是否区分代码验证、云端可达和真实 AI 生产。
3. **满意后授权 Phase 2**：GitHub 提升为 Write；Cloudflare 仅授予目标 Pages/Workers 的最小维护角色；确需控制 API 时才把 Spark 独立邮箱加入 Access。Secrets 继续由你本人留在原生后台。
4. **确认完全接管**：Spark 完成安全分支 -> 测试 -> push -> preview/部署映射 -> rollback 演习，并证明生产分支、业务状态、Autonomous Operation、AI Gate、Publishing 均未被改变。

## 换电脑结论

可以换电脑接管代码、测试、部署与运维，但网页后台权限不会随 Git 仓库自动迁移。新电脑需要你分别重新登录 GitHub、Cloudflare 和必要的 AI Provider 账号，并完成 MFA；Cloudflare Access 也需要通过允许邮箱重新认证。现有 Secret 值不需要导出到新电脑：`AI_API_KEY` 留在 GitHub Actions，`GITHUB_CONTROL_TOKEN` 留在 Cloudflare encrypted Secret，Cloudflare-GitHub OAuth 留在服务端。只要你仍能登录这些账号、完成 MFA并保有恢复方式，新电脑可以管理本任务涉及的仓库、Actions、Pages、Functions、Access、Control Center 和供应商后台；如果账号或 MFA 恢复权丢失，仅凭交接文档和代码不能恢复网页后台所有权。
