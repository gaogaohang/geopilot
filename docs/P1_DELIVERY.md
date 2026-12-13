# P1-01 / P1-02 阶段交付与审核反馈

版本：V1.1

日期：2026-12-13

状态：GPT 已实现并完成自测；等待 AGY 独立代码审核与 Mac 本地复验。未宣布 P1 审核通过，未进入完整前后端开发。

## 任务编号

P1-01：紧凑最小设计。P1-02：锁定预约硬约束、原排程直接冻结、反向测试、4 组目标规模 CP-SAT 多场景/多预算压测。

已先完成设计首版，再修改代码。只修改 `docs/`、`spikes/`；未修改根目录 `GEOPILOT_MASTER.md`、`AGENTS.md`，未执行 git commit/push。工作区原有未跟踪 `agent.md` 未改动，也未用它判断项目阶段。

## 本地环境与依赖版本

- 本次实际执行：Linux aarch64，Python **3.12.14**，`ortools==9.15.6755`。
- 完整平台：`Linux-7.0.14-orbstack-00380-ga7e0a2dc9535-aarch64-with-glibc2.41`。
- 固定种子 `20261213`；CP-SAT 单 worker，预算 1/3/5 秒。未调用任何高德或模型服务，没有配额消耗。
- 仓库 `.venv/bin/python` 指向原 Mac 绝对路径，本环境直接调用返回 `/bin/bash: line 1: .venv/bin/python: No such file or directory`。未修改该环境，未 source 激活脚本；另建 `/tmp/geopilot-p1-py31214` 完成本次自测。Mac ARM64 的复验仍由 AGY 执行，不能把 Linux 测时当成 Mac 测时。
- 原始系统 Python 3.13.5 的 venv 因 `ensurepip is not available` 创建失败；改用安装至 `/tmp` 的 uv 建立隔离 Python 3.12.14 环境，无仓库依赖变更。

## 变更文件清单

| 文件 | 内容 |
|---|---|
| `docs/P1_DESIGN.md` V1.2 | 六项设计；latest_arrival 固定为到达时刻，等待/锁定/前缀语义，事件幂等、单位化权重、地图降级、原型与验收 |
| `docs/P1_DELIVERY.md` V1.1 | 本报告、真实数据摘要、AGY 审核入口 |
| `docs/agent.md` | 设计目录当前状态与交接 |
| `spikes/p0_solver_spike.py` | 修改：求解器与独立校验器同时约束 locked 到达；输入校验；UNKNOWN 不冒充无解；有解校验门禁；固定种子/单 worker；P0 main 直接冻结原计划 |
| `spikes/p1_snapshot.py` | 新增：执行状态、完成/途中/等待/服务中冻结、原停靠点直接复制、人员承诺结束后不可用、前缀完整性与起点拼接检查 |
| `spikes/p1_benchmark.py` | 新增：固定种子合成有向矩阵、提供的原执行排程、四事件/三策略/三预算、原始指标与路线、目标值复算、结果 JSON |
| `spikes/test_p1_solver.py` | 新增：30 项回归与反向测试，包括真实触发 UNKNOWN |
| `spikes/agent.md` | Spike 入口、验证状态、环境与后续工作 |
| `spikes/results/p1_benchmark.json` | 最终 72 行完整结果；每行状态、预算、耗时、校验、指标、路线、未分配、目标/下界、来源证据及模拟矩阵摘要 |
| `spikes/results/p1_benchmark.log` | 最终 72 次压测的原始脱敏 stdout |
| `spikes/results/p1_tests.log` | 最终 30 项测试原始输出 |
| `spikes/results/p0_regression.log` | 最新 2 组 5 单回归原始输出 |

`spikes/p0_amap_probe.py` 未改。本次没有真实路网原始数据、密钥或个人材料入库；结果文件仅含自建模拟任务、秒数和非敏感环境信息。

## 实际执行命令（脱敏）

在仓库根目录实际执行的最终自测命令：

```bash
/tmp/geopilot-p1-py31214/bin/python -m unittest discover -s spikes -p 'test_p1_*.py' -v > spikes/results/p1_tests.log 2>&1
/tmp/geopilot-p1-py31214/bin/python spikes/p0_solver_spike.py > spikes/results/p0_regression.log 2>&1
/tmp/geopilot-p1-py31214/bin/python spikes/p1_benchmark.py --sizes 14 16 --budgets 1 3 5 --output spikes/results/p1_benchmark.json > spikes/results/p1_benchmark.log 2>&1
/tmp/geopilot-p1-py31214/bin/python -m compileall -q spikes
git diff --check
git diff --name-only -- GEOPILOT_MASTER.md AGENTS.md
```

后三条无报错输出；根规范 diff 为空。AGY 在 Mac 上使用原环境复验，建议输出到 `/tmp`，不覆盖这次 Linux 证据：

```bash
.venv/bin/python -m unittest discover -s spikes -p 'test_p1_*.py' -v
.venv/bin/python spikes/p0_solver_spike.py
.venv/bin/python spikes/p1_benchmark.py --sizes 14 16 --budgets 1 3 5 --output /tmp/p1_benchmark_mac.json
```

## 返回结果或测试输出（脱敏）

原始输出节选：

```text
Ran 30 tests in 5.335s
OK
ALL P0-04 CHECKS PASSED.
SUMMARY {"OPTIMAL": 20, "FEASIBLE": 16, "INFEASIBLE": 36}; rows=72; output=spikes/results/p1_benchmark.json
```

### 规模、数据与场景口径

依据主文档 §2，原排程 **14/16 个普通工单，另含可插入紧急单**；因此插单场景总量为 **15/17**，其他场景总量为 14/16。每个规模 4 事件 × 3 策略 × 3 预算 = 36 次，共 72 次。初轮曾按插单后总量 14/16 自测，随后对齐主文档后完整重跑；交付文件只保留最终结果。

矩阵为固定种子的随机有向耗时，经最短路径闭包后仍有方向不对称；不是 GCJ-02 实测道路，未模拟距离。各策略共用完全相同的矩阵、原排程和事件快照，矩阵 SHA-256：`a76755df4fd85de5fd616329f693c015fb0023cf949f769e167d97c5fbe2c00a`。

原执行排程由 fixture 直接提供并独立校验，不在事件时刻求解基线；沿用 CandidatePlan 容器的 FEASIBLE 只是导入标识，strategy 明确为 `provided_original_not_solved`，不冒充 CP-SAT 实测。结果文件内的 solver_status 均来自事件后实际 CP-SAT 调用。

事件发生于 08:10，冻结 W1–W4 的当前承诺，不再进入可调整集合。16 原单插单后为 13 个待排单，另有 4 个冻结单；14 原单插单后为 11 个待排单，另有 4 个冻结单。**本次测的是执行中的剩余问题，不是所有原单均未执行的全量初始排程压测。**

四类场景：

1. `emergency_insert`：新增 LV 紧急单，08:10 发生、09:10 最晚到达。
2. `locked_conflict`：压测副本将 W5 的最晚到达收紧至 08:11 以构造预约冲突，原组 T1 不变；已承诺任务结束后最早到达下界为 08:47，冲突时不解锁、不丢单。这是测试输入变更，不增加首版自然语言事件类型。
3. `sla_unreachable`：紧急单最晚 08:11 到达，当前承诺与模拟路网最短路径下界为 08:47。仅为模拟条件下的不可达证据。
4. `personnel_unavailable`：T4 在当前已承诺任务结束后不可用；目录保留该组，剩余可用窗口归零，其他组可接普通单，不允许中断当前任务。

### 求解状态与耗时汇总

每行含全部四事件和三策略，共 12 次。O=OPTIMAL，F=FEASIBLE，I=INFEASIBLE；本轮常规预算没有 UNKNOWN。求解器 wall time 不等于端到端时间，时间预算不是严格抢占截止，可能有毫秒级超出。

| 原普通单 | 预算 | O / F / I / UNKNOWN | 求解耗时范围 ms | 最大含建模及校验耗时 ms |
|---:|---:|---:|---:|---:|
| 14 | 1s | 3 / 3 / 6 / 0 | 0.10–1001.88 | 1004.95 |
| 14 | 3s | 6 / 0 / 6 / 0 | 0.10–2606.57 | 2609.37 |
| 14 | 5s | 6 / 0 / 6 / 0 | 0.10–2630.41 | 2633.07 |
| 16 | 1s | 1 / 5 / 6 / 0 | 0.12–1000.20 | 1004.94 |
| 16 | 3s | 1 / 5 / 6 / 0 | 0.12–3011.64 | 3015.53 |
| 16 | 5s | 3 / 3 / 6 / 0 | 0.13–5000.52 | 5004.51 |

36 个有解候选全部独立校验 PASS、前缀拼接 PASS、硬违规 0；36 个无解结果均为 INFEASIBLE，校验与指标为 N/A/null，不把空路线当作零违规方案。每个有解候选都以独立秒级指标复算目标函数，并与求解器 objective_value 一致。所有本轮有解候选均未丢单；显式普通单未分配路径另由回归测试覆盖。

### 16 原单、5 秒预算三策略对比

行驶、迟到和偏移仅统计剩余部分，不含共同冻结前缀与返程。原可调整单分母均为 12，紧急单不计入扰动基线。

| 事件 | 策略 | 状态 | 求解 ms | 行驶 min | 紧急响应 min | 普通迟到数 / min | 未分配 | 换组数 | 绝对偏移 min | 扰动率 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 插单 | response | OPTIMAL | 3887.83 | 81 | 39 | 0 / 0 | 0 | 2 | 69 | 0.417 |
| 插单 | stability | OPTIMAL | 270.52 | 83 | 40 | 0 / 0 | 0 | 0 | 69 | 0.250 |
| 插单 | cost | FEASIBLE | 5000.28 | 61 | 40 | 1 / 2 | 0 | 5 | 190 | 0.750 |
| 人员不可用 | response | FEASIBLE | 5000.52 | 70 | — | 0 / 0 | 0 | 4 | 137 | 0.417 |
| 人员不可用 | stability | OPTIMAL | 4313.31 | 71 | — | 1 / 3 | 0 | 3 | 138 | 0.417 |
| 人员不可用 | cost | FEASIBLE | 5000.41 | 60 | — | 0 / 0 | 0 | 8 | 253 | 0.833 |

权重是软加权而非字典序，不承诺响应策略一定最快、稳定策略零扰动。以上 FEASIBLE 行只代表预算内找到的解，不能标为最优；不同策略的目标值也不能横向当成统一优劣分数。

### 反向测试与 P0 回归

30 项测试覆盖：锁定预约超时（求解器无解 + 时间递推完全正确但超预约期限的方案被独立拦截）、篡改 arrival、静默丢单、锁定改派/丢单、非法时间窗/owner/耗时/缺边/重复 ID、未知未分配 ID、技能冲突、预算非法；完成/途中/等待/服务中/尚未出发与秒级边界、禁止快照重新求解、原记录不变、原未分配保留、前缀改写与拼接、人员不可用、目标函数复算。

`test_unknown_is_not_infeasible_or_valid_empty_plan` 用实际 `1e-9` 秒预算触发 UNKNOWN，验证未证明无解、feasible=False、validation_passed=None，独立校验不得把它当可行空方案。不是伪造 solver_status；该极小预算只验证状态处理，不属于 1/3/5 秒性能统计。

P0 最新基础排程 OPTIMAL，3.74ms；事件后从原排程直接冻结 W1/W3，三策略均合法。该小场景三策略恰好相同：紧急响应 24min、剩余行驶 49min、普通迟到 0、未分配 0。原先通过人为重设 T2 起点/预约窗制造的取舍已删除，不沿用旧数字。

## 已验证的假设

- locked 待执行预约的归属、必分配与最晚到达均成为求解和独立校验的硬约束，不依赖目标权重。
- 在约定的模拟执行记录下，完成/已承诺前缀不变；原可调整停靠记录直接保留为基线，没有快照重求解或瞬移。
- 在本次两组固定规模与四类事件中，1/3/5 秒预算均找到合法解或证明预设硬冲突；全部有解候选经独立验证。16 原单部分场景 5 秒仍未证明最优。
- UNKNOWN 与 INFEASIBLE 分开处理；独立校验拒绝无解状态、篡改与静默丢单。

## 未验证的假设 / 遗留问题

- 仅单种子、单次预算运行、固定合成原排程与静态矩阵，不能推断 p95、真实路网表现、全量初始排程性能或最佳权重；预算截断下不同硬件的可行解/最优状态可能不同。
- Snapshot Spike 只接受已校验、精确时间递推的完整原排程及一致执行记录；真实现场的计划偏差、GPS 当前位置、迟到回填、交通随时间变化、多次事件持续执行需 P2 增加真实执行适配与版本管理。本次不支持直接把上次剩余快照冒充完整原排程，也不支持途中改道、现场中断。
- Agent 解析/追问/幂等/人工采用、持久化与版本 CAS、真实 Web 共享限速适配器、前端和公网安全仅完成设计，未实现或实测。三策略顺序各跑 5 秒可接近 15 秒，另有路网延迟，不能宣称交互端到端 5 秒内。
- JS API、DeepSeek、控制台扣费、千舆 isochrone 单次实测仍未关闭；本次不代替这些 P0 有条件关卡。

## 需要 AGY 审核或负责人决策的事项

1. 按上述 Mac 命令独立复验，并重点审核前缀边界、锁定预约硬上限、UNKNOWN、未分配/扰动口径、目标值及下界；差异需区分硬约束失败和预算导致的解质量变化。
2. 确认保守承诺语义：途中/等待当前单也冻结至服务完成；人员不可用从当前承诺结束后生效。若业务要求立即中断，不能用本版直接处理。
3. 确认 P2 首次交互预算（建议先 1 秒/策略，允许显式延长到 3/5 秒，接受经验证 FEASIBLE）；14 单保留备用，16 单主规模须再经真实矩阵和 Mac 测时确认。
4. 主文档 §5 仍写“新节点双向 2 次请求”；一般新节点至 N 个终点不能靠一次多终点 distance 查询完成。设计已按 N 次加反向批量描述，请 AGY 核对后修订主文档，不由 GPT 越权修改。
5. 审核通过后由 AGY 回写阶段状态、统一 Git 提交；不要将已有旧根目录 `agent.md` 误作本次交付或当前规范。

## 修订记录

| 版本 | 日期 | 变更 |
|---|---|---|
| V1.1 | 2026-12-13 | 完成 P1 设计/实现、自测和最终 72 项压测，记录真实结果、环境限制与 AGY 审核事项 |
