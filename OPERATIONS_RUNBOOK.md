# MEIHUA Content OS 运维手册

## 1. 每次操作前

1. 查看 `git status`、最新提交和所有分支差异。
2. 查看 Actions 当前运行，避免与 `meihua-content-os-state` 并发组冲突。
3. 查看 Control Center System 和 `/api/live`：控制平面、Runner、Provider、错误、预算、恢复点。
4. 验证 `publishing_disabled=true`；除非所有者明确授权，不得改变。

## 2. 状态判定

| 状态 | 判据 | 处理 |
|---|---|---|
| Healthy/Online | 无活动错误，投影新鲜，Runner 最近成功 | 正常观察 |
| Working | Action in progress，可见当前 steps | 等待完成，不重复触发 |
| Degraded | 供应商/投影/来源暂时失败，已有 checkpoint | 按错误分类有限恢复 |
| Paused | 控制平面暂停 | 保持已完成结果，等待所有者恢复 |
| Recoverable | 失败但有业务状态、cache key、checkpoint | 从缺失阶段继续 |

## 3. 持久化与恢复

`python cloud_v1.py restore --root runtime` 从长期状态恢复。业务状态来自 `content-os-data`；原图来自私有 Release durable assets；短期 Actions artifact 只有 3–7 天保留期，不能作为长期真相源。恢复后校验 portable state hash、表数量、资产文件和九图门槛。

不要手改 `business-state.json`。写入必须走 `GitHubBranchStore().save(export_state(root))` 或既有工作流。单批采集仍为 60 MB；`CLOUD_CHECKPOINT_MAX_MB=128` 只控制临时恢复包。

## 4. 工作流操作

- `content-os-cloud.yml`：零 AI Discovery/Mock 周期；受 Variables 和 pause gate 控制。
- `url-import.yml`：人工公开 URL 或 authenticated repository dispatch。
- `six-project-production.yml`：当前六项目真实 AI 可恢复生产；先审计最新 run，禁止机械重复。
- `control-center-projection.yml`：刷新派生只读视图。
- diagnostics / SSE / regression workflows：仅在对应诊断需要时运行，不能当日常生产入口。

触发前确认 workflow 所需 Variable/Secret 已存在，但不得读取其值。触发后记录 run ID；完成后检查 conclusion、artifact、`content-os-data` 提交和投影四者。

## 5. 六项目恢复历史（Run #8）

> 以下保留当时的恢复判断；当前状态与操作依据见第 12 节。

Run #8（`35196561220`）已结束但业务未完成：Villa HA 为 `transient_resume_attempts_exhausted`，其余五项为 `StopIteration`。先离线复现并定位 StopIteration，补测试后做最小修复；在根因确定前不得再次触发生产。Timeout/upstream 同一输入最多两次退避；不得重算 Villa HA 已成功视觉结果或再次尝试已耗尽的同一文案输入；Villa DR 继续九图阻断。整批完成后关闭临时 AI 开关并保留发布关闭。

## 6. Control Center 部署

Cloudflare Pages 生产项目 `meihua-control-center` 从私有 GitHub 仓库的 `control-center-pages` 分支部署，静态目录为 `control-center/`，Functions 位于 `functions/`。push 后在 Cloudflare Deployments 确认生产 deployment、HTTPS 和 Functions；验证 Toronto/北美路径、桌面、iPad、手机。不得把 Secret 写进静态目录、构建日志或浏览器响应。

## 7. 实时控制与 Access

`/api/live` 只读拼接 cockpit view、control plane 与 Actions；`/api/control` 只接受同源 JSON、Cloudflare Access JWT、允许邮箱、确认标志、request ID 和 optimistic version；`/api/asset` 代理私有 durable image 并做类型/大小检查。Pause/Resume/AI on/off/import URL 都写审计 receipt。危险控制不应通过静态前端直接访问 GitHub。

## 8. 回滚

- 代码：以新 revert commit 回滚 main，保留历史；先跑测试。
- 前端：revert `control-center-pages` 的问题提交，等待 Pages 部署；不要删除 deployment 历史。
- 状态：先暂停，保存当前状态和失败证据；从最后一个已校验 portable state 恢复。不得用旧 checkpoint 覆盖更新的业务状态。
- 控制：通过受保护 Control Center 写入，不直接编辑控制 JSON。

## 9. 故障分类

- 401/403：停止，检查授权；不得重试或更换 Provider。
- 400/422：保存非敏感 body，确定字段根因，补测试后最小修复。
- SSE/JSON：按 Content-Type 解析，保存非敏感原始响应；不得正则硬编码正文。
- upstream/timeout/rate limit：Guardrails 内最多两次指数退避。
- budget/time/token unknown：fail closed。
- 投影滞后：先检查长期状态，必要时只刷新 projection，不重跑 AI。

## 10. 发布与学习

当前只允许生成 Publish Package。所有者批准后进入 `ready_to_publish`，人工在官方平台发布并回填 ID/URL；系统才安排 24h/72h/7d 指标。没有真实指标时 Content/Strategy Memory 不得形成“已验证策略”。

## 11. Weekly Automation 与 Autonomous Operation

日常入口是 `weekly-content-cycle.yml`，不是 `six-project-production.yml`。GitHub cron 每天 01:00 UTC 唤醒；业务代码用 `Asia/Shanghai` 判定周四供给、周五至周日生产，周一不生产。14 个 slot 固定为 7 天 × primary/backup，ordinal 先排全部 primary，再排 backup。

System → Autonomous Operation 是长期总授权：

- ON：`autonomous_operation=true`、`paused=false`，但 `ai_enabled` 保持 false，直到活动周任务由 run-owned Gate 打开。
- OFF：写入 `autonomous_operation=false`、`paused=true`、`ai_enabled=false`，移除 `weekly_gate`；不删除 plan、slot 或成功结果。
- 运行中 OFF：当前已发送请求可能完成；runner 在下一个 slot 前检查并保存 checkpoint 后返回。
- 再次 ON：不会即时强制运行；下一既定 Actions 窗口恢复活动 plan 的缺失 slot。

控制状态保存在私有 `control-center-pages:control-plane.json`，浏览器仅通过受 Access 保护的 `/api/control` 修改。不得绕过 Function 直接编辑 JSON。若 UI 与工作流状态不一致，依次核对 control commit、Actions run、`content-os-data` commit、`cockpit-view.json`；不要通过重跑 AI 刷新页面。

## 12. Provider 可恢复故障

timeout、429、503/upstream 属于可恢复候选，但仍受有限重试、预算、频率、时间窗和同一 input/cache key 约束。达到尝试上限后保持 recoverable，等待未来生产窗口；401/403、无效请求、结构解析失败必须先修根因。每个 slot 完成后立即持久化业务状态并请求刷新投影；成功 slot 在后续 run 被跳过。

当前生产基线（`content-os-data:c3527bb`）：30 调用，11 成功、19 失败；11 次 TimeoutError 是主要瓶颈；六项目 `ready_to_publish=0`。AI Gate 当前关闭，Autonomous ON，Publishing OFF。常规六项目 caps 已恢复 `$25 daily / $25 weekly / $25 cumulative`，10 calls/hour、30/day。任何临时放宽都已结束，不得从历史 commit 恢复。

## 13. Web App 与图片故障核验

Pages 生产源为 `control-center/`，Functions 为 `functions/`。若图片空白，先检查 `cockpit-view.json` 是否有 durable asset ID，再检查 `/api/live` 是否转换为 `/api/asset?id=...`，最后检查 Access、Release asset 与响应类型；不得用占位图掩盖。`cloud_cockpit_snapshot.merge_inventory()` 负责把长期资产 ID 合入实时项目。

部署后核验：HTML 200、静态版本号更新、Toronto/北美 CF edge、未认证 `/api/live` 被 Access 拦截、认证后 System 显示 Autonomous/AI Gate/next schedule、四类 viewport 无横向溢出。前端 commit 基线为 `9d72221`。
