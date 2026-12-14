# P2 D6（高德千舆等时圈 + `AMAP_LIVE` 真实路网终验）交付与验收记录

> 阶段：`P2 D6（高德千舆 isochrone 非阻塞按需增强 + AMAP_LIVE 真实路网闭环终验）`
> 日期：2026-12-14（北京时间）
> 里程碑状态：**P2 端到端 MVP 全线收口，正式进入 P3（对比实验报告 + 演示脚本/录屏 + 参赛材料打包）**。

---

## 1. 高德千舆 `isochrone`（等时圈）交付内容

### 1.1 官方接口核实与单次真实探测（250 积分）
- **提交任务**：`POST https://aicloud.amap.com/rest/api/qianyu/task/submit/isochrone`（Header `key: <QIANYU_API_KEY>`，250 积分 / 成功任务，支持顶层幂等 `requestId`）
- **状态轮询**：`GET https://aicloud.amap.com/rest/api/qianyu/task/status`（0 积分；`status`: `0` 排队、`1` 运行、`2` 完成、`3` 失败）
- **结果获取**：`GET https://aicloud.amap.com/rest/api/qianyu/task/result`（0 积分；`data.result.polygon` 为 `lnglat_semicolon` 格式）
- **单次真实探测结果（广州 `天河一班驻点` `113.32452,23.13221`，15 分钟驾车 `transportModeCode=5`，`calculateMethod=2`，`smooth=true`，`excludeWater=true` 剔除珠江水域）**：
  - 提交与 4 次轮询总耗时 **5,971ms**（服务端 `executionTime = 4.7s`），返回 **1 环 / 981 顶点** 广州真实驾车路网可达多边形。
  - 原始高德多边形数据仅存会话内存，不写入磁盘或提交 Git。

### 1.2 工程实现
- **后端**：新增 [qianyu.py](file:///Users/gaohang/work/GeoPilot_高德比赛/backend/app/spatial/qianyu.py)，更新 [settings.py](file:///Users/gaohang/work/GeoPilot_高德比赛/backend/app/services/settings.py)、[.env.example](file:///Users/gaohang/work/GeoPilot_高德比赛/.env.example)、[events.py](file:///Users/gaohang/work/GeoPilot_高德比赛/backend/app/domain/events.py)、[dispatch.py](file:///Users/gaohang/work/GeoPilot_高德比赛/backend/app/api/dispatch.py)、[main.py](file:///Users/gaohang/work/GeoPilot_高德比赛/backend/app/main.py)：
  - 提供 `POST /api/scenarios/{scenario_id}/isochrone`（完全独立于主求解状态，不阻塞 `simulate` / `adopt` / `reset`）。
  - **同会话参数指纹去重（0 积分复用）** + **并发请求合并**（防双击重复扣 250 积分）；失败结果不入缓存，支持用户显式重试。
  - **空间覆盖证据计算**：射线法实时统计等时圈覆盖的工单数与当前突发点是否在圈内，并强制附带边界声明（不单独作为全局排程有解/无解证明）。
  - 异常安全降级：`QIANYU_NOT_CONFIGURED` (503)、`QIANYU_QUOTA` (429)、`QIANYU_TIMEOUT` (504)、`QIANYU_TASK_FAILED` (502)、`QIANYU_UNAVAILABLE` (502)，绝不泄露密钥或上游 URL。
- **前端**：更新 [dispatch.ts](file:///Users/gaohang/work/GeoPilot_高德比赛/frontend/src/dispatch.ts)、[DispatchPanel.vue](file:///Users/gaohang/work/GeoPilot_高德比赛/frontend/src/components/DispatchPanel.vue)、[MapPanel.vue](file:///Users/gaohang/work/GeoPilot_高德比赛/frontend/src/components/MapPanel.vue)、[App.vue](file:///Users/gaohang/work/GeoPilot_高德比赛/frontend/src/App.vue)：
  - 点亮「千舆等时圈（按需 · 非阻塞）」面板：支持选择 4 个班组驻点或当前突发点位、10/15/20/30 分钟驾车时长、一键查询与清除图层。
  - 在高德 JS API 2.0 地图上叠加半透明深钴蓝 `AMap.Polygon`（`zIndex: 45`，位于路径与点位下方不遮挡），右下角图例同步显示 `千舆 XX分圈`，面板展示 `250 积分新算 / 0 积分复用` 标签、覆盖工单数、突发点圈内外状态与边界声明。

---

## 2. `AMAP_LIVE` 广州 4 组 16 单真实路网全链路终验（脱敏实测）

通过前端代理 `http://127.0.0.1:5174/api/scenarios/gz_power_4x16/simulate` 在广州早高峰真实路网下完成 2 组端到端实测（严格遵守 Key 级 `≤ 2 QPS` 限速，无原始路网落盘）：

### 2.1 紧 SLA 真实不可达验证（35 分钟，要求 08:45 到场）
- 端到端总耗时：**12,261ms**（含 4 组 16 单 + 紧急单真实有向 `/v3/distance` 矩阵拉取）。
- 结果：三策略（`response` / `stability` / `cost`）全部在 **0.34–7.64ms** 内诚实返回 `INFEASIBLE`（`live_segments=0`，零假路线、零偷偷放宽硬约束）。
- 诊断证据：广州实时早高峰路况下，最快具备 `HV` 技能的班组直达下界为 **`08:55:22`**，明确超过 `08:45` 硬期限。

### 2.2 可行 SLA 真实路网三策略取舍与路径几何验证（60 分钟，复用 300s 内存矩阵缓存）
- 端到端总耗时：**17,664ms**（含三策略 CP-SAT 求解与使用边 `/v5/direction/driving` 真实道路折线拉取）。
- 结果：三策略全部证明 **`OPTIMAL`**，独立校验 `validation_passed=True`、前后缀拼接校验 `composed_validation_passed=True`，`hard_violations=0`，`normal_late_count=0`，`unassigned_count=0`：

| 策略 | 求解状态 | 求解耗时 | 紧急响应 | 剩余车程 | 时间总偏移 | 换组数 | 真实道路段 / 顶点数 | 冻结历史虚线段 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **响应优先 (`response`)** | `OPTIMAL` | 1,252 ms | 45.7 min | 160.2 min | **169.9 min** | 1 单 | 13 段 / 1,159 点 | 4 段 |
| **稳定优先 (`stability`)** | `OPTIMAL` | 237 ms | 45.7 min | 159.8 min | 188.9 min | **0 单** | 13 段 / 1,167 点 | 4 段 |
| **成本优先 (`cost`)** | `OPTIMAL` | 217 ms | 45.7 min | **137.9 min (-13.9%)** | 345.0 min | 1 单 | 13 段 / 1,078 点 | 4 段 |

---

## 3. 自动化测试与构建验证（macOS ARM64）

1. 后端全量测试：`/tmp/geopilot-d1/bin/python -m pytest -q backend/tests` → **94 passed in 12.43s**（含新增 `backend/tests/test_qianyu.py` 5 项：异步轮询/多边形解析/覆盖判定、同会话 0 积分去重、并发提交合并、配额/任务失败不缓存且不阻塞主求解、未配置 503 降级）。
2. 前端全量测试：`cd frontend && npm test` → **17 passed（2 test files）**（含新增千舆等时圈查询、地图 `AMap.Polygon` 渲染与清除集成测试）。
3. 前端类型检查与生产构建：`cd frontend && npm run typecheck && npm run build` → **0 errors，280ms 构建通过**。

---

## 4. 下一步（进入 P3 评测与参赛交付）

1. **P3-01（对照实验与量化报告）**：执行并沉淀 `E1`（直线/合成估算 vs 高德有向真实路网）、`E2`（贪心基线 vs CP-SAT 三策略多轮突发事件对照）、`E3`（高压边界/不可行诚实性/校验器拦截压测），形成 `docs/P3_EXPERIMENTS.md` 与可复现脚本。
2. **P3-02（公网部署与 5 分钟演示材料）**：完成线上安全部署（或稳定演示环境）+ 5 分钟演示脚本/分镜 + ≥800 字正式参赛方案文档，冲刺 2026-12-26 提前交付。
