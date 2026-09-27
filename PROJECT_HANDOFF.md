# MEIHUA Content OS 项目交接

> 状态基线：2026-09-17。事实来源为 `main`、`content-os-data`、`control-center-pages`、GitHub Actions 和线上 Control Center；不得用聊天记录替代仓库事实。

## 1. 产品目标与 V1 边界

MEIHUA Content OS 是美华建设的建筑内容生产系统。程序负责采集、纪律、状态与审计，AI 负责受约束的理解和内容判断，Control Center 负责观察与控制。V1 目标是 **95% 自动化 + 人工完成平台发布**。

自动链路：Discovery / URL Import → Fact Registry / Asset Library → 九图门槛 → AI 视觉理解 → 选题、封面、排序、双平台独立文案 → Fact Check / 独立 Review → Review Gate → Publish Package → `ready_to_publish`。人工在抖音、小红书官方界面发布并回填链接/ID；系统再接收 24h/72h/7d 指标进入 Analytics、Memory 与 Learning。

硬边界：真实发布关闭；只有一个 OpenAI-compatible AI Provider；不得绕过 robots、登录、付费墙或明确禁止使用；第三方案例不得暗示美华参与；图文至少 9 张高清、有效、非近似重复图片；无真实数据时不得生成运营结论。

## 2. 系统架构与数据流

```text
公开 HTTPS 来源 / 人工 URL
  -> public_assets.py / architecture_source_registry.py / cloud_url_import.py
  -> image_policy.py（尺寸、SHA-256、dHash、九图）
  -> Fact Registry + Asset Library
  -> durable_assets.py（长期原图） + persistence.py（业务状态）
  -> model_adapter.py / responses_decoder.py / ai_guardrails.py
  -> ai_decision.py / nine_image_ai.py / six_project_production.py
  -> Review Gate / revisions / reviews / approvals
  -> Human Last Mile Publish Package
  -> Analytics -> Content Memory -> Strategy Memory -> Learning
  -> cloud_cockpit_snapshot.py -> control-center-pages -> Cloudflare Pages/Functions
```

运行时 SQLite 是执行视图；`persistence.py` 将允许长期保存的表和非秘密配置导出为可校验的 `meihua-portable-v1`。`content-os-data` 是长期业务状态分支。原图不依赖 128 MB 临时 checkpoint：合格资产通过私有 GitHub Release 持久化，checkpoint 仅用于短期恢复缓存。

## 3. Control Center

公开入口：`https://meihua-control-center.pages.dev/`。页面为静态前端，受保护实时数据和写操作走 Pages Functions；Secret 永不进入浏览器。

| 页面 | 真实功能 |
|---|---|
| Today | 系统状态、Discover→Learn 轨迹、当前研究、研究日志、记忆摘要 |
| Research | 项目、素材、来源、视觉观察、淘汰理由、URL Import |
| Content | 最终作品、平台切换、封面与顺序、文案、Review Gate、待发布包 |
| Intelligence | Content/Strategy Memory、实验、证据关系；数据不足时显示空状态 |
| Usage | 调用时间、模型、任务、输入/输出/推理 Token、成功失败；Reserved 与 Actual Cost 分开 |
| System | Online/Working/Degraded/Paused/Recoverable、Actions、Provider、Queue、预算、频率、错误、暂停/恢复和 AI 开关 |

交互包括项目/图片详情层、点击外部空白关闭、日志分页、响应式桌面/iPad/手机布局。正常 UI 必须把 evidence 和内部对象转换为人类可读摘要，禁止显示原始 JSON、hash、数据库对象或调试日志。

## 4. Discovery、来源与 URL Import

`architecture_source_registry.py` 管理事务所来源状态与样本产出；`public_assets.py` 负责索引、分类、分页和项目链接发现，按来源轮转，单源失败自动跳过。采集分批、有 checkpoint、遵守 60 MB 单批下载限制，不靠提高上限解决库存。

库存定义：Healthy ≥30 个九图项目；Low 15–29；Critical <15。Route A 允许 `rights=unknown` 进入私有候选和 AI 准备，但不表示已获授权；明确禁止转载、付费授权限制或撤下要求仍硬阻断。

Control Center 的“添加项目链接”写入私有 `control-plane.json`，Function 触发 `content_os_url_import` repository dispatch，`url-import.yml` 复用同一验证、采集、去重、九图、Fact/Asset 与持久化链路。

## 5. 数据、持久化与记忆

- `content_os.py`：项目、事实、资产、内容、版本、审核、批准、计划、事件链。
- `pipeline.py`：运行状态、发布任务状态机、幂等键、租约、尝试、通知、快照。
- `learning.py` / `analytics.py`：真实发布指标、内容记忆、策略记忆、实验与报告。
- `persistence.py`：白名单表导出/恢复、schema 校验、完整性 hash。
- `durable_assets.py`：长期原图保存与恢复；临时 artifact 不是业务真相源。
- `cloud_checkpoint.py`：短期可丢弃恢复包。

截至基线，`content-os-data` 的 `live_ai` 有 7 项目、69 资产、7 内容、21 AI 调用、3 AI 决策、18 revisions、6 reviews；Content/Strategy Memory 与实验仍为 0，因为没有真实发布数据。公开素材严格库存已显示 7 个九图合格项目，仍为 Critical。

## 6. AI 与生产链路

Provider 类型为 `openai_compatible`，Responses endpoint 的 Base URL 和模型由工作流环境配置。普通 JSON 与正式 SSE 均由 `responses_decoder.py` 解析；SSE 优先 `response.completed.output`，为空时从 `response.output_item.done` 重建。正文再进入现有 JSON 校验。

模型职责：FAST/MAIN/REASONING 均使用 `gpt-6-luna`，Responses API 显式使用 `reasoning.effort=medium`；仅复杂异常诊断或关键终审可临时升至 `high`。Provider、Base URL、模型不可由接管 Agent自行更改。

`ai_call_admission` 以环境、task type、content ID、input version/cache key 去重；成功结果默认复用，只有输入变化或明确 force regenerate 才允许重算。调用日志保留 provider/model/task/tokens/reasoning/latency/attempt/cost source/error，实际费用不可用时必须显示 unavailable。

## 7. Guardrails

- Asia/Shanghai 时间窗；窗口外只有明确 `manual_override` 可调用。
- AI task whitelist；真实 AI 总开关与云端 Control Gate 双重限制。
- 每小时 10 次、每天 30 次；单次 FAST $0.50、MAIN/REASONING $1.50。
- 预算、Token 估计、调用状态或时间窗无法确认时 fail closed。
- `upstream_error`、timeout、rate limit 可指数退避最多 2 次；401/403、参数、解析错误不可套用。
- Reserved Budget 是保守占位，Actual Cost 仅记录供应商明确返回的费用。
- 发布默认关闭；Control Center 的 `publishing_disabled` 被服务端强制为 `true`。

当前 `six-project-production.yml` 使用一次性 `SIX_PROJECT_PERIOD_BUDGET_63` 授权标志，脚本内临时 period caps 为 daily 42 / weekly 63 / cumulative 63。它是本次六项目生产的显式临时配置，不是常规默认值；任何调整都需所有者批准。

## 8. Review、Publishing 与 Human Last Mile

Review Gate 对每个平台独立检查：九图、去重、事实、来源、品牌、视觉证据、独立 AI Review、版本绑定与人工批准。AI 完成后先到 `needs_approval`；所有者批准后才到 `ready_to_publish`。

Rights / Admission 分为两级库存：`production_candidate_inventory` 允许符合素材质量、来源与访问限制要求的项目进入内部 Production；缺少明确商业授权时标记 `rights_pending / not_publishable`。`publish_cleared_inventory` 仅统计 Owner 对对应平台明确批准的项目，且项目/素材/rights metadata 发生变化会使批准失效。**安全待办：启用真实 Publishing 前，必须将 Rights 批准动作接入可验证的 Owner 身份认证；当前 CLI 的 Owner 字段是调用者声明，不能证明其真实身份。** 在完成认证前保持 `publishing_disabled=true`，不得将 CLI 声明视为真实 Owner 身份验证。

Publish Package 包含最终图片、顺序、封面、标题、正文、hashtags、建议时间、content_id 和平台版本。`OfficialAdapter` 保留未来官方 API 能力；当前抖音/小红书没有适用权限，因此最后提交必须人工完成。发布状态链已经建模，但真实 API 提交关闭。

## 9. 云端与分支

- GitHub 私有仓库：`wangyinzu/meihua-content-os`
- `main`：后端、测试、工作流。
- `content-os-data`：长期可移植业务状态 `business-state.json`；不得手工改写。
- `control-center-pages`：Cloudflare Pages 源、Functions、控制平面和派生视图。
- `control-center-live`：历史/集成分支；修改前先比较用途，不把它当当前生产站源。
- Cloudflare Pages 项目：`meihua-control-center`，生产域名见上；GitHub Private 保持私有。

Pages Functions `/api/live`、`/api/control`、`/api/asset`、`/api/login` 通过 Cloudflare Access JWT 验证身份，再以最小权限 GitHub token 读取/写入私有仓库。静态前端不可获得该 token。

## 10. 六项目生产任务历史快照（Run #8）

> 本节保留当时的审计记录；当前状态以第 13 节为准。

目标：Villa HA、Valley Headquarters and Ethan & the Bean、eleven50、Shinnecock、Casa Akíga、Stony Hill。Villa DR 只有 6 张有效图，继续硬阻断。

Villa HA 视觉结果已缓存；文案阶段连续出现供应商 TimeoutError。提交 `614f30f` 修复了单项目暂停导致整批停止的问题。Run #8（ID `35196561220`）已成功结束工作流，但业务任务未完成：Villa HA 为 `transient_resume_attempts_exhausted`，其余五项均为 `StopIteration`。Run #8 后长期状态为 21 次 AI 调用，周预算口径（已知费用或预留）$26.50，Actual Cost 仍 unavailable。接管者必须先从 `content-os-data` 和该 artifact 诊断 `StopIteration`，补测试并最小修复；禁止盲目重跑或再次尝试 Villa HA 同一输入。

完成标准：6 个项目各有两平台九图成品、独立 Review、Review Gate `needs_approval`，人工批准后进入 `ready_to_publish`；`publish_jobs=0` 且真实发布关闭。

## 11. 已知问题与技术债

1. 当前供应商会出现 timeout/upstream/gateway concurrency；恢复必须按 cache key 和有限重试。
2. Control Center 数据由私有分支投影与实时 Function 拼接，投影可能落后于最新工作流数分钟。
3. GitHub Actions 使用的 Node 20 action runtime出现迁移警告，需后续跟踪官方 action 版本。
4. README 仍写“Mock AI only”，与已具备受控真实 AI 的现状不一致；本交接文档为当前事实，但 README 应在另一次文档维护中更新。
5. 本地未跟踪目录 `media/`、`asset_expansion/`、`__pycache__/`、`cockpit-regression.log`、`rules/rules/` 是缓存、样本或重复输出，不是唯一业务数据；不要提交，清理前仍需核对是否被正在运行的本地进程占用。
6. 当前没有真实发布后的 Analytics/Memory 样本，Learning UI 必须保持空状态。

## 12. 关键入口

后端核心：`content_os.py`、`pipeline.py`、`runner.py`、`operations.py`。AI：`model_adapter.py`、`responses_decoder.py`、`ai_guardrails.py`、`ai_decision.py`。采集：`public_assets.py`、`architecture_source_registry.py`、`cloud_url_import.py`。持久化：`persistence.py`、`durable_assets.py`、`cloud_v1.py`。前端源在 `control-center-pages:control-center/`，Functions 在 `control-center-pages:functions/api/`。云端工作流在 `.github/workflows/`。

## 13. 生产验收后状态更新（2026-09-17，优先于上文过期运行快照）

### Weekly Automation 与 No-Codex 运行模型

`weekly-content-cycle.yml` 是当前长期周循环入口，每天 `01:00 UTC`（上海 09:00）由 GitHub Actions 唤醒。`weekly_automation.py` 按上海时区执行：周四建立/恢复补库 checkpoint；周五、周六、周日从 checkpoint 继续 AI 生产；周一只交付既有结果，不生产。计划固定为下一周 7 天，每天一篇 `primary` 和一篇 `backup`，共 14 个独立 slot；数据库表为 `weekly_plans` 与 `weekly_slots`。生产顺序先 7 篇主稿，再 7 篇备选；网页可以交换同一天主备角色，不重新调用 AI。

`control-center-pages:control-plane.json` 的 `autonomous_operation` 是长期云端总授权，当前为 `true`。工作流启动时读取该字段；OFF 同时设置 `paused=true`、`ai_enabled=false` 并移除运行所有权，阻止新周任务。运行中的 `weekly_automation.run()` 会在每个项目之间重新读取控制平面，OFF 后在安全点返回并保留 checkpoint。ON 恢复长期授权，下一计划窗口从未完成 slot 继续。该状态在私有分支持久化，不依赖浏览器、本机或 Codex。

AI Gate 由 `cloud_weekly_gate.py` 按 GitHub run ID 获取所有权：只有 Autonomous ON、未暂停、真实发布关闭时可打开；工作流 `always()` 路径关闭本 run 拥有的 Gate。Provider timeout、429/503、预算或窗口阻断均保留 admission/cache key 和业务 checkpoint；有限重试后保持 recoverable，未来窗口继续缺失阶段，成功调用不得重做。

### 当前真实生产与数据

`content-os-data` 当前提交 `c3527bb`。`live_ai` 的持久状态为：7 projects、69 assets、14 facts、7 contents、18 revisions、6 reviews、30 AI calls、30 admissions、3 decisions、0 queue、0 publish jobs、0 content/strategy memory、0 experiments。30 次调用中 11 completed、19 failed；已记录 Token 为 144,056 input、18,520 output，reasoning usage 未返回；失败包括 11 TimeoutError、3 invalid_model_json、2 HTTP 400、2 HTTP 429、1 AIUnavailable。Actual Cost 未由供应商可靠返回，不能用 Reserved Budget 冒充实际费用。

首次六项目生产已运行至 Run #11 后停止，AI Gate 已关闭，常规限制已恢复。六个目标仍未完成 Review Gate，`ready_to_publish=0`：Villa HA 对同一输入达到有限恢复上限；另外五项在后续轮次获得部分视觉成功结果，但最终仍因 Provider Timeout 暂停。最新整批记录的保守周预算占用为 `$40.00`、估算 Token 预算占用 907,454；这是 admission 的保守预留口径，不是实际账单。不得再沿用上文 Run #8 的 `StopIteration` 作为当前最终状态，也不得盲目重跑。

公开素材严格库存仍为 7 个九图合格项目，库存等级 Critical。`public_mock` 持久状态另有 17 projects / 138 assets，用于采集与规则验证，不得当成 17 个生产合格项目或真实发布数据。

### Control Center 最终状态

生产站为 `https://meihua-control-center.pages.dev/`，Cloudflare Toronto 边缘验证为 `YYZ`。前端功能基线提交 `9d72221`；后端功能基线提交 `6583db9`；交接文档提交以 `main` 的当前 HEAD 为准。System 页新增 `Autonomous Operation — ON/OFF`、AI Gate、下一运行窗口和最近周任务；受保护的 `/api/live` 提供实时投影，`/api/control` 使用 Access 身份、同源检查、二次确认、request ID 与 optimistic version，`/api/asset` 从私有 durable Release 代理图片并校验签名、类型和大小。未认证 `/api/*` 由 Cloudflare Access 重定向；静态 HTML/状态 no-cache，JS/CSS 一小时 revalidate，静态图片一年 immutable，受保护图片一天 private cache。

图片故障的已修复根因是实时项目覆盖静态库存时丢失 `durable_asset_id`；`cloud_cockpit_snapshot.merge_inventory()` 现在把长期资产 ID 合入实时项目，Function 再转换为同源 `/api/asset` 路由。最终 UI 已清除原始 JSON/hash/debug 字段，并完成桌面、iPad 横竖屏和手机收尾。

### 最新验证与剩余限制

- 后端完整回归：225/225 passed。
- Cloudflare/API 安全断言：26/26 passed。
- Mock No-Codex Survival：跨周创建、14 slot、Provider 一次超时后恢复、OFF 安全暂停、ON 后续跑均通过；没有真实 AI 调用。
- 公网 HTTPS、Toronto `YYZ`、静态资源、Access 保护均已验证。
- 真实 Provider 的高 Timeout 比例仍是首要外部瓶颈；代码链路通过不等于真实 14 篇已生产完成。
- 自动发布能力仍不可用，Publishing OFF；Human Last Mile 不变。
- 周任务依赖 GitHub Actions、AI Secret/额度、Repository Variables、私有数据分支和 Cloudflare/GitHub 集成持续有效；任何一项失效都会进入暂停或降级状态。
