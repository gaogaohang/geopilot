# 域策 GeoPilot · Spatial Intelligence Decision Agent

> **洞察空间，推演变化，辅助决策。**
> 2026 高德空间智能开发者大赛「探图者计划」V2（形式 B：使用高德 AI 能力的独立应用）参赛作品。

**域策 GeoPilot** 是一个面向城市现场运维（示范场景：纯自建广州模拟电力现场运维，4 班组 16 工单主示范 / 4 组 14 单备用）的**突发事件动态重调度决策工作台**。它将高德四层真实空间能力与 Google OR-Tools CP-SAT 约束优化及独立校验器深度结合，让调度员在面对突发插单、班组离线或预约变更时，能够**比较、解释并验证**每一个重调度方案，而非盲信大模型生成或单目标全量重排。

---

## 核心能力与高德四层融合清单

| 能力层级 | 接入高德服务 | 核心作用与工程治理 |
| --- | --- | --- |
| **Agent 空间感知** | **高德官方 MCP Server**（Streamable HTTP，实测 15 工具） | 结合 OpenAI 兼容 LLM 严格 JSON 意图抽取，通过 `maps_text_search` / `maps_geo` 获取确定性 GCJ-02 坐标；代码硬阻断模型自造坐标，多候选地点交互确认 |
| **确定性路网成本** | **高德 Web 服务 API**（`/v3/distance`、`/v5/direction/driving`） | 获取真实有向驾车耗时矩阵与最终候选方案使用边道路折线；Key 级共享硬限速 `≤ 2 QPS`、插单增量查边、300s 内存快照，不持久化原始路网数据 |
| **高阶空间分析** | **高德千舆开放平台**（`isochrone` 异步等时圈） | 用户按需点击触发（`transportModeCode=5` 驾车 + `excludeWater=true` 剔除珠江水域），渲染真实路网可达多边形；内置同会话 0 积分去重、并发合并与新查询上限防刷，失败不阻塞主求解 |
| **交互式地图工作台** | **高德 JS API 2.0**（Apple Liquid Glass 光学玻璃界面） | 同屏展示班组驻点、锁定预约（`◆`）、紧急单、真实道路实线 / 冻结历史虚线、千舆可达多边形与地图单击拾点；`AMAP_JS_SECRET` 严格留在服务端 `/_AMapService` 同源代理 |

---

## 实证量化结论（E1–E3 实测汇总，2026-12-14）

完整复现脚本见 [experiments/run_p3_experiments.py](experiments/run_p3_experiments.py)，完整报告见 [docs/P3_EXPERIMENTS.md](docs/P3_EXPERIMENTS.md)：

- **E1（直线估算 vs 高德真实有向路网，广州 23 节点 / 506 有向边）**：
  - 直线估算平均绝对误差 **5.67 分钟（MAPE `36.9%`）**，高德真实路网 **100%（253/253 对）** 存在正反向不对称，**最大去回差 `17.52 分钟`**；
  - 直线估算宣称“12/12 全可行”的方案回放至高德真实路网后，**25.0%（3/12）触发真实紧急 SLA 硬违约**；`AMAP_LIVE` 做到 **0 假可行**（不可达 7.64ms 诚实证明 `INFEASIBLE`），且在可行场景中再省 **`13.7%`（19.33 分钟）**真实驾车耗时。
- **E2（就近技能贪心 vs CP-SAT 约束优化，10 离线 + 4 真实路网场景）**：
  - 较贪心基线，CP-SAT `stability` 离线将原计划扰动率从 `57.6%` 砍半至 **`27.3%`（-52.6%）**、时间偏移降 **`69.2%`**；在广州真实路网上实现 **`0` 换组（-100%）**，且 `cost` 真实车程也优于贪心 **`-2.5%`**；全部 3 个不可行场景 CP-SAT 均严格证明 **`INFEASIBLE`**（贪心仅返回 `UNKNOWN`）。
- **E3（无扰动全量重排 vs 带扰动动态三策略 + 独立校验防篡改）**：
  - 相比无扰动全量重排，广州真实路网下 `cost` 仅增 `+1.6%` 车程即压低 **`34.5%`** 时间偏移，`stability` 实现 **`0` 换组** 与 **`-73.4%`** 偏移；
  - 独立约束校验器对静默丢单、到达时间篡改、锁定单换组、锁定单越界实现 **4/4（100%）拦截**。

---

## 快速启动

### 方式一：本地开发启动（Python 3.12 + Node.js 24）
```bash
# 1. 复制环境变量模板并填入密钥（严禁提交 .env）
cp .env.example .env

# 2. 启动后端（单 worker 保持 Key 级 <= 2 QPS 限速与会话缓存）
uv run --env-file .env uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000 --no-access-log

# 3. 启动前端
cd frontend && npm ci && npm run dev -- --port 5174
```
访问 `http://127.0.0.1:5174/`。

### 方式二：Docker Compose 一键部署
```bash
cp .env.example .env
docker compose up -d --build
```
访问 `http://127.0.0.1:8080/`（详细公网部署、域名白名单与防刷配置见 [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)）。

### 自动化测试与实验复现
```bash
# 后端全量测试（97 项）
pytest -q backend/tests

# 前端全量测试（17 项）与类型/构建检查
cd frontend && npm test && npm run typecheck && npm run build

# 复现 P3 E2/E3 离线实验（无需外部 Key）
python3 experiments/run_p3_experiments.py --mode offline
```

---

## 仓库结构与文档导航

```text
├── backend/                  # FastAPI + OR-Tools CP-SAT + 独立校验 + 高德 Web/MCP/千舆适配器
├── frontend/                 # Vue 3 + TypeScript + 高德 JS API 2.0 光学玻璃工作台
├── scenarios/                # 纯自建广州模拟电力运维场景（4×16 主示范 / 4×14 备用）
├── experiments/              # P3 E1–E3 可复现实验脚本与脱敏汇总结果
├── compose.yaml              # Docker Compose 一键部署编排
└── docs/
    ├── SUBMISSION_PROPOSAL.md   # V2 形式 B 正式参赛技术方案文档（可直接导出 PDF/DOCX）
    ├── DEMO_SCRIPT_5MIN.md      # 5 分钟演示逐字稿与逐帧分镜脚本
    ├── P3_EXPERIMENTS.md        # E1–E3 量化对照实验与可验证性评测报告
    ├── DEPLOYMENT.md            # 本地与公网部署及防刷安全加固指南
    ├── P1_DESIGN.md             # 系统与算法权威设计契约 V1.2
    └── P1/P2_*_DELIVERY.md      # 各阶段独立审查与实测交付记录
```

## 合规与安全边界声明
- 本项目全部业务数据均为**自建虚构广州电力运维模拟数据**，严禁接入真实电网、企业内部系统或客户信息。
- 严禁向 Git 仓库提交 `.env`、API 密钥、个人签字材料或高德接口返回的原始道路矩阵与路径缓存。
- 模拟/示意连线与高德千舆等时圈静态参考边界在前端与接口均保持持续清晰标注。
