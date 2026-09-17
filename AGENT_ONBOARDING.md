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

