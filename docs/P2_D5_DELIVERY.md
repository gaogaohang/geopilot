# P2 D5 + 交互体验升级包 交付与验收记录

> 阶段：`P2 D5（自然语言严格 JSON 抽取 + 高德官方 MCP 空间定位 + 交互体验升级）`
> 日期：2026-12-14（北京时间）
> 实施与验收：经负责人明确授权由 AGY 直接落地实现、全量测试、真实联调并经负责人浏览器验收通过。

---

## 1. 本阶段核心交付内容

### 1.1 广州场景名称与地址升级、合规标注去重
- 更新 `scenarios/generate.py`，重新生成 `scenarios/gz_power_4x16.json` 与 `scenarios/gz_power_4x14.json`：
  - 班组名升级为虚构广州片区电力班组：`天河一班`、`珠江二班`、`海珠三班`、`琶洲四班`，并补齐驻点 `address`。
  - 16/14 个工单补齐虚构广州片区任务名称与具体街道/建筑 `address` 字段。
  - `backend/app/domain/models.py`、`backend/app/optimizer/engine.py`、`backend/app/services/dispatch.py` 与前端 `frontend/src/types.ts` 全链路透传 `address`。
- **合规去重**：移除页面顶部状态胶囊、侧边栏、班组/工单名称上的冗余“模拟”前缀；全界面仅在**右下角地图图例**保留一处持续可见的 `模拟业务数据 · 示意连线/真实道路`（底部时间轴 provenance 与 API `data_mode: "SIMULATED"` 完整保留）。

### 1.2 地图选点与工单/班组详情卡可操作可编辑
- **地图点击拾点**：
  - `frontend/src/components/MapPanel.vue` 新增 `pickingMode` 与 `pickedPoint` 临时脉冲针，开启「地图选点」后点击广州地图任意位置回填 GCJ-02 经纬度与地点说明，按 `ESC` 退出。
- **工单详情卡在线编辑与重排推演（`ORDER_UPDATE`）**：
  - `backend/app/domain/events.py` & `backend/app/services/dispatch.py` 新增 `OrderUpdate` 事件类型：支持修改待执行工单的 `locked`、`locked_team_id`、`latest_arrival`、`service_seconds`。
  - 严格守卫：`ORDER_NOT_FOUND` (404)、已冻结工单拒绝 `ORDER_FROZEN` (422)、非法时间窗/缺少锁定班组/技能不匹配 `INVALID_ORDER_UPDATE` (422)；推演仅预览，未人工确认 `adopt()` 前绝不修改正式排程。
  - `frontend/src/App.vue` 右侧 `.inspector-float` 详情卡展示具体地点，并提供在线编辑控件与 **「按修改重排推演」** 按钮。
- **班组详情卡一键联动**：
  - 点击任意班组可在详情卡一键触发 **「设为临时不可用并推演」**（自动切换 `突发推演` 并提交 `TEAM_UNAVAILABLE`）。
  - `突发推演` 分段标签增加柔和深钴蓝引导点，降低首屏发现门槛。

### 1.3 自然语言严格 JSON 抽取 + 高德官方 MCP 空间定位
- 新增 `backend/app/agent/parser.py` 与 `POST /api/scenarios/{scenario_id}/parse-event`（`backend/app/api/dispatch.py`）：
  - **职责严格分离**：通过 OpenAI 兼容接口（读取 `.env` 中 `LLM_BASE_URL`、`LLM_API_KEY`、`LLM_MODEL`）提取结构化事件意图；**硬性拦截并剥离模型返回中任何自造坐标/路径字段**（`provenance.llm_fabricated_coords_blocked`）。
  - **确定性空间定位**：复用高德 Key 级 `≤ 2 QPS` 限速器（`KeyLimiter`），通过高德官方 MCP Server（Streamable HTTP JSON-RPC 2.0）调用 `maps_text_search`（兜底 `maps_geo`）获取广州 GCJ-02 坐标并校验广州经纬度边界。
  - **歧义与缺失反问**：多地点候选不替用户盲选（返回 `location_candidates` 供点击确认），缺失字段返回 `missing_fields` 与清晰中文 `questions`；未配置 LLM 时安全降级 `503 LLM_NOT_CONFIGURED`，不阻塞结构化表单或地图选点。

---

## 2. 验证命令与实测结果（macOS ARM64 本机）

### 2.1 自动化测试与构建
1. 后端全量测试：
   - 命令：`/tmp/geopilot-d1/bin/python -m pytest -q backend/tests`
   - 结果：**89 passed in 10.26s**（含 `backend/tests/test_agent_and_edit.py` 新增 5 项：MCP 定位+阻断模型编造坐标、多候选地点+缺失反问、中文班组名映射、未配置 LLM 503 降级、`ORDER_UPDATE` 推演/采用与冻结单拒绝）。
2. 前端单元测试：
   - 命令：`cd frontend && npm test`
   - 结果：**16 passed（2 test files）**（覆盖自然语言多候选点选、模型坐标拦截提示、地图选点、详情卡改单推演、班组一键推演及 D1/D2-D4 回归）。
3. 前端类型检查与生产构建：
   - 命令：`cd frontend && npm run typecheck && npm run build`
   - 结果：`vue-tsc --noEmit` 0 错误，`vite build` 生产产物构建通过。

### 2.2 真实 LLM + 高德官方 MCP 端到端联调实测（脱敏）
通过前端开发代理 `http://127.0.0.1:5174/api/scenarios/gz_power_4x16/parse-event` 实测 3 组真实请求（均返回 `HTTP 200`）：
1. **完整紧急插单**（“珠江新城花城汇南区配电房突发跳闸，35分钟内必须到达，需要高压技能，预计抢修20分钟”）：耗时 **3,987ms**，`READY_TO_CONFIRM`，高德 MCP 定位 `天河区 · 珠江新城花城汇南区配电房` (`113.31994, 23.1244`, GCJ-02)，`spatial_tool: AMAP_MCP`，`llm_fabricated_coords_blocked: false`。
2. **班组不可用**（“天河一班抢修车辆突发故障，当前任务完成后暂时不可用”）：耗时 **1,610ms**，`READY_TO_CONFIRM`，自动映射 `team_id: T1`，`spatial_tool: NONE`（不浪费高德配额）。
3. **模糊地点与缺失 SLA**（“广州塔附近低压线路冒烟”）：耗时 **5,556ms**，`NEEDS_CLARIFICATION`，高德 MCP 返回 2 个广州候选点，`draft.location: null`，自动生成 2 条反问（点选精确候选点 + 补充 SLA）。
4. **`ORDER_UPDATE` 推演冒烟**：修改 `W8` 服务时长推演返回 `HTTP 200`，3 策略全部 `OPTIMAL` 且独立校验 `True`。

---

## 3. 遗留与下一阶段入口（P2 D6）

- **D6 待关闭项**：
  1. 高德千舆 `isochrone`（等时圈）扣费/积分规则复核、单次异步实测，以及前端「按需查询等时圈」非阻塞按钮与多边形渲染接入（同会话参数去重，失败仅提示不阻塞主求解）。
  2. 记录一次完整的 `AMAP_LIVE` 真实路网算路与高德控制台配额扣减核对数据，为 P3 实验与答辩材料收口做准备。
