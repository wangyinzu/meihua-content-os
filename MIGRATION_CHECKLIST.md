# MEIHUA Content OS 迁移完整性清单

## Spark 现在即可只读获得

- [x] 产品目标、V1边界、系统架构、数据流和关键模块。
- [x] main 的后端、测试、Actions 与历史提交。
- [x] `content-os-data` 的 portable 业务状态结构和版本历史。
- [x] `control-center-pages` 的 Web App、Functions、控制协议和派生视图。
- [x] Discovery、URL Import、九图、AI、Review、Human Last Mile、Memory 的实现证据。
- [x] 当前六项目目标、Villa DR 阻断、Run #7 问题、`614f30f` 修复和 Run #8 的精确失败状态。
- [x] 权限名称与安全迁移路径；文档不含任何真实 Secret。

## 需要所有者手动授权/连接

- [ ] GitHub 私有仓库访问和必要的 push/Actions 权限。
- [ ] Cloudflare 账号中 `meihua-control-center` Pages 项目访问。
- [ ] Cloudflare Access 操作员身份/允许邮箱。
- [ ] 在 Cloudflare Production Secrets 中维护 `GITHUB_CONTROL_TOKEN`。
- [ ] 在 GitHub Actions Secrets 中维护 `AI_API_KEY`。
- [ ] 任何真实 AI 运行的任务级授权和预算授权。
- [ ] 未来真实平台发布或官方 OAuth 权限（当前不具备且不需要）。

## 授权后 Spark 可以执行

- [x] 修改、测试、提交和部署 Content OS backend。
- [x] 修改、测试、提交并通过 Cloudflare Pages 重部署 Web App/Functions。
- [x] 读取实时状态、暂停/恢复、使用审计化控制入口。
- [x] 从 `content-os-data` 和 durable assets 恢复全新环境。
- [x] 在现有 Guardrails 内继续已授权 checkpoint，复用成功 AI 结果。
- [x] 维护 Discovery、Memory、Publishing Adapter 和 Actions，不创建第二套系统。

## 当前仍需人工处理

- [ ] 首次把新 Agent 加入 GitHub/Cloudflare 必须由所有者在原生界面授权。
- [ ] 六项目生产尚未完成；Run #8 中 Villa HA 已耗尽临时恢复次数，其余五项为 `StopIteration`，必须先离线定位根因，不能直接重跑。
- [ ] 抖音/小红书官方自动发布权限不可用，最后发布继续人工完成。
- [ ] 没有真实发布指标，因此 Memory/Learning 没有可迁移的真实结论样本。
- [ ] 本地未跟踪的缓存/样本约 87 MB 不应提交；长期数据已有云端路径，清理需避开活动进程。

## 全新电脑 / 新账号 / 新 Agent 验证

| 能力 | 仅 GitHub + 文档 | 加所有者授权后 | 结果 |
|---|---:|---:|---|
| 理解与独立审计 | 是 | 是 | 通过 |
| 完整离线测试 | 是（私库只读授权后） | 是 | 通过路径明确 |
| 修改并 push backend | 否 | 是 | 权限路径明确 |
| 修改并重部署 Web App/Functions | 否 | 是 | Git 分支与 Pages 路径明确 |
| 恢复业务状态与长期资产 | 只读可审计 | 是 | 真相源明确 |
| 继续 checkpoint 且避免重复 AI | 可制定计划 | 是，另需任务授权 | 去重与恢复流程明确 |
| 真实平台发布 | 否 | 当前仍否 | 设计为 Human Last Mile |

## 最终判定标准

代码、业务状态、长期资产、前端、Functions、工作流、控制协议、权限名称和恢复程序均已有可移植入口；没有关键 Secret 被导出。新 Agent 获得所有者的 GitHub、Cloudflare 和任务级授权后，可以完整修改、测试、部署、恢复和维护系统。验收时仍必须实测 clone、全量测试、Pages preview/production deployment 和一次无 AI 的状态恢复，不能只凭文档宣布生产可用。
