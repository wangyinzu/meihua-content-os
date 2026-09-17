# 新 Agent 接管指南

## 1. 全新电脑初始化

1. 安装 Git、Python 3.12、GitHub CLI；Node 仅在前端测试需要时安装。
2. 由所有者完成 GitHub 身份授权后，clone 私有仓库：`git clone https://github.com/wangyinzu/meihua-content-os.git`。
3. `git remote -v`、`git branch -a`、`git status --short`、`git log -10 --oneline` 验证仓库。
4. 为避免跨分支污染，使用 worktree：main 用于后端；独立 worktree checkout `control-center-pages`；只读检查 `content-os-data`。
5. 创建 Python venv，执行 `python -m pip install -r requirements.txt`。禁止把凭据写入 `.env` 后提交。

## 2. 分支职责

| 分支 | 用途 | 写入规则 |
|---|---|---|
| main | 后端、规则、测试、Actions | 正常代码审查后提交 |
| content-os-data | portable 业务状态 | 仅由 `persistence.py` / 工作流写入，禁止手改 JSON |
| control-center-pages | Web App、Functions、派生视图、控制平面 | 前端/Function 修改与经过认证的控制写入 |
| control-center-live | 历史实时集成分支 | 默认只读；先确认差异再决定是否需要 |

## 3. 首次状态核验

先阅读五份交接文档。随后检查 GitHub Actions 是否有 `in_progress` run，读取最新非敏感 artifact；比较 `content-os-data:business-state.json` 的最新提交、`control-center-pages:cockpit-view.json` 和线上 `/api/live`。任何一处不一致时，以持久化业务状态和正在运行的工作流为优先，禁止重跑。

## 4. 测试

后端完整回归：`python -m unittest discover -p "test_*.py"`。Control Center 分支还需运行 `node --test test_cloud_api.mjs`，并以本地静态服务检查 Today/Research/Content/Intelligence/Usage/System 的桌面、iPad 横竖屏和手机布局。测试不应包含真实 AI 凭据，不应发布。

## 5. 安全继续中断任务

1. 查看最新 run/artifact，确认失败阶段、error code、call ID 和 cache key。
2. 恢复 `content-os-data`，不要从空数据库开始。
3. 检查 `ai_calls`、`ai_call_admission`、`ai_runs`、`ai_decisions`；已成功输入版本必须复用。
4. 检查控制平面 `paused`、`ai_enabled`、`publishing_disabled`，以及预算/频率/时间窗。
5. 只有所有者授权且 Guardrails 通过时触发对应 workflow。不得用 Re-run all jobs 盲目重跑。

## 6. 修改路径

- 后端：在 main 修改对应模块，补最小测试，完整回归，提交并 push；Actions 从 main 运行。
- Control Center：在 `control-center-pages` worktree 修改 `control-center/` 或 `functions/api/`，运行前端/API 测试，push 后由 Cloudflare Pages Git 集成部署。
- Discovery：`architecture_source_registry.py`、`public_assets.py`、`cloud_url_import.py`。
- AI Layer：`model_adapter.py`、`responses_decoder.py`、`ai_guardrails.py`、`ai_decision.py`。
- Memory/Analytics：`learning.py`、`analytics.py`；不得用模拟指标写真实环境。
- Publishing：`adapters.py`、`provider_contract.py`、`pipeline.py`；真实发布权限未取得，保持 Human Last Mile。

## 7. Agent 权限边界

可自主：只读审计、修复可复现工程 Bug、补测试、非秘密文档、在既有预算和安全边界内恢复已授权任务。

必须先获所有者批准：Secret/登录/OAuth、付费、预算硬上限提高、真实平台发布、账号权限、删除/覆盖长期数据、Provider/Base URL/API Key/模型变更、核心架构/业务目标改变、安全事件和不可逆操作。

## 8. 当前生产基线与日常运营

全新 Agent clone 后必须记录并比较以下基线，不应假设它们永远不变：

- `main`：功能基线 `6583db9` 或更新；后端、Weekly Automation 与交接文档以当前 HEAD 为准。
- `control-center-pages`：`9d72221` 或更新；Cloudflare Pages/Functions、Control Plane。
- `content-os-data`：`c3527bb` 或更新；唯一长期业务状态。
- Control Plane：`autonomous_operation=true`、`paused=false`、`ai_enabled=false`、`publishing_disabled=true`（截至本基线）。
- 测试：Python 225；Node 安全断言 26。

日常周循环不需要 Agent：只要 Autonomous Operation 保持 ON，GitHub Actions 每天 01:00 UTC 唤醒，周四补库、周五至周日生产并跨窗口恢复。Agent 不应手工打开 AI Gate；`weekly-content-cycle.yml` 为活动 plan 自动取得 Gate，结束路径自动释放。System 页的总开关与手动 AI 开关语义不同，后者不创建周任务。

首次真实生产并未产出 ready-to-publish：长期状态有 30 AI calls（11 completed / 19 failed），主要错误为 TimeoutError。接管时先读 `content-os-data` 最新提交和当前 Actions；不要依据旧 artifact 或上文 Run #8 状态重跑。六项目一次性 workflow 已恢复常规 `$25` 限制，不是日常入口。

## 9. Fresh Agent 首次接管验收

1. clone 后确认六份交接文件可从 `main` 读取，并 fetch 三个生产分支。
2. 在无 Secret 环境运行完整 Python 与 Node 测试；测试必须不发真实 AI 请求。
3. 只读解析 `business-state.json`，核对 portable format/hash、live/mock 隔离、表计数和 Publishing OFF。
4. 检查 Weekly workflow、Control Plane schema、Functions 的 Access 鉴权与 Pages 构建目录。
5. 请求所有者在 GitHub、Cloudflare 原生界面授予最小权限；不得要求其在聊天中发送 Secret。
6. 授权后先做 fetch、`/api/live`、Pages deployment 和无 AI projection 验证，再承担修改或恢复任务。
7. 只有在所有者单独批准真实 AI/预算后才运行生产；真实平台发布仍不得执行。
