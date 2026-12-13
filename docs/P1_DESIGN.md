# P1 最小设计

版本：V1.2

修订日期：2026-12-13

依据：根目录 `GEOPILOT_MASTER.md` v0.2.0；状态：实现设计，待 AGY 独立审核。仅交付设计与 Spike，不提前建设完整业务系统。

## 1. 数据契约与前置校验

时间使用 Asia/Shanghai 日期下的整数秒；Spike 统一为当天 08:00 起秒偏移，输入秒值限定 0..604800（七日），跨日必须附基准日期，不混用 Unix 时间。距离为整数米，坐标为 GCJ-02 的经度、纬度；坐标只能来自受授权地图查询或明确的自建模拟场景。所有实体 ID 非空、同类唯一，跨实体引用必须存在。

| 实体 | 最小字段与校验 |
|---|---|
| TechnicianTeam | id, name, skills（集合）, start_node/location, available_from, available_to, current_task_id；`0 <= available_from <= available_to`，技能非空字符串 |
| WorkOrder | id, name, node/location, required_skills, priority（NORMAL/EMERGENCY）, service_seconds, earliest_start, latest_arrival, status（PENDING/COMPLETED/IN_PROGRESS）, locked, locked_team_id；服务时长为正整数，`0 <= earliest_start <= latest_arrival`；locked=True 必须指定存在的 owner；非锁定单不接受 owner |
| RouteStop | work_order_id, assigned_team_id, arrival_time, service_start, departure_time；整数秒、归属与路线一致；服务开始为 max(arrival, earliest_start)，离开为 service_start+service_seconds |
| Schedule | id, version, scenario_id, generated_at, team_routes, unassigned_order_ids, spatial_snapshot_id；原排程不可变，有意未分配的普通单也显式保存 |
| ExecutionState | team_id, phase（IDLE/EN_ROUTE/WAITING/IN_SERVICE）, current_work_order_id；由执行记录提供，必须与事件时刻和原排程已执行时间一致；不一致则停止推演、要求修正执行记录 |
| FrozenSnapshot | source_schedule_id/version, effective_time, frozen_prefix, teams（剩余可用起点与时刻）, orders, baseline_stops（直接引用原停靠记录）, original_unassigned_ids；冻结前校验原排程及执行状态 |
| Event | id, type（紧急插单/人员不可用）, effective_time, payload, base_schedule_version；payload 严格 schema，未知地址和歧义时间须确认，禁止 LLM 补造坐标/耗时/计划 |
| SpatialCost | origin_id, destination_id, duration_seconds, distance_meters, source, queried_at, status；完整有向边、非负整数、对角为 0；失败或缺边不得置 0 |
| CandidatePlan | strategy, solver_status, feasible, routes, unassigned_orders, solve_time_ms, validation_passed, violations, metrics, changes, objective/bound；只向用户展示通过独立校验的可行方案 |

求解入口先校验全部数据、事件时刻、求解预算（正数）、策略整数非负权重及必需边。人员不可用事件仍保留人员目录供 owner 引用校验，将其剩余可用窗口设为零；技能不匹配属于可求解的业务冲突，不作为输入格式错误。输入非法返回 INPUT_INVALID，不映射为 INFEASIBLE。Spike 采用 dataclass+显式校验，P2 才迁入 Pydantic API 契约。

## 2. 约束与事件快照

### 2.1 到达、等待与预约

`latest_arrival` 固定解释为客户接受的最晚到达时刻，约束 `arrival_time`。提前到达允许现场等待：`service_start=max(arrival_time, earliest_start)`。例如 08:10 到达、08:30 最早开工、08:40 最晚到达，则 08:30 开工；不以等待伪造更晚的 arrival。当前不支持在出发点人为延迟或沿途等待优化；路线递推为精确等式。

- 所有单最多分配一次；每个 PENDING 单要么在路线中，要么显式列为未分配。
- 紧急单必须分配且满足到达 SLA；待执行锁定预约必须分配、保持 locked_team_id、到达不晚于 latest_arrival。任何策略都不能放宽。
- 技能、人员可用窗口、服务时长与时间递推为硬约束。已完成、执行中及已承诺的途中任务不再进入可调整路线。
- 非锁定普通单迟到与未分配为软约束，分别展示，不用丢单改善迟到指标。锁定仅保护人员与最晚到达，不固定其未来顺序或精确到达秒数。

### 2.2 从原排程直接冻结，不重新求解

输入是正在执行的排程版本 S、已回填的实际执行时间、事件时刻 t、每组执行状态。模拟实验用已校验的固定排程和钟表推导执行状态；线上必须读取执行记录，若实际发生偏差应先更新原排程执行前缀，不能凭计划时间猜测实际状态。

1. 按每组原路线扫描。`departure_time <= t` 的已完成前缀原样保留（等于 t 时算完成），标记 COMPLETED，不参与重排。
2. 正在服务（`service_start <= t < departure_time`）或已到场等待（`arrival_time <= t < service_start`）：保留当前单归属、到达/开工/完工记录；本版选择不中断等待和服务，标记 IN_PROGRESS。小组新起点为该节点，新可用时刻为原预计完工时刻。
3. 途中（原上站离开或原起点 available_from `<= t < arrival_time`，且执行记录确认为 EN_ROUTE）：禁止瞬移、撤回或改派，冻结在途边和目的工单，连同其等待及服务一并承诺。小组重排起点为该工单节点，可用时间为其预计完工时间。该规则刻意不支持途中改道；未来如支持需真实当前位置与剩余路段成本。
4. IDLE/待出发：起点为最后完成节点或原起点，可用时间 `max(t, 原 available_from, 最后完成时刻)`。下一单仅在确认已经出发时才按步骤 3 承诺。事件恰好在原预计出发时，执行记录为 IDLE 时允许尚未出发；若 EN_ROUTE 则冻结该段。
5. 剩余原停靠记录逐项原样复制到 baseline_stops（含 locked 单），保留到达时间和原组。原来未分配的普通单保持显式未分配记录，但仍可参与新方案分配。新增紧急单不进入原基线。禁止重新 solve 生成基线。
6. 返回冻结前缀、可调整任务和剩余小组起点。人员不可用按“当前已承诺行驶/服务结束后不再接新单”生效；若要求立即中断当前任务，返回不支持并要求人工处理。owner 不可用但锁定单仍在时，不删除该单、不自动解锁。
7. 比较仅针对 baseline_stops 内可调整原单；冻结前缀不得改变。候选正式采用时为“冻结前缀 + 新后缀”，必须再检查拼接与版本；同一前缀行驶成本单独显示，不混入剩余优化指标。

Spike 对已知原排程先独立校验，再核对状态与时间边界；冻结函数不得调用求解器。原计划迟到或执行记录冲突时拒绝假装是有效基线，要求人工修正。

## 3. Agent 流程与幂等

`parse_event -> validate_event -> confirm_event -> freeze_snapshot -> apply_event -> collect_spatial_context -> solve_candidates -> validate_candidates -> compare -> explain -> await_human`

apply_event 在快照副本上新增工单或缩短人员剩余窗口，随后重新做输入校验；不得改写冻结前缀。修改已承诺任务或立即中断当前任务的事件需人工处理，本版不支持。压测中的预约期限收紧仅用于构造硬冲突，不扩展首版自然语言事件类型。

缺地址、时间、技能或解析失败时返回字段级追问；MCP 地址候选不唯一时让用户选择，工具和模型返回均重新校验。模型只抽取事件和解释证据，不能给出排程或虚构空间数据。

幂等键为 session_id+event_id，绑定 payload_hash 和 base_schedule_version。相同键同内容返回已有状态/结果；内容不同返回冲突。计算中并发重复请求共享同一任务；失败允许显式重试但不自动采用。事件确认只允许计算，采用候选需另一次人工确认，通过版本比较交换写入新 Schedule；旧版本候选返回 VERSION_CONFLICT 并重新冻结，不自动覆盖。只把已验证指标、变化清单和约束证据传给解释器。

## 4. 求解、校验与指标

CP-SAT 为主，开放路线，不含返程；固定种子、单 worker 压测便于复现。每次独立记录模型构建/总耗时和 solver wall time，预算只限制求解器，不代表端到端时延上限。

| 状态 | 展示与处理 |
|---|---|
| OPTIMAL | 在本模型/权重下已证明最优；仍须独立校验 |
| FEASIBLE | 找到可行解，未证明最优；展示预算、目标和下界 |
| INFEASIBLE | 求解器证明本模型无解；提供可核实冲突证据，不将猜测写为证明 |
| UNKNOWN | 未找到解且未证明无解；允许重试/增加预算，不展示伪造路线 |
| MODEL_INVALID / INPUT_INVALID | 工程/输入错误，不属于业务无解，停止并修复 |

目标为整数惩罚点：`Z=wD*D+wL*L+wU*U+wC*C+wT*T+wR*R`。D 为剩余行驶秒，L 为非锁定普通单到达迟到秒之和，U 为未分配普通单数，C 为未留在原组的原单数（含丢单），T 为仍分配原单的绝对到达偏移秒，R 为所有新增紧急单 arrival-event_time 的秒数之和。未分配原单不计算虚构时间偏移，但计 U 和 C。未在原基线分配的任务无 C/T。工单顺序变化暂不单独罚，以归属/到达变化定义扰动。

| 策略 | wD 点/秒 | wL 点/秒 | wU 点/单 | wC 点/单 | wT 点/秒 | wR 点/秒 |
|---|---:|---:|---:|---:|---:|---:|
| response | 1 | 2 | 200000 | 100 | 1 | 50 |
| stability | 1 | 3 | 200000 | 40000 | 25 | 2 |
| cost | 30 | 3 | 200000 | 200 | 1 | 2 |

这些是固定实验参数，不是字典序保证，也不预先承诺三种方案不同或稳定策略零扰动。硬约束不靠大权重模拟。独立校验器不读取求解变量：从剩余起点重算所有时间、技能、唯一性、覆盖、未分配声明、owner、SLA、锁定预约到达上限与可用窗口；重新计算指标和变更。校验失败保留 solver_status 供诊断，但 feasible=False，不展示为可用候选。

指标口径：剩余总行驶秒/分钟（不含冻结前缀、返程）、紧急响应及 SLA 分母包含所有紧急单、普通迟到数与普通单分母、未分配数/率、原可调整单扰动数/率、换组/丢单数、绝对到达偏移、硬违规数。无解/UNKNOWN 的校验为 N/A、指标为 null，不以空路线伪造零违规。

直达时间并非任意合成矩阵的理论下界；冲突解释只有在矩阵最短路径下界仍超过 SLA 时才称为物理不可达，其他组合冲突只陈述求解状态，不编造最小冲突集。

## 5. 高德能力与降级

- Web API：后端共享 Key 级串行限速器（请求开始至少间隔 0.5 秒，含重试和并发调用，≤2 QPS）；有界退避、超时、配额错误。初始矩阵按终点批量查；插单只补新节点双向缺边及新起点缺边，不重抓全矩阵。新单到 N 个不同终点通常需要 N 次请求，反向可批量，不能承诺固定两次 HTTP。路径几何只对实际展示的路线边查询。来源/查询时刻随快照固定，多策略共用，不在策略间刷新交通。
- MCP：地址/POI/周边空间感知，执行严格工具 schema、超时与配额保护；不替代确定性排程。现有探测脚本不是生产级共享限速适配器，本次不扩大改造范围。
- 千舆 isochrone：用户按钮触发，参数指纹包括起点、交通方式、出发条件、分钟预算及选项；同会话相同参数复用正在运行或已完成任务，失败重试需用户明确触发；异步轮询有超时和退避。失败/积分不足不阻塞主求解。单独标注查询条件与有效时间，不与不同快照候选混作证据；不能单独证明全局有解/无解。250 积分与免费轮询仍须接入前核实。
- 地图/模型/API 失败显示明确状态；没有有效成本就停止真实求解或经人工选择进入完整模拟场景，禁止缺边填零或混入未标注的合成边。模拟/直线展示持续显示“示意 / 模拟”。Web/MCP/千舆/LLM 密钥留在服务端，不入日志；浏览器所需 JS Key 单独配置域名限制，JS 安全密钥通过服务端代理方案保护，P2 核对官方接入方式。原始高德数据不写仓库或长期缓存，运行期复用遵守授权，待条款确认。

## 6. 最小工作台与验收

```text
+ 场景 | 当前时间 | 排程版本 | 任务/人员 | 真实/模拟 | 查询状态 +
| 左：任务、人员  | 中：高德地图，按组着色，原/新切换 | 右：事件输入 |
| 状态/锁定/SLA  | 点位、实际候选路线；等时圈独立按钮 | 事件确认/追问 |
| 原排程明细     | 无几何时显式示意，不冒充导航       | 三策略卡/采用 |
+ 下抽屉：冻结前缀、变更清单、时间轴、校验、求解状态与来源证据 +
```

P1 本次验收：六项设计齐全；2 组 5 单回归；锁定超时、篡改时间、静默丢单、非法时间窗等反向测试；直接冻结含完成/服务中/等待/途中/待出发的原排程；4 组 14 与 16 普通单固定种子模拟有向矩阵（依据主文档 §2，另可插入紧急单，插单后总量 15/17），正常紧急插单三策略、锁定冲突、SLA 不可达、人员不可用，预算 1/3/5 秒，逐行输出状态、耗时、校验及指标。测试未要求全部 OPTIMAL；所有有解候选必须独立校验通过，无解/UNKNOWN 如实记录。人员不可用允许显式普通单未分配，不可静默删除。

P0 核心功能在 P2/P3 验收：同一候选驱动地图/明细/指标；锁定与执行前缀不变；事件确认前排程不变、重复事件不重复生效；未知地址追问；地图/API/求解/配额异常有恢复路径；真实路网接入、人工采用、E1至E3 和公网密钥安全另行实测。本次合成压测不能代替真实路网、JS API、DeepSeek、千舆单次验证或最终验收。

本次代码与真实自测结果见 `P1_DELIVERY.md`；原始逐行记录位于 `../spikes/results/`，仅含模拟业务数据。设计中的 Agent 幂等、真实接口适配、页面和正式采用仍是 P2 实施项，不因本次算法自测而视为已实现。

## 修订记录

| 版本 | 日期 | 变更 |
|---|---|---|
| V1.1 | 2026-12-13 | 首版最小设计：契约、硬约束、执行快照、幂等、状态与权重、高德降级、原型和验收口径 |
| V1.2 | 2026-12-13 | 对齐实现：七日输入上限、事件应用步骤、插单规模口径、前缀完整性与结果入口；明确 P2 尚未实现项 |
