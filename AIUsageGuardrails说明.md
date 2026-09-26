# AI Usage Guardrails｜真实AI接入阶段

本阶段不修改发布许可。真实模型仅由独立 manual workflow 调用，常规每日工作流不提供真实AI Secret。

## 调用闸门

- AI_RUN_WINDOWS JSON：timezone必须为Asia/Shanghai；daily/weekly/monthly分别配置weekdays（1=周一，7=周日）、start和end（HH:MM，起点包含、终点不包含）。跨午夜需拆为两个明确窗口；未知/损坏配置默认关闭。
- 当前默认三个窗口均为空。本次manual_override=true且trigger_source=manual，只跳过时间窗；其他检查仍执行。
- task_type采用允许名单。现有screen映射topic_ranking、editor映射platform_copy_generation、review映射ai_review、weekly/monthly映射独立复盘任务。普通后台任务拒绝调用。
- Token上限：FAST 30000/2000，MAIN 80000/6000，REASONING 120000/12000。文本用UTF-8字节加协议余量做保守上界；图像按配置的每图token预留量。属于保守计数策略，不冒充供应商原生tokenizer。另按历史最大reservation与真实usage加25%余量推导视觉分析86,000、编辑66,402、审核78,025的per-call cap，并受模型档位上限约束。
- Weekly采用Token-first硬闸门：14-slot结构每slot最多15 calls / 1,183,356 tokens，每run最多30 calls / 2,580,000 tokens，每上海周最多210 calls / 16,566,984 tokens；每日上限为2,580,000 tokens。周周期从周一上海时间00:00重置，run预算随GitHub run结束。以上阈值由历史最大reservation、usage记录、MAIN档位上限、每slot两次视觉分析/一次编辑/两次审核及每阶段最多三次尝试推导，不把历史Token作为lifetime累计阻塞。
- 正式默认频率：每小时最多10次、每个上海自然日最多30次；这是硬上限，不是调用目标。Token与call-count guard在调用前的数据库事务内检查并预留。调用类型、provider、model、run、slot和时间均保留，可分组查询。
- 相同环境、provider/model、content_id、task_type、input_version和实际输入内容命中成功记录则复用；改变输入或显式force_regenerate才重新调用。失败/未知不自动复用为成功。
- REASONING仅允许周/月复盘、策略复核或具有复杂度证据和升级原因的复杂审核。普通任务不能自动升级。

## 费用观测与紧急熔断

美元不再作为Weekly正常admission预算，也不按预计调用数乘以单次美元预留来决定是否启动。保留每次真实或估算成本供观测，并设置独立的$100 per-run emergency USD hard cap；旧lifetime累计USD reservation（包括历史约$40）不进入新run的admission判断。未知真实费用仍为cost=null，估算与reservation单独标记，不伪装成账单。已结算和可能已发送的历史reservation继续保留；确认请求未发送时释放reservation。

若供应商返回明确cost_usd，则记录为provider_reported_usd；没有返回则cost=null，不能写为0。单次费用若无供应商请求级封顶，只能事后核对；Token、频率、call-count和紧急美元熔断仍分别执行。

## 调用审计与安全

记录reasoning effort、reasoning tokens（仅供应商返回时）、input/output/total/cached tokens（仅返回时）、耗时、attempt、fallback、task_type、content_id、input_version、run/slot、触发来源、manual override、预留Token/USD与真实usage。调用ID与ai_decisions.call_ids关联。显示上海时间；数据库兼容保留UTC时间字段以便迁移。

本次maximum_attempts=1、primary_only=true；认证失败或供应商失败立即结束，不能用Mock替代。Secret仅由GitHub secrets注入一个步骤，没有写入代码、配置、结果文件；不记录Authorization或原始错误响应。

真实决策保存runtime/live_ai独立生产环境数据库，并以live_ai命名空间进入长期data分支；不复制Mock决策、指标、策略或回执。公开素材是已下载的真实第三方图片，并非Mock示意图。真实发布任务数必须为0。

准备环节的needs_approval只表示待人工审批；原始publication_hard_blocks仍完整保留。该入口拒绝enqueue/publish_due，不允许借准备状态获得真实发布资格。
