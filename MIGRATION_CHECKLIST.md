# MEIHUA Content OS 迁移完整性清单

## Spark 现在即可只读获得

- [x] 产品目标、V1边界、系统架构、数据流和关键模块。
- [x] main 的后端、测试、Actions 与历史提交。
- [x] `content-os-data` 的 portable 业务状态结构和版本历史。
- [x] `control-center-pages` 的 Web App、Functions、控制协议和派生视图。
- [x] Discovery、URL Import、九图、AI、Review、Human Last Mile、Memory 的实现证据。
- [x] 六项目 Run #8 历史、Villa DR 阻断、Run #7 问题与 `614f30f` 修复；当前状态见“最终接管增量”。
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
- [ ] 六项目生产尚未完成；Run #8 的 `StopIteration` 是历史状态，当前 Run #11 后状态见“最终接管增量”，仍不得直接重跑。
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

## 最终接管增量（2026-09-17）

- [x] Weekly Automation 最终时间表、14 篇主备结构和数据库表已记录。
- [x] run-owned AI Gate、Autonomous ON/OFF、项目间安全暂停与未来窗口恢复已记录。
- [x] No-Codex Survival 的代码链路和 Mock 边界已记录；未把 Mock 当真实生产。
- [x] 首次生产已更新到 Run #11 后状态：30 calls、11 completed、19 failed、0 ready-to-publish，Provider Timeout 为主要瓶颈。
- [x] 素材严格库存 7、生产/Mock 数据隔离、durable asset 与 checkpoint 分工已记录。
- [x] Control Center 实时 API、图片修复、缓存、Access、Toronto edge 与响应式收尾已记录。
- [x] 功能基线 commit：`main:6583db9`、`control-center-pages:9d72221`、`content-os-data:c3527bb`；交接与可移植测试基线为 `main:63bcddb`。
- [x] Fresh clone 曾因 `.gitignore` 排除本机 `media/` 测试样本而失败；`63bcddb` 已提交 10 张明确标记为 Mock 的轻量夹具，并为缺失样本提供确定性生成逻辑，不影响生产资产与 Discovery。
- [x] 从远端全新 clone 实测：Python 225/225；Cloudflare/API 26/26；三个分支均可独立恢复。
- [x] Autonomous 当前 ON、AI Gate OFF、Publishing OFF；状态均在云端持久化。

### Fresh Agent Takeover Simulation 判据

全新电脑只需 GitHub 仓库和本交接包即可完成只读理解、三分支恢复、无 Secret 全量测试、状态解析和修改方案；该路径已在独立 fresh clone 中实测通过。获得 GitHub push/Actions 与 Cloudflare Pages/Access 授权后，可以修改、测试、部署和回滚 backend、Web App、Functions、workflows 与控制配置。AI Secret 由所有者留在 GitHub Actions，Agent无需获得其值；真实 AI、预算提高和发布仍需任务级批准。

接管仍有两个外部边界：真实 Provider 稳定性未通过首次六项目验收；抖音/小红书没有官方自动发布权限。两者不阻断代码、部署和日常 Weekly scheduler 的接管，但会分别限制真实内容完成率和最后自动提交。

最终判断：迁移材料已经覆盖产品目标 → 架构 → 数据状态 → Control Center → Weekly/Autonomous → AI/Guardrails → Discovery/Assets → Publishing → Memory/Learning → 部署运维 → 故障恢复 → 修改/测试/部署/回滚。通过全新 clone 与测试后，可标记“新电脑 + 新 Agent + 无聊天历史可接管”。
