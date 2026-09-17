# Gemini Spark 只读审计任务书

## 任务性质

第一阶段仅做独立只读审计。不得修改代码、分支、Actions Variables/Secrets、Cloudflare 配置、Control Plane、业务状态、资产、预算或生产任务；不得触发工作流、AI 调用、Discovery、URL Import 或发布。

## 审计输入

1. 私有仓库 `wangyinzu/meihua-content-os` 的 `main`、`content-os-data`、`control-center-pages`、`control-center-live`。
2. `PROJECT_HANDOFF.md`、`AGENT_ONBOARDING.md`、`OPERATIONS_RUNBOOK.md`、`ACCESS_AND_SECRETS_MAP.md`、`MIGRATION_CHECKLIST.md`。
3. GitHub Actions 历史、artifact 的非敏感报告、Cloudflare Pages 线上站点和受保护实时 API。

把交接文档视为待验证陈述，而非权威结论。以代码、分支、部署配置和持久化状态交叉验证。

## 必须验证的问题

- 产品边界是否真实落在 95% 自动化 + Human Last Mile。
- main、数据分支、前端分支、Release 资产和短期 checkpoint 是否职责分离。
- 九图、事实、来源、去重、审核、批准、幂等和发布关闭是否由代码强制。
- AI 时间窗、白名单、预算、频率、Token、重试、去重、Reasoning 升级和 fail-closed 是否可绕过。
- SSE/JSON 兼容、供应商异常分类、恢复点是否可靠。
- Control Center 是否只显示人类可读信息，写操作是否有认证、确认、版本锁、审计与恢复。
- `/api/*` 是否验证 Cloudflare Access JWT，Secret 是否可能进入 bundle、响应或日志。
- `content-os-data` 与 durable assets 能否在全新电脑恢复。
- Analytics/Memory/Learning 是否只消费真实发布数据，空状态是否诚实。
- 六项目任务能否从已有 cache/checkpoint 继续而不重复成功 AI 调用。
- 测试是否覆盖关键风险，哪些测试只是结构断言或 Mock。
- 长期演进为 Architecture Intelligence 时，当前数据模型和证据链的可扩展性与债务。

## 输出要求

分别从产品、架构、可靠性、安全、AI 工作流、数据与记忆、Control Center UX、可维护性、部署运维、长期演进十个维度报告：已验证事实、证据位置、风险级别、复现方法和建议。不要预设评分，不要根据本文替项目下结论。明确区分事实、推断和无法验证项。

发现 Secret 时停止读取和复制，只报告暴露位置与处置建议，不展示值。完成只读报告后等待所有者明确授权再进入任何修改阶段。

