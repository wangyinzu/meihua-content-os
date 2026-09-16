# 美华建设 Content OS V1 最终架构验收报告

日期：2026-09-16

**Content OS V1 Architecture Complete**

【事实】本轮架构验收完成，停止增加V1功能。此标记表示Mock架构及云端链路验收完成，不表示真实AI、真实平台或无人值守运营已经验收。

## 1. 云端自动素材采集是否真正跑通

已跑通。GitHub托管Linux实际访问JUMA项目列表，发现Villa DR，下载3张3440×2293图片，网络获取约33.2MB；保存原始下载字节，不重新压缩。来源网页提供的版本不等于事务所未公开的源文件。

源码提交：6cf55e6a1eec15b4c98ab8d2a31e2a209b9ba3c8。
工作流提交：525502b3a2a516d543ed4338903806648f0f15f3。

首次云端完整执行：https://github.com/wangyinzu/meihua-content-os/actions/runs/35070375723 ，Success，总耗时1分15秒。
再次恢复执行：https://github.com/wangyinzu/meihua-content-os/actions/runs/35070707787 ，Success，Worker耗时44秒，恢复日志明确显示durable_branch。

JUMA / ArchDaily / Dezeen均采用可插拔Source Adapter注册接口；本轮云端确认成功的来源只有JUMA，不宣称其他来源已跑通。

## 2. 采集到队列是否完整跑通

已跑通：自动发现 → 高清下载 → 哈希及项目内感知去重 → Asset Library → Mock候选筛选 → Mock选图/封面/排序 → 抖音和小红书不同正文 → 独立Mock审核 → Review Gate → 14天Content Queue。

Villa DR两平台均为needs_approval，没有仅因缺少单独许可而blocked_rights；没有真实发布。14天队列包含需要素材的占位选题，不代表已经准备14篇不同的公开项目成稿。Mock选图基于元数据和规则，不是真实视觉审美模型。

页面明确禁止转载/商业使用、付费授权或已登记删除要求触发source_restriction，不能被Mock公开素材开关绕过；来源URL内部自动保存，无需用户手动维护来源台账。当前限制识别是中英文明确文字匹配，不保证理解所有语言、图片文字和独立条款页面。生产真实发布权限没有在本轮开放。

## 3. Long-term Content Memory

已具备。基于确认发布回执写入；保存内容ID、主题、平台、发布时间、图片顺序/数量、封面、规则版本和24h/72h/7d快照，预留建筑类型、风格、材料、空间、视觉特征、标题结构、文案策略及扩展指标。无证据字段保持null。正式库没有真实发布样本，因此正式学习状态为insufficient_data。

## 4. Strategy Memory

已具备。每版保留observation、hypothesis、支持证据、反例、样本量、confidence、创建/验证时间、status和version。testing / active / rejected / retired状态变更保留操作者及原因。重复分析同样证据不会不断叠加策略。单篇爆款不能自动成为永久策略。

## 5. Experiment / Learning Loop

已具备轻量工程链路。合格分析可形成待验证假设；实验在发布前绑定任务和分组，按同平台、同口径、同窗口比较，至少每组4篇、合计8篇才可进入策略复核。支持反向证据和版本状态恢复。AI读取实验与策略记录，仍受硬规则约束。

已用独立Mock夹具跑通8篇前瞻分组 → Mock回执 → 7d快照 → 策略记录 → 检索链路。没有真实实验结论，不声称已学到美华运营规律；当前不自动决定正式实验分组或激活正式策略。

## 6. Semantic Index

已具备结构化维度检索及替换接口：SQLite字段筛选、文本匹配，支持素材/内容分开索引。embedding及embedding_model字段已预留。没有调用向量模型或付费向量数据库，不能把当前文本匹配称作已实现的向量语义理解。

## 7. 数据保存期限

|数据|当前位置及保留边界|
|---|---|
|内容历史、素材元数据、发布状态、Analytics、Strategy、Experiment、重要AI决策、规则和配置版本|私有content-os-data分支，Git版本保留，无7天artifact TTL|
|本地业务数据库|SQLite，保留至主动删除或设备失效；可通过FilesystemStore持久存储及校验恢复|
|新下载图片缓存与云端恢复制品|新工作流3天；旧制品按原7天策略到期|
|初始种子素材|现有私有源码仓库cloud-seed.zip，不随artifact过期|
|控制台日志|GitHub日志策略；关键业务事件及错误摘要同时保存在业务库|

已验证业务快照独立于artifact恢复且校验一致，第二次云端启动实际从数据分支恢复。图片缓存丢失时只重新获取哈希一致的公开图片；获取失败会停止使用素材，但不会丢失业务历史。

“长期保存”指无自动过期策略，不是对供应商永久存续作保证。数据分支是零成本过渡方案；快照12MiB上限，达到上限提示迁移，不静默删数据。长期推荐：单Worker用SQLite持久卷+对象存储备份，多Worker用Postgres+Object Storage。Postgres适配尚需实现和测试，不能仅改连接字符串；供应商中立导出结构已经具备。

## 8. Mock与真实数据隔离

已验证。production、ai_test、public_test分别独立SQLite数据库，导出也使用独立命名空间。生产Content Memory拒绝Mock回执和测试素材；指标写入、检索、策略分析与实验均按环境检查。云端生产真实发布记录、Content Memory、Strategy Memory均为0。Mock实验只在测试库中成立。

## 9. 完整测试数量和结果

- 本地完整回归：129项全部通过，65.248秒。
- 云端完整回归：129项全部通过，首次19.167秒；第二次完整workflow也成功。
- 云端JUMA真实下载、双平台Mock组稿、Review Gate、队列、长期分支写入/读回、无artifact业务恢复、跨运行恢复及重复运行保护均通过。
- 本轮0次真实AI调用、0次真实社媒发布、0项付费服务。
- 运行在GitHub托管机器，不依赖用户电脑或Codex常开；没有实施物理关机测试。
- 每日06:47 UTC定时配置保留；此前同工作流已观察到真实定时触发。本轮新版本为两次手动云端验收，没有等待下一次定时，也没有30天稳定性证明。
- GitHub仍显示Node20声明被强制用Node24的兼容警告，本次执行成功。异常通知送达仍未完成实测。

## 10. 距离真实运营还剩什么

1. 安全配置AI_PROVIDER、AI_BASE_URL、AI_API_KEY、MODEL_FAST、MODEL_MAIN、MODEL_REASONING及预算；Secret只进入云端Secret管理。当前验收工作流刻意不注入AI凭据，下一阶段需受控切换入口并验证真实Responses/视觉/独立审核。
2. 正式接入抖音、小红书官方账号权限、scope和平台Adapter，完成回执、查询、数据采集与unknown对账合同测试；不假设只填Token就拥有平台API能力。
3. 首次真实内容由用户确认；核验图片使用限制与事实，确认平台允许的发布流程。没有官方无人值守能力的平台保留最后人工动作。
4. 配置并实测异常通知；根据正式运营容量迁移持久存储；再开始真实数据积累及持续稳定性观察。

## 成本与运行限制

当前使用GitHub免费方案，未购买服务；现有账户为每月2000 Actions分钟、0.5GB存储，与其他仓库共享，$0预算阻断保留。新制品约52MB，按每天一次保留3天约156MB，另有旧制品和验收运行临时占用。10分钟任务上限意味着31天每天一次最多310分钟，不含重跑。Git数据分支另占仓库存储，不能无限增长。

GitHub Actions是每日批处理，不是全天常驻Worker，不保证准点或精确24h数据采集。V1完成不等于Stage3；后续仅进行真实接入和运营验收，不再扩展V1功能。
