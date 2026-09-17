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

模型职责：FAST/MAIN 使用 `gpt-5.6-sol`；REASONING 使用 `gpt-6-astra`，只允许复杂审核、周/月复盘、高风险决策，升级理由写入决策记录。Provider、Base URL、模型不可由接管 Agent自行更改。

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

Publish Package 包含最终图片、顺序、封面、标题、正文、hashtags、建议时间、content_id 和平台版本。`OfficialAdapter` 保留未来官方 API 能力；当前抖音/小红书没有适用权限，因此最后提交必须人工完成。发布状态链已经建模，但真实 API 提交关闭。

## 9. 云端与分支

- GitHub 私有仓库：`wangyinzu/meihua-content-os`
- `main`：后端、测试、工作流。
- `content-os-data`：长期可移植业务状态 `business-state.json`；不得手工改写。
- `control-center-pages`：Cloudflare Pages 源、Functions、控制平面和派生视图。
- `control-center-live`：历史/集成分支；修改前先比较用途，不把它当当前生产站源。
- Cloudflare Pages 项目：`meihua-control-center`，生产域名见上；GitHub Private 保持私有。

Pages Functions `/api/live`、`/api/control`、`/api/asset`、`/api/login` 通过 Cloudflare Access JWT 验证身份，再以最小权限 GitHub token 读取/写入私有仓库。静态前端不可获得该 token。

## 10. 当前六项目生产任务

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
