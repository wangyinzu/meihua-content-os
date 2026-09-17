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

## 5. 六项目恢复程序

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
