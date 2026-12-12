# for-ride · 个人自用骑行教练

这是我给自己日常骑行训练写的本地 AI 教练插件。我用它复盘骑行台训练、核对间歇完成情况，再围绕 Intervals.icu 上已有的课程安排接下来一周。按个人需要维护，欢迎参考和改造。

**训练建议按使用者自己的记录生成。** FTP、目标功率、可用时间和训练履历都从本地配置或授权数据中读取。仓库不附带我的训练记录、健康数据或账户配置。

[快速运行](#五分钟运行) · [接入 AI 助手](#agent-接口) · [接入小米运动健康](#mi-fitness-cn-数据接入) · [隐私](#隐私) · [MIT 许可证](LICENSE)

## 平时怎么用

连接支持 MCP 的 AI 助手后，我通常只说一句话。

> 复盘最近的骑行，看看上次间歇卡在哪一组。保留日历里的课，结合最近的恢复情况排好未来七天，告诉我每次怎么补给。

| 想知道什么 | 插件会做什么 |
|---|---|
| 上次间歇做得怎么样 | 按工作段核对功率和心率，查找之前完成过的同类训练，区分掉功率、换课和记录缺失 |
| 今天按原计划练吗 | 结合近期负荷、睡眠节律、HRV、静息心率和主动反馈，单晚睡眠波动不会单独触发整周减量 |
| 本周剩下几天怎么练 | 保留 ICU 已有课程，扣除对应时长和负荷，再给出补排建议和每节课的补给量 |

插件支持 MCP stdio 和 JSONL，数据保存在本地 SQLite。小米运动健康为可选数据源。日常教练只读远端，建议保留在本地。单独的课程写入工具另有确认流程。训练规则是我自用的经验方法，仍在迭代。

## 每日教练

日常教练会读取以下三类辅助信息，无需另外维护饮食日记。

- 睡眠节律按醒来日记录主睡眠，统计同来源、同设备的 28 天时长及相邻夜钟点变化。近 7 天只累计有记录且低于参考值的差额。默认成人筛查参考为 7 小时，可在完整个人偏好中选填 sleep_target_hours（6–12）。作息漂移只提示。最近三天内若含今天有两晚各少至少一小时，或连续三晚都低于参考且合计差两小时，会复核当日状态。持续短睡只算一个恢复维度，多项独立证据相互印证才考虑整周减量。参见[运动员睡眠共识](https://pubmed.ncbi.nlm.nih.gov/33144349/)与[睡眠规律性共识](https://pubmed.ncbi.nlm.nih.gov/37684151/)。具体筛查阈值是插件规则。
- 骑行补给按执行建议的时长和强度计算。45–75 分钟质量课给少量碳水选项，1–2.5 小时耐力骑按每小时 30–60 克标示范围，超长骑先沿用已耐受的起步量。参见[澳大利亚体育学院补给指南](https://www.ausport.gov.au/ais/nutrition/supplements/group_a/sports-foods2/sports-drink)。建议量不会记为实际摄入。同步时只取 ICU 活动中的有效正值 carbs_ingested 和 icu_rpe，本地明确反馈优先。carbs_used 和 session_rpe 不参与推算。
- 训练难点复盘优先采用本人明确反馈，区分改骑、外部中断和实际功率偏离。只有对齐且覆盖充分的同目标、等时长工作段才计算首末组变化。末组下降至少 5% 且低于目标下限才标记明显下降。对照此前同组数和工作时长的已验证课程，并列当日数据相对之前 14 天同来源、设备和测量方法的中位数差值（至少 5 天）。关联信息用于选择下次验证动作，缺测不补零。
- 反馈可以只说“今天没吃晚饭就骑了，第二组开始腿软”或“骑中补了 35 克碳水，喝水 450 毫升”。同日多次骑行时选择对应活动。可选字段包括 pre_ride_meal、during_carbs_g、during_fluids_ml、hunger、thirst、heat、leg_fatigue、gi_discomfort、sports_drink。

向插件说“复盘最近的骑行，告诉我下一节怎么练”。宿主调用 `daily_coach(as_of)`，默认返回中文建议。可用 `detail="summary"` 获取精简 JSON，或用 `detail="full"` 检查功率样本、训练履历和各数据源的读取状态。追问使用 `refresh=false`，全程离线。

- 默认刷新授权的 ICU 活动、健康、课程和已配置的小米数据。传 `include_mi=false` 可跳过小米同步。数据只写教练本地缓存。训练记录与反馈按活动 ID 关联，同日多条记录会列出时间和时长以便选择。
- 近 7 天的实测总量和排课参考周分别展示。日常报告以当日之前 7 天的同源同设备数据为恢复参考。默认活动回顾 28 天，已保存的课程与剂量可回看 90 天。超过 21 天的处方若仍有连续训练和近期强度证据，优先复验已完成的剂量。持续中断、未恢复和可用时间会影响执行。窗口和进阶规则是产品启发式。
- 最佳 5、10、20、30、60 分钟均功率按原生时间轴积分，超过 10 秒的断点不跨接。比较同来源、同运动、时长相差不超过 20% 的骑行。路线标识相同才标同路线。训练当天晨间数据和次晨变化分开显示。相近时长的自由骑不计作处方达标。
- `daily_coach` 保留 ICU 已有课程，从明天起试排七天。已有本地周期时按当前周期的剩余日期调整。先用 `propose_plan` 保存本地草案，选定后再用 `start_coaching` 激活。插件不修改 ICU 课程。
- `record_feedback` 接受自然语言和结构化字段。提供 `activity_id` 或 `ride_date` 可记录自由骑，即使原课已不在日历。指定 `event_id` 或 `session_id` 记录具体课程结果。替代骑用 `outcome="substituted"`。只按本人描述填写 RPE、完成情况与恢复日期。未识别内容保留为备注。

```jsonl
{"tool":"daily_coach","arguments":{"as_of":"2040-05-12"}}
{"tool":"record_feedback","arguments":{"as_of":"2040-05-12","ride_date":"2040-05-11","text":"原课难度太高，改骑了其他路线，RPE 7，今天已恢复"}}
{"tool":"daily_coach","arguments":{"as_of":"2040-05-12","refresh":false,"detail":"summary"}}
```

## 五分钟运行

Python 3.10+。源码直接放在仓库根目录，无须解压或寻找构建产物。JSONL 接口只需 Python 标准库；标准 MCP 接口需要安装可选 SDK。

### 1. 克隆

```sh
git clone https://github.com/Aflen72/for-ride.git
cd for-ride
```

### 2. 查看可用工具（无需账号）

```sh
python -m indoor_coach --list-tools
```

仓库只包含插件源码、使用说明及独立构造的合成自动化测试；不提交个人试用输入、输出、活动或健康记录。

### 3. 安装给 AI / agent 使用

建议建立独立虚拟环境。macOS / Linux：

```sh
python3 -m venv .venv
.venv/bin/python -m pip install ".[mcp]"
.venv/bin/indoor-coach --list-tools
```

Windows PowerShell（无需修改执行策略或激活脚本）：

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install ".[mcp]"
.\.venv\Scripts\indoor-coach.exe --list-tools
```

不需要 MCP 时可改为 `python -m pip install .`。安装后也可以从其他目录启动 `indoor-coach` / `indoor-coach-mcp`；将下方 MCP 配置的 `command` 指向该虚拟环境 Python 的绝对路径。首次安装依赖需要联网；本地分析不需要账号或网络。

生产默认数据库 `~/.indoor-coach/coach.sqlite3`。SQLite 是明文文件，不是加密保险箱；请使用系统磁盘加密和适当目录权限，避免云同步目录。

## Agent 接口

**支持官方 SDK 的 MCP stdio，以及无需依赖的 JSONL 协议。** 宿主启动 `python -m indoor_coach --db <本地路径>`，每行输入一个对象，每行 stdout 返回一个结果；进程支持多次请求。其他 agent 可用 subprocess 包装工具，也可直接导入 `indoor_coach.service.Service`。

```json
{"id":"a1","tool":"analyze","arguments":{"as_of":"2040-11-15","ftp":240}}
```

成功 `{"id":"a1","result":...}`，错误 `{"id":"a1","error":{"code":...,"message":...}}`。错误不回显原始数据或认证信息。`--list-tools` 查看所有工具。

| 工具 | 参数 | 副作用 |
|---|---|---|
| daily_coach | as_of、refresh、include_mi、ftp、device、timezone、detail | 刷新并复盘，给出下一课建议 |
| record_feedback | as_of、text、ride_date、activity_id、event_id、session_id、feedback、outcome | 记录本人陈述，歧义时返回候选 |
| prepare_analysis | as_of、可选 ftp / target_id / history_days / refresh / detail | 默认读取授权 ICU 数据并写缓存；未传 FTP 时另检查当前室内设置 |
| import_activities | records 数组 | 写本地数据库 |
| import_wellness | records 数组 | 写本地数据库 |
| import_baseline | record 对象 | 写本地数据库 |
| sync_icu | oldest, newest：YYYY-MM-DD | 读取 ICU，写本地数据库 |
| analyze | as_of，可选 ftp / detail | 无 |
| propose_plan | as_of，可选 ftp / detail | 保存本地草案并回读校验 |
| list_proposals | 可选 limit / after / detail | 无；无参保留旧列表 |
| get_proposal | proposal_id，可选 detail | 按 ID 读取单份草案 |
| preview_icu | proposal_id、account、timezone、可选 ftp / selection | 只读最小课程导出，不批准、不写远端 |

请求 `id` 可省略、设为 `null`，或使用字符串/整数；布尔值和其他类型会返回 `invalid_request`、`id: null`，后续行仍继续处理。

当前版本还提供以下工具；目标、时间与历史约束均为通用能力，不内置个人训练目标：

| 工具 | 参数 | 用途 |
|---|---|---|
| sync_mifitness | days、device、as_of、cloud、timezone 均可选 | 导入小米日常健康数据，返回各来源状态 |
| data_health | 无 | 查看源库、各字段覆盖及最近同步结果 |
| sync_streams | oldest、newest、可选 max_activities | 保留原始时间轴，更新旧抽样缓存；只写本地 |
| analyze_trends | as_of、可选 weeks / ftp | 按来源/设备/类型分组的关联、完整周负荷与时间加权解耦 |
| get_icu_workouts | oldest, newest, refresh?, detail? | 只读获取 ICU 已有计划课程、结构化训练段及平台配对信息 |
| set_goal | goal | 保存通用目标、周预算、星期可用时间、单次上限和模板偏好 |
| get_goal | 无 | 读取已保存偏好，不必每次重新询问 |
| import_training_days | records：date、status | 声明完整室内骑行记录、明确休息或未知 |
| prune_proposals | 可选 confirm，默认 false | 预览或清理本地旧草案 |

### 持续教练模式

教练会保存当前训练周期、每节课的处方、实际骑行配对、训练反馈和计划修订。默认周期为 4 周（可设 1–12 周），每次只开当前一周的课；后续周依据执行和恢复更新，不预先声称已经找到了最佳周期化方案。通用方向统一为提升可持续骑行功率，并在有体重记录时跟踪功体比；个人数值目标和可用时间由 `set_goal` 配置，代码不写入个人目标。

日常可以直接对宿主说：“复盘今天骑行，说明下一次同类课该重复还是进阶，更新本周剩余安排。”插件向 Codex / DeepSeek 等 MCP 宿主提供同一套状态和决策，不另付费调用内置大模型。

1. `daily_coach` 一次读取授权记录、已有课程和本地训练周期。需要完整 ICU 证据再用 `prepare_analysis`。
2. 没有周期时，用 `propose_plan` 生成草案；选定后调用 `start_coaching(proposal_id, as_of, weeks=4)`，只在本地启用。已有周期时 `propose_plan` 会指向现有计划，避免各次对话生成互相冲突的权威计划。
3. 骑行前 `coach_review` 返回今日/下一节课程；可用 `record_checkin(as_of, recovery, limiter, notes)` 记录本人陈述的恢复感受。`recovery` 为 recovered / normal_tired / not_recovered，`limiter` 为 none / fatigue / illness / pain。它与手环数据分开保存，不能代填。完全缺少可比较的客观恢复指标时，当日本人明确报告恢复、且有熟悉强度历史，可支持入门剂量；没有反馈不会被当作异常值。
4. 骑行后用 `record_training(session_id, as_of, activity_id, feedback)` 确认配对并记录反馈。同日唯一记录也只是候选；多条记录需辨认，缺记录是待核对，不能自动判失败。`outcome=skipped` 必须说明原因，`outcome=unconfirmed` 可撤销误配，旧版本仍保留。
5. `coach_review` 给出复盘和 repeat / progress / hold / regress 决策；`update_coaching(as_of)` 预览，`apply=true` 保存本地修订。周内只调整未来未完成课程，已完成、过去及明确取消的课程保留；扣除已骑及未配对的记录，不把错过的课追加为补课。周末生成下一周，周期结束用 `end_coaching(as_of, reason)` 复盘关闭。

`feedback` 支持：`rpe`（0–10）、`work_completed`（all / partial / none / unknown）、`difficulty`（easy / about_right / too_hard）、`limiter`（none / time / equipment / fatigue / illness / pain / other）、`recovery` 及 `recovery_date`（实际训练之后的日期）、`notes`。可先记训练反馈，再补次日恢复。因时间/设备中断优先重复，不当作能力下降；反馈缺失不取消熟悉训练，也不会获得自动进阶。

进阶要求近期连续两次同类、同剂量、同 FTP 的确认骑行，工作段有完成证据、难度合适或偏轻、RPE ≤8，并明确报告随后 1–3 天恢复。每次只延长工作段：甜点/阈值每段加 2 分钟，短间歇每段加 1 分钟；组数、恢复段和目标功率保持，最多两级，再复盘而非无限增长。新剂量必须重新积累完成证据，修改 FTP 不算进阶。以上次数、RPE、时间窗、步长都是可审查的产品启发式，不是经过临床或训练试验验证的阈值。

已有原生功率流时，只有明确提供 `workout_start_s`（处方在该记录中的起始秒数）才按真实时间核对每个工作段：报告覆盖率、均值和目标范围内占比。覆盖至少 90%、已覆盖时间至少 80% 落在目标范围内才标记 on_target；超过 10 秒的数据间隙不补齐。缺起点、缺流或缺测为 ungraded，偏离目标不直接解释为能力不足。无逐段证据时，主观“全部完成”会标明为本人反馈，不冒充测量结果。

`coach_review(detail="human")` 输出可读中文复盘。课程历史、修订及反馈仅写入本地教练状态，不修改导入的骑行/手环记录，不上传日历，不自动修改 FTP。外部日历导出仍走独立预览和 writer 流程。

结构借鉴了 [Section 11 的初始定位与进阶区分](https://github.com/CrankAddict/section-11)、[Domestique 的周计划与执行核对](https://github.com/platypus45/domestique/blob/clean-main/src/week_plan.py)、[Sirdar 的持久教练上下文](https://github.com/Kingler16/Sirdar/blob/main/src/core/coach.py)。这里是本项目的独立实现；开源实现本身不等于科学有效性的验证。

### ICU 历史课程与执行反馈

course_execution 将已配对的 ICU 课程、实测骑行、原始功率工作段及训练日/次日健康记录关联起来；analyze_trends、prepare_analysis、analyze 和 coach_review 均返回该履历。无需激活本地周期。窄窗口查询未来课程会保留窗口外的历史课程，避免覆盖已完成履历；当前窗口仍以本次远程读取为准。prepare_analysis(refresh=true) 仅对已配对质量课补齐缺失的原始功率流；只读分析不会联网或把计划当成完成。

固定功率容差为 max(10 W, 目标功率的 5%)；工作段覆盖至少 90%、覆盖时长至少 80% 达到容差下沿，且平均功率位于容差带内，才认定完成目标剂量；瞬时处于带内的比例另作功率控制指标，短暂超上沿不抹掉完成。明确报告的起始秒数可用于对齐；否则只在记录从零开始、课程热身和组间恢复覆盖至少 90%、均值均匹配目标容差时使用零点，不搜索偏移来提高完成率。分段实测均值、覆盖、名义目标与判读功率带分别展示。缺数据或无法对齐仍保留课程配对及补数需求，不推断失败。

record_course_feedback(event_id, as_of, outcome, activity_id?, feedback?) 保存单独的课程反馈，outcome 为 completed / substituted / skipped；feedback 与 record_training 的体感字段一致。替代骑行不计作原课完成；不从穿戴数据填写 RPE、难度或恢复感受。反馈按账号、课程和报告日期保存，不修改原始活动、健康数据或 ICU 课程。

已完成的绝对功率、组数、时长和恢复段进入训练履历与新排课依据，不映射回入门模板。缺少 RPE 不抹掉已验证完成剂量，但进阶仍需要可比较的完成与耐受反馈。一次后续困难或替代不清除历史完成记录；多日恢复问题继续由恢复模块处理。

### 关联分析与排课

`analyze_trends` 的窗口精确为截至 `as_of` 的 `weeks × 7` 天；活动、健康记录和滞后配对均不越过该日期。受限来源、隔离记录及未测量的功率不进入趋势计算。每个健康字段直接读取窗口内所有已保存来源快照，以来源、设备和测量类型建立独立时间序列；当天手工覆盖或显示优先级不会截断其他来源的历史，也不会用合并值替换来源自己的测量值。如小米夜间 HRV 类型未明确为 RMSSD，就保留 `XIAOMI_OVERNIGHT`，不与 RMSSD 合并。每组报告配对日期和数量，至少 10 对才报告探索性 Pearson r；零变异单独标出。不同来源可以分别形成带明确标签的序列对，但不拼接序列或合并样本。顶层 pairs 是跨组去重的日期对数，不能用它替代单组样本量；同一天多份来源记录不构成独立样本。health_series 报告各序列实际天数与其中曾被合并视图选中的天数，noncomparable_health_days 只列没有任何可比较来源的日期。findings 展示配对最多的一组（同数量优先同来源/设备，再按标签排序），primary_group_index 指向该组；选择不参考相关系数大小、方向或结果状态，其余组保留在完整输出中。来源、设备与 HRV 类型来自已存元数据；手工导入的类型标签不代表算法经过独立核实。这个最低样本数不是统计显著性保证，时间自相关、选择性缺测、共同环境与多重比较仍未控制。

目前关联包括已记录室内骑行负荷与次日 HRV/静息心率、前夜睡眠与醒来日 HRV/静息心率。time_alignment 明确标注：次日指标描述训练后恢复，不可倒推前一天开练前状态；同夜睡眠与健康指标的关联也不是当日输出预测。取消了以当天最高 NP 当作表现或体能的关联。整场 NP/HR 仅列描述值，不把不同课型拟合为适应趋势。心率分区按保存边界分别统计，不输出旧“极化指数”。

缺记录不等于休息。`import_training_days` 接受 `{"date":"2040-06-01","status":"rest"}`（明确无室内骑行）、`complete`（该日全部室内骑行已记录）或 `unknown`。有已记录活动且 ICU 清单同步完整的日期，可作为“已上传活动”的完整记录；这不证明现实中所有运动都已上传。空白日期即使同步成功，也须明确休息才能计零。受限/隔离活动、部分同步、缺功率及与休息冲突的记录不计完整日负荷。未记录日与因 FTP/功率缺失无法计算负荷的日期分别列出。跨周的查询窗口可能涉及五个 ISO 周；首尾未覆盖完整七天时标记为 `partial_window`，窗口外或尚未到来的日期列入 `outside_window_days`，不当作缺测。单调性/strain 只对完整 ISO 七日周计算，使用 TSS 的描述性类比，不沿用 session-RPE 研究的风险阈值。

解耦保留原始时间轴，以真实经过时间划分两半、加权平均功率和心率。默认排除前 10 分钟与末 5 分钟，剩余至少 20 分钟；单个间隔超过 30 秒不填充，每半段覆盖需至少 90%。功率变异系数超过 0.15、两半功率相差超过 5%、均值超过 80% FTP 或 FTP 未知时，不给阈值判断。这些筛选和剪裁是公开的产品启发式，不等于证实稳态或乳酸阈值。它是平均功率/HR 比值的变化，**不是 TrainingPeaks 的 NP 公式复刻**；高温、补水、传感器误差等仍可能影响结果。旧抽样缓存返回 `legacy_downsampled`，再次 `sync_streams` 才更新。

`set_goal` 替换本地偏好；字段可省略，`get_goal` 可先读取当前偏好。下面只是格式示例，不是用户默认目标：

```json
{"goal":{"weekly_hours":4,"weekly_sessions":3,
         "availability":{"1":45,"3":60,"6":120},
         "max_session_minutes":90,"max_weekly_increase_pct":10,
         "preferred_protocol":"auto"}}
```

`availability` 的键是 ISO 星期字符串（1 周一至 7 周日），值为可用分钟数，未列出的星期不可排课。`weekly_hours` 是周预算，`weekly_sessions` 是最多课次；`max_session_minutes` 是单次上限。默认最多 3 次、单次最多 150 分钟，可通过配置调整；有测量记录时单次不超过近期已完成的最长时长。仅质量课另设 90 分钟模板上限，轻松/耐力课不再套用这个限制。少于 20 分钟不生成完整课程。训练方向统一为提升可持续骑行功率与功体比，省略 `type` 时为 `ftp`。既有 general / ftp / endurance / event / weight 标签仅保留为背景，不再改变时间分配。可选 `target_ftp_w`（30–700 W，与 FTP 输入范围一致）和 `target_wkg` 分别记录个人目标，不设置数值也能使用教练。`training_objective` 同时返回当前参考值、个人目标及差值；体重缺失时仍可使用功率目标，W/kg 保持未知。两个目标分别展示，W/kg 对应瓦数只在“记录体重不变”的假设下折算，不自动生成减重建议。目标差距和 `target_date` 不直接提高强度或决定减量，也不预测达标日期。当前设置 FTP 的变化不等于经过测试确认的能力增长。

草案中的 `training_focus` 说明本周训练如何服务于功率发展；实际路线依训练历史、课程完成情况、可用时间及恢复证据决定。分析、草案与教练复盘的完整/摘要/人类可读输出都保留通用方向及个人目标上下文。

默认 `auto` 按已测量训练经历与当前恢复证据选择课型；显式或保存的 `conservative` 保留纯低强度偏好。可选 `short_intervals`（标准 4×4，较小剂量 3×4 分钟，95–105% FTP）、`sweet_spot`（标准 3×8，较小剂量 2×8 分钟，88–92% FTP）及 `threshold`（标准 3×12，较小剂量 2×8 分钟，95–102% FTP）。目标类型、日期和 W/kg 不直接选择生理训练阶段。

尚无确认课程反馈时，初始质量课以已知 FTP、最近 28 天内至少四个有测量功率且不少于 20 分钟的训练日、跨度至少七天、最近一次不超过七天为基础，不要求完整周或把空白日补成休息。恢复指标沿用同来源/设备的个人参考，每项至少三天；当前冲突字段不作为恢复支持。处理方式为：

- 初始课型和剂量由已测量训练历史决定。重复较高负荷经历支持标准甜点；较充分的阈值暴露可用于自动选择阈值起点。显式选择新课型时可从该课型的小剂量开始，缺少整次骑行高 NP 不会自动改成另一课型。
- 当前有可比较恢复指标时，缺少其他指标、单项孤立波动、混有自述负荷均不自动重置入门剂量。完全缺少当前恢复时先补体感；明确报告已恢复可提供主观恢复依据。
- 有近期确认课程与完成反馈时，以已完成剂量及反馈为准，初始模板和整次骑行 NP 不能覆盖它。单日孤立波动保持已完成剂量、暂缓继续加量；急性或持续疲劳、疾病疼痛按恢复规则处理。
- 未测量、受限、未来和过短活动不会制造训练暴露；未配对课程和计划日期不会制造完成或进阶证据。

初始模板固定组数、工作与恢复段。确认两次同剂量课程完成、难度/RPE 可接受且随后恢复后，每次只延长工作段，保持功率、组数和恢复段；没有“两级以后停止”的终点，每一步继续要求新完成反馈。初始排课使用 25% 工作段比例参考；已有完成反馈支持的剂量和进阶不受它自动否决。课程不另设模板专用 90 分钟上限，按用户时间、近期训练和负荷预算排课。进阶无法安排时，返回实际剂量和具体约束，不能把“建议进阶”显示成“已经落实进阶”。已结束周期的有效完成记录通过 `training_response` 接回下一轮新排课。`planned_intensity` 只区分工作和支持分钟，不宣称生理分区比例。

排课分别处理记录覆盖、已完成时长和恢复信号：

- 最近完整周有训练且至少两个完整活跃周时，周参考取最近周与完整周均值较小值，再应用 `max_weekly_increase_pct`（0–20，默认 10）；仅一个完整周时沿用该周，不自动加量。
- 周记录不完整但存在有效测量骑行时，取最近 14 天内任意连续七天的最大已记录时长，作为已观察的周参考。若这 14 天没有记录，则回看 28 天并标明较旧参考；最近七天无记录时明确提示训练情况未确认。空白日仍为未知，参考不是完整总负荷或身体能力上限。
- 记录不完整时，若近期两次确认完成及恢复反馈支持进阶，可在配置的周增幅内增加已观察参考预算；当前恢复需要维持时不增长。空白日继续保留未知，不补零也不自动补课。
- 单次上限服从可用时间、用户上限及已完成的最长骑行。有重复长骑时，以第二长的已完成时长安排一个长耐力日；不会把单次长骑乘以课次。其余预算分配到其他课程。
- 只有没有可用测量历史，或最近七天明确全部休息，才采用每次最多 30 分钟、整周最多 90 分钟的起步/恢复预算。确认休息与漏记不会走同一分支。
- 缺测或单日孤立告警不压缩整周，也不自动取消全部质量课。`recovery_assessment` 区分孤立波动、近期需复核、持续主观反馈、多日相互支持的异常和明确不适；孤立波动维持历史支持或已完成剂量，暂缓进一步加量；未恢复则延后，不补课。
- 趋势使用最近三个日历日，与这三天之前七天的同来源/设备/类型基线比较（至少三个基线样本）。睡眠较基线少至少一小时、RHR 高至少 7 bpm、HRV 不超过基线的 80% 为观察标记；最近三天至少两天且当天仍异常才视为持续信号。缺失日不填正常，已恢复正常的指标不继续按过去异常计数。睡眠为一类信号，RHR/HRV 合为另一类，避免重复计数。
- 单次未恢复反馈、同日多个领域异常或单领域持续异常，先调整近期课并把质量课至少延后一个日历日，不扣整周分钟。两个不同日期（含当天）的未恢复反馈，或当天未恢复加一个持续客观领域，暂按原未执行预算的 85% 排轻松课；两个持续客观领域，或持续主观反馈加持续客观领域，暂按 75%。已完成训练保留；重复更新从原预算重算，不叠加减量。次日重新评估，信号缓解可恢复未来课程，但不补做过去或明确跳过的课程。
- 明确的当天生病/疼痛反馈优先处理，暂停质量课并复核，不猜测固定整周减量比例。RPE 高、旧训练困难或缺少主观反馈均不自动等同持续疲劳；`record_checkin` 和有日期的训练后恢复反馈按日期汇总。过去未解决的训练困难限制加量并要求复核，不因一条旧疲劳记录永久取消质量课。

计划功率区间上沿的 TSS 代理值受所选参考窗口中可计算的测量负荷约束；任一参考骑行缺少功率则不伪造总负荷上限。这不是实际课程 TSS。上述窗口、增量和减量比例均是产品启发式，不是已验证的恢复/受伤风险阈值。CTL/ATL 只报告日期和描述值，不按固定差值决定强度。

读取 `planning_limits`、`constraint_reasons`、`unmet_target_minutes` 和 `unmet_sessions` 可知为什么没排满。摘要与人类可读报告也保留约束说明。每次 `propose_plan` 重新读取历史；不把探索性相关系数自动转成处方，不自动调整 FTP 或写远端日历。当前负荷范围是室内骑行，其他运动与生活压力需要另行核对。

口径依据及边界：[TrainingPeaks 对稳态 EF/解耦的说明](https://help.trainingpeaks.com/hc/en-us/articles/204071724-Aerobic-Decoupling-Pw-Hr-and-Pa-HR-and-Efficiency-Factor-EF)、[训练强度分布综述](https://pmc.ncbi.nlm.nih.gov/articles/PMC4621419/)、[Foster 训练单调性原研究](https://pubmed.ncbi.nlm.nih.gov/9662690/)。[IOC 训练负荷监测共识](https://bjsm.bmj.com/content/50/17/1030)强调个体化、灵活调整及训练内外负荷监测。[训练反应监测综述](https://pubmed.ncbi.nlm.nih.gov/26423706/)也提醒不能只依赖客观设备指标，应结合主观恢复感受。插件不推算主观评分；通过教练模式记录本人反馈，质量课保留当天复核条件。这些来源不验证本插件的排课默认值。[心率监测综述](https://www.frontiersin.org/journals/physiology/articles/10.3389/fphys.2014.00073/full)强调测量误差、个体变化与训练背景；上述三日/七日窗口、阈值及 15%/25% 减量均为可审查的产品启发式，不是研究验证的诊断规则或最优减量剂量。

当天某项健康数据缺测时，`current` 仍为 null，不拿昨日值填充。`latest_observation` 单独给出最近观测的日期、值和年龄；`reference.history_sample_count` 保留窗口内历史记录数量，`sample_count` 只统计可与当前来源/设备匹配的参考。历史参考直接查询已保存的同来源快照，不要求该来源曾在当天的合并结果中胜出；手动记录优先级继续决定当天显示值。HRV 还须匹配测量类型，不混用 RMSSD 与 XIAOMI_OVERNIGHT。每个指标每天最多计一个样本，排除当天、未来及窗口外记录；未知设备/类型不建立同组基线。`reference.series` 标明来源、设备和测量类型，`sample_dates` 列出参与计算的日期，`selection_basis` 区分来源快照、无来源元数据的直接输入和显式手动均值。显式导入的手动均值仍保留原有覆盖语义。摘要和人类可读结果也区分“今天缺测”与“没有历史”。本地 Mi Fitness 的睡眠、静息心率以及云端 HRV 均保留调用者配置的设备标签，用于后续分组；该标签不是硬件身份认证。

`planning_limits.volume_evidence` 给出参考日期、对应活动、覆盖状态与实际增量；`recovery_adjustment` 单独说明多日/主观恢复决策、减量范围、比例及复核日期。`observed_volume_reference` 表示目标超过已记录参考量，`starter_volume_limit` 仅用于无测量历史的起步预算；两者均不是身体能力上限。未设置 `availability` 时返回 `availability_basis=assumed_all_weekdays` 和 `availability_confirmed=false`，草案日期尚未经个人日程确认。目标、预算与可用时间始终读取本地偏好，不写入代码默认值。

### MCP 接入其他 AI / agent

```sh
pip install '.[mcp]'
python -m indoor_coach.mcp_server
```

宿主配置示例（替换绝对路径；不在配置中硬编码凭据）：

```json
{"mcpServers":{"indoor-coach":{"command":"/absolute/path/to/python","args":["-m","indoor_coach.mcp_server"],"env":{"INDOOR_COACH_DB":"/absolute/path/to/coach.sqlite3"}}}}
```

使用安装了本项目和 MCP SDK 的 Python；Windows 可指向虚拟环境的 `Scripts/python.exe`。MCP 与 JSONL 暴露相同 17 个工具，无外部写入工具。已通过真实子进程 MCP 握手、工具发现、提案与回读测试。需要短响应时，在分析、提案和详情请求中传入 `detail: "summary"`；默认 `full` 保留旧字段格式。列表大时使用 `limit`（1–100）和上一页的 `next_cursor` 作为 `after`；传分页参数才返回分页对象。通过 `get_proposal` 读单条完整草案，无需列表全量回传。SDK 可能向 stderr 输出非致命依赖警告，stdout 保持协议格式。

### 数据格式与缺失

活动：`id`、`date` 必需；可选 `hr_zone_upper_bpm`（逐区心率上界）、`hr_zone_time_s`（对应秒数）、`sport`、`indoor`（true/false/null）、`duration_s`、`avg_power_w`、`normalized_power_w`、`avg_hr_bpm`、`source`、`restricted`，连接器还会记录 `available_fields`、`withheld_reason` 与 `source_status`（independent / restricted / unknown）。明确室内骑行才进入训练统计，未知类型不会冒充骑行台。没有数据的日期不意味着休息。

每日健康：`date` 必需；可选 `sleep_hours`、`bedtime`（HH:MM）、`hrv_ms`、`hrv_type`（如 RMSSD）、`device`、`resting_hr_bpm`、`deep_sleep_pct`、`light_sleep_pct`。暂无请省略或传 null，不要填 0。日期使用用户自己的当地日历日，所有输入须统一时区；手动输入不自动跨时区校正；Mi Fitness 导入按下节规则转换。睡眠时长由用户提供，不用入睡时刻推算。

手动七日均值：健康字段同上（不含 date），必需 `period_start`、`period_end`、`sample_count`（1–7），可选 `source`；区间最大七天。它是独立的汇总参考，不伪装成七条观测。HRV 要保留指标类型及设备来源，不同来源不混算。七天仅为初始参考，非充分验证的长期生理基线。

ICU 平均功率优先读取 `icu_average_watts`；该字段缺失或为 `null` 时读取 `average_watts`。明确的 0 不视为缺失，非空但无效的主字段也不会被备用值替代；两个字段均无可用值时保留缺失状态。

### 同日多来源与冲突

手动、Mi Fitness 本地/云端及 ICU 的规范化记录分别保存在 SQLite。同步时 **手动非空值优先**，ICU 的 null 不抹掉手动睡眠、HRV、静息心率或设备；非空冲突保留两份并在同步/分析结果的来源信息中报告。HRV 数值、指标类型、设备作为一组选择，绝不把手动设备名贴到 ICU 数值上。ICU 未提供设备的 HRV 不跨来源比较；当前保守实现中不会生成 HRV 相对基线判断。

重复手动录入按字段更新，省略字段保留已有手动值；显式 null 清除该字段的手动优先值，允许按优先级回落到自动来源。清除 HRV 数值时整组回落。来源快照是每个来源的最新状态，并非不可篡改审计历史。旧版无来源记录保守迁移为手动数据。

显式 `ftp` 优先，含义是用户提供的室内 FTP。未提供时，`prepare_analysis(refresh=true)` 可用授权身份读取当前 Ride 的 `indoor_ftp`；普通 Ride FTP 或活动历史 FTP 不是替代值。不从单次低心率或运动自动上调。活动 TSS 仍只是按适用于报告的 FTP 估算，不是活动当时的原始 TSS。FTP 不可用时不给固定瓦数。

## Mi Fitness CN 数据接入

复用已登录的 [mi-fitness-mcp-cn](https://github.com/HUAYUE1024/mi-fitness-mcp-cn)，无需向模型提供小米凭据。源码运行默认查找 for-ride 同级目录；其他安装位置在宿主进程环境设置 `MIFITNESS_REPO`。读取其 `_data/mi-fitness-mcp/config/config.json` 中的数据库路径；没有该配置时使用 `_data/mi-fitness-mcp/data/mi_fitness.db`，也可用 `MIFITNESS_DB` 指向已有库。接入不会创建或重写上游数据库、登录文件或全局配置。

```json
{"tool":"sync_mifitness","arguments":{"days":7,"device":"Xiaomi Smart Band 11","timezone":"Asia/Shanghai"}}
{"tool":"sync_mifitness","arguments":{"days":7,"as_of":"2040-11-15","cloud":false,"timezone":"Asia/Shanghai"}}
{"tool":"data_health","arguments":{}}
```

`days` 支持 1–90；`as_of` 是窗口结束日，省略时用所选时区的今天。`cloud=false` 完全离线，只读本地库；默认另外读取云端睡眠和明确的静息心率。源库本身是否最新仍由既有 Mi Fitness 采集流程决定，`sync_mifitness` 不冒称刷新了上游源库。云端导入使用独立子进程，复用系统 keyring 登录；最多等待 120 秒，失败返回原因，宿主不修改 `platformdirs` 或加载上游依赖。

- 本地时间戳必须带 UTC 偏移，再统一转换到 `timezone`。睡眠归属于醒来日期，选择该日最长的非午睡记录；零分期时长保留为零，缺失分期不填零。云端分期占比以明确提供的深睡、浅睡、REM 分钟数之和为分母，不等同于卧床时间占比。
- 本地和云端静息心率分别取日内最后一条有效静息样本，云端只读 `resting_heart_rate`，不再取最大值；全天心率均值仅保留为描述性附加数据。
- 云端 `avg_hrv` 保留既有数值/毫秒字段映射，类型标为 `XIAOMI_OVERNIGHT`，不再声称已确认 RMSSD 测量协议。设备名是用户配置的标签，不是已核验的硬件序列号。
- `mifitness_local`、`mifitness_cloud`、`manual`、`icu` 分别保存来源快照。手动非空值优先；自动睡眠字段来自同一来源会话，HRV 值/类型/设备作为一组选择。来源差异通过 `wellness_provenance` 暴露。
- 旧版已写成 manual 的记录不自动改标签或删除。导入返回 `manual_overrides`，列出实际优先的手动字段及日期（不依赖设备名是否匹配），提示这些旧覆盖值仍可能胜出；需核对后通过既有手动编辑接口处理。
- 每个来源返回 `success` / `empty` / `partial` / `failed` / `disabled`。失败不等于没有数据；已存的另一来源和失败来源旧缓存都保留，`data_health.latest_mifitness_attempt` 说明本次失败。`rejected_rows` 与 `invalid_fields` 分开计数。
- 步数、血氧、压力、全天心率和小米运动总时长放在 `day_extra`，不重复插入 ICU 骑行活动或叠加为训练负荷。同一来源重复导入按日期更新，不重复新增；本地库出现多个账户或本地/云端账户不一致时拒绝合并。

JSONL 与 MCP 使用相同参数。示例中的手环型号和时区也是自用默认值。使用其他设备时请传入实际的 device、timezone，保持同一设备的标签一致。

可选脚本 `python tools/sync_mifitness_local.py 3` 会更新上游 Mi Fitness 本地缓存，需先配置好连接器。设置 `INDOOR_COACH_DB` 后还会导入教练数据库，再按环境变量 `INTERVALS_API_KEY` 的配置读取活动流。日常教练无需运行该脚本。

## Intervals.icu 只读接入

仅在你已授权的本地环境设置 `INTERVALS_API_KEY`、可选 `INTERVALS_ATHLETE_ID`（默认 0）。不要把 key 发给 LLM，不要写进示例、仓库或数据库。代码使用官方个人 API Key 的 Basic 认证（用户名 API_KEY）。通过系统安全配置注入环境变量；命令参数没有 key 入口。

```json
{"id":7,"tool":"sync_icu","arguments":{"oldest":"2040-11-08","newest":"2040-11-15"}}
```

固定官方 HTTPS 域名，读取 activities/wellness，以及未传 FTP 的授权分析所需账户身份与 Ride 设置，不支持任意 URL，不跟随重定向。读取和独立 writer 使用真实的 `for-ride` User-Agent，不伪装浏览器。错误返回可用的 HTTP 状态与阶段；仅当响应明确提及边缘错误 1010 时标记，不输出响应正文、密钥或原始请求，不自动重试。真实 403/1010 若持续出现，请按 ICU 平台支持流程排查。Strava 来源活动可能因第三方限制仅有元数据，本版保留限制标记和缺失项，不尝试绕过，不能据此断言没有训练或恢复良好。

### 室内 FTP 来源与离线边界

`ftp_basis` 会注明显式传入、ICU 当前值或缓存、账户、观测时间/当地日及可用状态。`prepare_analysis` 可在未提供手动 FTP 时读取官方 `/athlete/{id}` 和 `/athlete/{id}/sport-settings/Ride`；身份响应只保留 ID 与时区，其他字段不入库。当前 FTP 不用于早于设置观测日的历史分析。缓存仅以同一具体账户为范围，最多 24 小时；刷新失败、过期、室内 FTP 未设或无效时不把缓存旧值用于固定瓦数。默认账户别名 `0` 仅在同一进程确认身份后能复用对应缓存；重启后离线读取需本地配置同一具体 `INTERVALS_ATHLETE_ID`。换用户使用独立数据库。本版不更改 ICU 的 FTP 或设置。

新草案固定绑定 FTP 与账户（如果来自 ICU 设置）；预览无法通过另传一个接近值而改写瓦数，同一草案的绑定值过期需重新刷新和出草案。用户显式提供 FTP 仍可离线使用。

### 来源判定与旧记录修复

`strava_id` 只可能是合并关联，不能单凭它认定活动来自 Strava。连接器规范化来源枚举，仅明确 `source=STRAVA` 或显式布尔限制标记判为 `restricted`。目前核验的独立来源为 UPLOAD、MANUAL、GARMIN_CONNECT、OAUTH_CLIENT、DROPBOX、POLAR、SUUNTO、COROS、WAHOO；其记录即使含有 Strava 关联 ID，也不会因此被排除，但其他来源条款仍须遵守。

缺失、新增或未知来源枚举，以及格式异常的限制标记，一律标为 `source_status=unknown`、`restricted=null`，暂不计入训练指标。它们分别记入 `unknown_source_count`，不宣称是 Strava 限制，也不等于零负荷。共享规则同时用于 ICU、`import_activities` 验证和分析读取，包括旧库：`restricted=false` 或 `source_status=independent` 不能覆盖明确 STRAVA 来源。旧草案若含受限/未知来源活动上下文，`list_proposals` 仅返回草案ID与需要重新生成的提示，不再转发原内容，原本地草案保留。数据不完整与权限来源分别判断：独立来源没有 NP 时仍不估算 TSS。新的平台来源需核验后扩展枚举，不能依据名称子串自动放行。用户自己记录或设备原始文件的规范化数据可使用 `source=MANUAL` 或 `UPLOAD`，不能把 Strava API 数据改标签冒充原始文件。缺失来源的直接输入也暂不纳入分析；来源标签由调用方如实提供，本版不能证明文件真实来源。

修复旧版误排：更新代码后，对受影响日期范围重新调用 `sync_icu`。同步根据活动 ID 覆盖旧规范化记录，不会重复新增，只有当前官方 API 返回的、明确独立来源记录才解除旧误判。不会扫描本地库批量清除限制，不会改变明确 Strava 来源的状态；未重新返回的历史记录保持原样。重新同步成功后再运行 `analyze`。这只是重新读取已授权 ICU API，不绕过限制，不新增数据来源或网络端点。

依据：[ICU 字段定义](https://forum.intervals.icu/t/server-side-data-model-for-scripts/25781/16)、[官方关于合并关联的说明](https://forum.intervals.icu/t/api-access-to-intervals-icu/609/419)。本工具不代理 Strava API/MCP，也不将已知 Strava API 指标转给 AI；参见[现行 Strava API Policy](https://www.strava.com/legal/api_policy)。

**未做真人账号端到端联调。** 测试使用合成记录及模拟 HTTP。面向多用户分发应增加官方 OAuth / PKCE 和宿主授权，不分发个人 key。

- ICU 活动的平均心率为 0 时按缺测处理（`missing_zero`）；非零越界或无效值记为 `invalid`。这不推断传感器故障，不影响该行的有效时长、功率和已知负荷。手动导入的校验不变。
- 活动或健康列表中的坏行逐条跳过，保留有效行，`sync_icu` 返回 `partial` 和计数。同窗口总负荷标为不完整；`analyze`、`prepare_analysis` 和摘要都保留核查限制。窄窗口复查不会填补未覆盖日期；已知被拒绝的目标不会从旧缓存充作新结果，也不会换成别的课。再次同步读到同一 ID 的有效记录才解除其隔离。
- HTTP、无法解析或非列表响应仍是整次请求失败，保持旧缓存，不能把失败当成无训练。必要时检查 ICU 数据后重新查询。不会保存坏行正文或原始错误。

## 数据优先工作流：先核查已有数据，再下结论

宿主先调用 `prepare_analysis`，不要先猜测用户心率区间或让用户重复提供已经存在的数据：

```json
{"id":"review-1","tool":"prepare_analysis","arguments":{"as_of":"2040-11-15","target_id":"your-activity-id","history_days":28,"ftp":240,"refresh":true}}
```

1. 默认检查本机 ICU 凭据，按所选窗口最多各尝试一次 activities 和 wellness；未传 FTP 时单独请求账户身份与 Ride 设置。未配置/失败会留下查询状态并继续用本地记录，不循环追问或冒称已核验最新。`refresh=false`、`analyze` 和 `propose_plan` 均不联网。
2. 先检查用户自己的活动心率分区与分区时间。连接器映射 `icu_hr_zones` / `icu_hr_zone_times`，字段缺失就明确缺失。**这只是活动保存的配置，不是当前账户运动设置。** 活动流可经 `sync_streams` 单独同步；当前账户心率设置仍需另一个已授权且支持的工具。不同保存分区分别统计，不能由七区折叠推断 LT1/LT2 或极化。
3. 以明确时间窗检索此前同类骑行台记录：默认28日（可选7–90日），早于目标活动日期、时长±25%、平均功率±15%。这只是筛选对照，不是训练效果的因果证明。明确 `target_id` 不存在时不会悄悄换成另一条；省略时取最新日期，同行程同日以ID作确定性排序，不假装知道先后时间。
4. 输出观察事实、计算值与暂定解释的边界：活动ID、日期、来源、窗口、对照筛选、分区依据、缺失项和下一步。平均心率落入某区不证明整堂课的区间时间，也不证明恢复、疲劳、FTP或有氧效果。不得用年龄公式补个人分区，不猜课程结束原因。

MCP 提供 `evidence_first_review` prompt，并在服务器 instructions 和结果中传递工作流。**提示词不是强制模型守约的保证**，因此旧入口也有代码防线：

- `analyze` 不联网，始终重新审阅当前缓存，输出 `data_review`（证据审核，不是健康分）与内容快照ID。
- `propose_plan` 不接受调用方“已核查”标记，先重新执行相同审核。没有最近7日可用训练时返回 `status=needs_data`、`plan=null`，不保存完整周课；有部分证据则允许明确标为暂定的模板，没有FTP就不编瓦数。
- 手动/ICU冲突、HRV来源不可比、样本不足、未知/受限来源、缺少分区或对照、失败刷新都会进入审核问题清单。缺失项限制结论，不等于异常或休息。
- 同步日志保存窗口、时间、状态和安全的质量计数；隔离所需的活动标识保存在本地，不记录密钥或原始错误。历史曾成功查询不代表现在数据仍新鲜，最新失败会明确显示。请求覆盖窗口也不等于所有记录有效，更不保证用户记录了每一场训练。

宿主应先利用可访问数据；只有核查后仍影响具体结论的缺项才问。用户明确“暂无”的数据应保留缺失状态，不反复索取。当前仍是汇总分析与模板，不是自动教练或生理诊断。

## 教练报告与执行建议

人类可读报告先给建议，再给决定建议的训练与恢复依据、课程执行要点和课后反馈。默认正文不再附加通用免责声明、术语编码和重复的证据边界；完整 JSON 保留来源、缺测、规则参数和限制供核查。当前缺失或冲突仅在影响下一步行动时提示。

`coach_guidance` 对已有 ICU 课程默认保留原定功率、组数与时长。自动排新课的候选模板仅用于新计划，不能作为已有课程的剂量或个人能力上限；整次骑行 NP 没达到阈值暴露条件，也不能据此认定无法完成阈值间歇。单项短期恢复波动保留原课，用热身和首组表现决定后续执行；急性或持续恢复问题及明确不适可调整近期训练。恢复缺测先确认体感，课程解析或偏好冲突先核对，不自动改成入门甜点课。未来课程在执行日复核。建议与原始课程分开返回，不写回 ICU；保留课程时展示原生训练段。体重、FTP、目标与日期均读取数据，不写入个人默认值。

多指标和主观反馈共同指导训练调整的原则参见 [AIS 训练负荷立场文件](https://www.ausport.gov.au/ais/position_statements/training-load-in-relation-to-loading-and-unloading-phases-of-training)；该来源不验证本项目的具体阈值。产品仍使用已公开的恢复与课程规则，本轮改变的是建议输出和对已有课程的应用方式。

## ICU 已有课程读取

`get_icu_workouts(oldest, newest, refresh=true, detail="full")` 通过官方 `GET /athlete/0/events?category=WORKOUT&resolve=true` 读取已排入日历的课程。可读取任意运动类型的 WORKOUT：日期、名称、时长、平台计划负荷、活动配对及 `workout_doc`。原始单位、重复组、渐变功率与 ICU 换算值保留，未结构化课程保留文字；不从名称猜测处方。`detail="human"` 展示课程段落，`summary` 仅保留概览。

`prepare_analysis(refresh=true)` 自动读取历史查询起日至 `as_of+7` 的课程；分析和教练复盘展示当天至未来七天的快照。日历读取失败、缓存没有覆盖整段日期时，先刷新再补排。远端课程不会自动算作已完成训练。

### 围绕已有课程补排

- `daily_coach` 和 `coach_review` 在 `week_preview` 返回合并日程。`propose_plan` 保存本地草案，`update_coaching` 可预览周期内的补排。没有激活周期时后者仅返回预览。
- 计划从报告日的次日开始，默认覆盖七天。当天或更早的活动通过已完成负荷及强度间隔参与判断，避免从未来预算重复扣减。活动周期只重排当前周剩余日期。
- `week_plan` 每天一行，`source` 区分 `icu`、`suggested` 和 `rest`。同日多节 ICU 课保留各自的事件 ID、时长和负荷，详细结构保存在原日历。其他运动占日期，不计入骑行时长和课次。
- `calendar_commitments` 列出固定课与补排课各自的时长、数量及预计负荷。先按训练历史、恢复和用户可用时间确定预算，再扣除原课。优先采用 ICU 计划负荷，缺少时用完整结构化功率段和 FTP 估算。未知时长或负荷按课次份额预留，汇总只报已知值。已有质量课占用当周质量课名额，强度未知时只补低强度训练。超出预算会提示复核，原课保持不变。
- 原课不复制成本地待执行课。`preview_icu` 排除所有固定日，仅允许预览新增建议。整个教练流程不上传或改变 ICU 课程。

缓存按当前凭据与账户隔离，存储在独立课程快照中。`refresh=false` 不联网；输出读取时间与覆盖窗口。成功的新快照整体替换旧快照，反映远端已发生的移动/删除；失败保留旧快照并标为读取失败，不能把失败当作日历为空。日期范围超过快照范围也明确标出。此工具只读取 WORKOUT，不能证明其他日历项目不存在。

所有调用只 GET。该功能不增加远端创建、修改、删除课程的工具，也不调用独立 writer。

## 计划与确认边界

本版只建议和保存有最低证据支持的草案；证据不足时不保存课程。下一课以 `as_of` 后一天为起点，一周建议覆盖之后七天；后续根据新数据及已确认的执行反馈更新当前周期；结束周期后保留有效完成历史。所有日期、时长、强度与分段都在提案内。

**MCP/JSONL 没有批准或外部写入工具。** `confirmed=true` 无法开启写入。本地草案和导出都不代表批准。新增 `preview_icu` 只生成可审核的最小课程导出；用户在隔离环境亲自运行独立 CLI 后才能确认、创建和回读核验。真实路线生成不在此 MVP。

## 可解释性与健康边界

逐维度呈现数据、参考、偏差、缺失和提示，不输出貌似有临床依据的综合健康百分数。深浅睡比例只记录/展示，不据此直接判疲劳。手动均值没有标准差，不能制造 z-score。跨午夜入睡时刻使用圆周均值。平均功率不能冒充 NP 算标准 TSS；无 NP 时保留负荷未知。

**当前排课结合目标、时间预算、实际训练记录、恢复证据及确认的训练反馈，仍是可解释的启发式建议。** 功能测试验证实现行为，不代表训练效果或科学有效性已经通过前瞻试验验证。

规则是透明、版本化的训练建议启发式，不是论文验证的个人医疗模型。输出供宿主 LLM解释，不让 LLM凭空补数、下诊断或自动执行。身体不适优先停训并寻求适当专业帮助，不靠一个分数决定是否安全。

## 隐私

应用本身不调用 LLM。`sync_icu` 访问 ICU；`prepare_analysis` 默认 `refresh=true`，本地已配置凭据时同样访问 ICU。`prepare_analysis(refresh=false)` 和 `analyze` 仅使用本地数据。独立 writer 会读取账户、日历和单课，用户确认后才 POST 新课；`--reconcile-only` 只 GET。**如果宿主是云端 AI，工具结果可能被宿主传给远程模型；本地存储不等于数据绝不离开设备。** 请在宿主侧告知并取得所需授权，最小化返回字段。API key 不会作为工具输出、数据库字段或错误日志返回。数据库保留按日健康数据，应自行制定备份/删除策略。本版单用户，非多租户安全系统。

## 科学与接口依据

- Intervals.icu 官方 API：https://forum.intervals.icu/t/api-access-to-intervals-icu/609
- 官方集成 cookbook：https://forum.intervals.icu/t/intervals-icu-api-integration-cookbook/80090
- HRV 引导训练研究：Vesterinen 2016，https://doi.org/10.1249/MSS.0000000000000910 （跑者研究，不能直接验证本插件骑行规则）
- 可穿戴睡眠分期误差：https://pubmed.ncbi.nlm.nih.gov/33378539/ （设备/样本依赖）
- 恢复评分综述：https://doi.org/10.1515/teb-2025-0001 （不支持随意混合指标后声称科学验证）

## 当前局限

包含汇总级分析及个人版既有的活动流/HR 解耦接口；已有多个时长的最佳连续功率统计，暂无 FIT/TCX 解析、完整功率曲线或已验证的个体训练适应模型，不把简化规则当完整教练。无 UI、托管插件商店注册、OAuth、多用户、跨机协调或真实路线。自动化测试使用合成数据；Mi Fitness 接入另外做本机只读联调，不在仓库提交个人样例。ICU 写入仍以独立用户验证为准。


## 开发与验证

```sh
python -m pip install ".[mcp,test]"
python -m pytest -q
python -m compileall -q indoor_coach tests tools
```

开发约束：个人试用的数据、样例、日志、导出、账户标识和凭据仅保留在隔离的私有环境，不得提交，也不得通过改标签冒充合成样例。自动化测试必须独立构造，与个人记录无关。提交前检查暂存文件及拟公开历史对象。

测试全用合成数据与模拟网络，**不会调用真人 ICU 账号**。未安装 MCP SDK 时 MCP 集成测试会明确跳过，不能据此宣称完整通过。GitHub Actions 配置了 Ubuntu / Windows 上 Python 3.10 / 3.12 的检查；详见 [验证记录](VALIDATION.md)。

```text
indoor_coach/    分析、SQLite、ICU 只读适配器、独立用户 writer、JSONL 与 MCP 服务
tests/          单元及真实 MCP stdio 集成测试
```

向 agent 提供工具时，请要求它区分观测值、估算、缺失和建议；展示关键依据与数据覆盖，不能自动批准草案。用户确认只覆盖具体版本，不能扩展为无限期自动执行授权。

## 许可证

本项目采用 [MIT 许可证](LICENSE)。


## ICU 课程导出与独立用户写入（首版）

`preview_icu` 参数：`proposal_id`（已有草案ID）、`account`（具体 ICU 账户ID，不能为0）、`timezone`（与账户一致的 IANA 时区）、`ftp`（新草案可省略，手动传值须与绑定值完全一致；旧草案仍需显式指定）、`selection`（`next` 或 `week`）。调用不联网、不持有 writer 凭据、不批准。将 JSONL 返回的 **result 对象** 或 MCP 返回的导出对象保存为 `preview.json`，交给用户环境；不要连同 JSONL 的 id/result 外壳保存。休息日不上传，next 是草案第一天，第一天休息时拒绝空导出。草案缺 FTP 或功率与 FTP 不符时需重新生成。

```json
{"tool":"preview_icu","arguments":{"proposal_id":"<草案ID>","account":"<实际账户ID>","timezone":"Asia/Shanghai","ftp":200,"selection":"week"}}
```

导出只包含账户、日期/时区、固定瓦数/秒数、总时长、FTP 依据、create 动作、冲突策略、不可变提案ID、最多 24 小时有效期（不超过 ICU FTP 缓存截止时间）及 SHA256。原草案范围转换成 FTP 区间中点并取整到瓦，属于需要重新审阅的具体课程，不能暗中沿用旧批准。每步不再依赖 ICU 当前 FTP；远端 `icu_ftp` 可能不同，不应当作固定瓦数的转换依据。睡眠、HRV、疲劳、活动历史与建议理由不会上传。哈希只能检测内容变化，不能证明作者或用户身份。

以下命令**只允许真人在 agent 无法访问的独立用户环境运行**（Linux/macOS 用 POSIX 锁，Windows 用非阻塞文件锁及 `tzdata`；本次尚未在 Windows 实机或真实 ICU 账号验证）：

```sh
python -m indoor_coach.writer preview.json
# 或安装后：indoor-coach-writer preview.json
# 遇到不确定结果，仅回读协调，允许过期导出：
python -m indoor_coach.writer preview.json --reconcile-only
```

CLI 用隐藏输入获取个人 API key（Basic 用户名 `API_KEY`），不会读取 `INTERVALS_API_KEY`，不会写凭据到日志。先 GET `/athlete/0` 校验具体账户与时区，再读取每个日期全部日历项目。展示完整 JSON（含每段秒数/瓦数、总秒数、FTP依据和哈希），要求用户输入带哈希的一次性完整挑战，5分钟失效；POST 前再次校验有效期、账户和日历。没有 `--yes`、`confirmed` 参数、可持久复用的批准文件或数据库 approved 标记。OAuth 接入尚未实现；官方写权限是 `CALENDAR:WRITE`，不是只读权限。

**信任边界：TTY 只是交互要求，不是身份认证。拥有相同 OS shell、文件权限、终端或进程控制能力的 AI 能伪造输入、修改代码/日志或调用 Python 内部函数。不能在这种环境提供 writer 密钥或让 agent 代输确认。** 需要用户独立设备/操作系统账户、隔离凭据与可信代码安装；同 OS 账号下的“另开一个终端”不构成安全隔离。代码不能自行检测 AI 是否在操纵 shell。无法建立这个边界时只导出，禁止执行。读取分析用的个人 ICU key 本身也可能有写能力，不能把真实可写 key 交给不可信 agent；优先隔离采集进程或使用上游只读授权。本项目工具白名单不能约束宿主 shell 的任意联网能力。

写入只用 `POST /api/v1/athlete/0/events/bulk?upsert=false&upsertOnUid=false&updatePlanApplied=false`，每请求一课，category=WORKOUT/type=Ride，本地日期 T00:00:00 和原生 `- 600s 110w` 文本，不发送私有 `icu_workout` 字段。external_id 来自应用命名空间、具体账户、不可变提案ID与课序号，不以日期作为唯一标识。任何日历项目都导致默认停止，包括备注/其他安排和同 external_id 的已有课程，不更新或删除。首次预检全周，逐课 POST 前再查；用户已编辑的课不会被覆盖。

持久日志位于独立用户的 `~/.indoor-coach-writer/executions.sqlite3`，全流程单机文件锁；不要删除日志、更换 writer home 或在另一机器并行运行。每课 POST 前提交 `submitting`；异常/5xx 为 `unknown`，创建请求明确返回 401/403/429 为 `rejected`；如果 POST 已返回新事件 ID，随后读取 401/403/429 仍为 `unknown`，保留 ID，只允许再读核验，不存在自动重试。后续运行对曾尝试课程只回读协调；没有找到不代表没有创建，unknown 禁止重发。尚有未解决课程时也停止后续新课；周计划不会整批重做。已 verified 的课不重传，重新生成相同课程导出不会重传。verified 仅代表上次核验结果；每次再次运行（包括 `--reconcile-only`）都会重新 GET 核对。远端修改为 `verification_failed`，日期列表中消失或读取失败为 `unknown`（不据此断言已删除），都不会重发。更改已尝试课程的绑定直接拒绝，需要人工调查。崩溃、缺ID或读失败保留不确定状态；`--reconcile-only` 永不 POST。

独立 GET 单课核验账户、日期、type/category、external_id、原生文本、平台 moving_time/joules，以及 `workout_doc` 的顺序、每段 duration、固定 w 功率和总 duration。只支持平坦定时恒功率结构；缺字段、未知结构、百分比、重复/渐变、舍入差异均 `verification_failed`。这不验证 Garmin 等下游设备接收，也不修改用户 FTP。200 或返回ID不代表验证成功。readback失败不会回滚、修改或重传；请在 ICU 手工检查。

不承诺 exactly-once：无上游事务性唯一约束或跨机锁，预检与POST之间其他客户端仍可能创建冲突。我们避免覆盖并停止已知冲突，但无法消除此竞态。请只运行一个隔离 writer，暂停其他自动排课。日志丢失、跨机、未知结果需人工调查，不能换一个提案ID绕过不确定状态。

协议依据：[创建课程指南](https://forum.intervals.icu/t/uploading-planned-workouts-to-intervals-icu/63624)、[官方 OpenAPI](https://intervals.icu/api/v1/docs)、[课程文本语法](https://forum.intervals.icu/t/workout-builder/1163/1)、[结构化回读指南](https://forum.intervals.icu/t/downloading-planned-workouts-from-the-api/93737)。仅合成/mock 回归测试，无真实账户写入或真人联调；真实平台字段差异将保守拒绝核验，不能将 mock 通过视为生产兼容保证。
