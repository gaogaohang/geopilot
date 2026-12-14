# P2 D2–D4 核心闭环交付与审核反馈

版本：V1.1

日期：2026-12-13

## 任务编号

P2 D2–D4：高德 Web 空间适配器、正式优化/快照/独立校验/贪心引擎、动态推演与人工采用 API、V2 玻璃工作台业务接入。

本轮实现与自测完成，等待 AGY 独立审核、Mac 复跑和真实 Web 路网联调。D1 已验收；本报告不把 D1 底图验收当成 D2–D4 路网验收。未修改根 `GEOPILOT_MASTER.md`、`AGENTS.md`、`.env`、`.venv/`，未执行 Git commit/push，未调用子 Agent。

## 本地环境与依赖版本

- 当前执行环境：Linux aarch64，Python 3.12.14，隔离解释器 `/tmp/geopilot-p1-py31214/bin/python`；没有使用或修复仓库中迁移自 Mac 的 `.venv/`。
- FastAPI 0.168.0、Pydantic 2.14.4、OR-Tools 9.15.6755、httpx 0.29.0、Uvicorn 0.56.0、pytest 9.2.0。
- Node.js 24.22.3、npm 11.19.1；沿用锁定依赖 Vue 3.5.47、Vite 7.3.8、Vitest 4.1.12、TypeScript 5.9.3。
- 正式 CP-SAT 默认 4 workers、每策略 2 秒；可配 1–32 workers、交互预算可显式选 1/2/3/5 秒。目标规模回归使用 1 worker、1 秒，并非多轮性能基准。

## 变更文件清单

| 文件 | 内容 |
|---|---|
| `backend/app/spatial/amap.py` | Key 共享串行限速、重试/配额、v3 有向矩阵与增量边、v5 使用边几何、内存快照 |
| `backend/app/optimizer/engine.py` | 从 P1 迁入 CP-SAT 和独立校验；窗口诊断、弧剪枝、多核、显式出发/成本记录 |
| `backend/app/optimizer/snapshot.py` | 原执行排程直接冻结、当前承诺保持、空闲间隙及前后缀拼接校验 |
| `backend/app/optimizer/greedy.py` | 最近可行且技能/owner 匹配的贪心基线；失败不证明无解 |
| `backend/app/domain/events.py`、`backend/app/domain/models.py` | 结构化事件与严格契约、创建时刻和停靠出发/成本/来源字段 |
| `backend/app/services/dispatch.py` | 会话状态、simulate/adopt/reset、任务幂等、CAS、决策日志、缓存 |
| `backend/app/services/settings.py`、`backend/app/main.py` | 服务端 Web Key、workers/TTL 配置、生命周期与脱敏异常 |
| `backend/app/api/dispatch.py`、`backend/app/api/routes.py` | 三个 POST 接口、健康阶段标识 |
| `backend/requirements.txt`、`backend/pytest.ini` | 固定 ortools 依赖；根目录/后端目录测试导入配置 |
| `backend/tests/test_dispatch.py`、`backend/tests/test_optimizer.py` | 空间、API 并发/CAS、三补丁及正式引擎负例测试 |
| `backend/tests/http_smoke.py` | 可复跑的真实本地 HTTP/Vite 代理闭环脚本，不调用高德 |
| `frontend/src/components/DispatchPanel.vue`、`frontend/src/dispatch.ts` | 原左岛内结构化表单、三策略、两步人工采用、重置与协议 |
| `frontend/src/App.vue`、`frontend/src/components/MapPanel.vue`、`frontend/src/types.ts` | 点位/路线/来源切换、冻结与变更抽屉、出发锚点 |
| `frontend/src/dispatch.test.ts` | 新增 6 项交互/地图/布局测试；原 `frontend/src/d1.test.ts` 不改 |
| `backend/README.md`、`frontend/README.md` | V1.2，启动、API、配置与限制 |
| `backend/agent.md`、`frontend/agent.md`、`scenarios/agent.md`、`docs/agent.md` | 交接状态与入口同步 |

证据：`backend/tests/results/d2_d4_pytest.log`、`backend/tests/results/d2_d4_http_smoke.log`，以及 `frontend/test-results/d2_d4_{vitest,typecheck,build,audit}.log`。日志没有真实密钥或原始高德返回。两套场景 JSON、`spikes/`、前端 tokens/global 样式与 lockfile 均未改；预置事件在表单中生成，不伪装为原始材料。

## 实际执行命令（脱敏）

以下均已在本轮实际执行；解释器路径属于当前 Linux 临时环境：

```bash
# 当前平台重装原有 lockfile 的依赖，以解决 Mac 共享 node_modules 的平台差异
cd frontend && npm ci --no-fund --no-audit

# 回到根目录；后端也在 cd backend 后执行过同一测试集
/tmp/geopilot-p1-py31214/bin/python -m pytest -q backend/tests
/tmp/geopilot-p1-py31214/bin/python -m compileall -q backend/app backend/tests

cd frontend
npm test
npm run typecheck
npm run build
npm audit --audit-level=moderate
```

真实 HTTP 冒烟时另起两个本地进程，显式清空地图 Key，不读取 `.env`：

```bash
env AMAP_WEB_KEY= AMAP_JS_KEY= AMAP_JS_SECRET= GEOPILOT_SOLVER_WORKERS=1 \
  /tmp/geopilot-p1-py31214/bin/python -m uvicorn app.main:app --app-dir backend \
  --host 127.0.0.1 --port 8000 --no-access-log
node frontend/node_modules/vite/bin/vite.js --config frontend/vite.config.ts \
  --host 127.0.0.1 --port 5173 frontend
/tmp/geopilot-p1-py31214/bin/python backend/tests/http_smoke.py
```

以上服务在脚本结束后已停止。另实际执行 `git diff --check` 及受保护文件差异检查，没有修改受保护文件。未执行读取真实 Key、真实高德 Web 请求或公网发布。

## 返回结果或测试输出（脱敏）

| 检查 | 结果 |
|---|---|
| 后端 pytest | **84 PASS**（原 D1 37 + 新增 47），最终证据运行 9.62 秒 |
| 前端 Vitest | **15 PASS**（原 D1 9 + 新增 6） |
| vue-tsc | PASS |
| Vite build | PASS |
| npm audit | 0 vulnerabilities |
| Python compileall | PASS |
| 真实 HTTP/Vite 代理 | 14 次请求：13 次 200 + 1 次预期 409，闭环 PASS |

保留一条原有依赖警告，不是测试失败，本轮未扩展依赖迁移：

```text
StarletteDeprecationWarning: Using `httpx` with `starlette.testclient` is deprecated; install `httpx2` instead.
```

过程中的两处环境问题已处理：共享 Mac node_modules 缺 Linux Rollup 可选包，当前平台 `npm ci` 后通过；曾从根目录运行 pytest 遇到 `ModuleNotFoundError: No module named 'app'`，新增 `backend/pytest.ini` 后根目录与后端目录均通过。没有掩盖失败记录或修改测试断言放宽约束。

HTTP 冒烟实际检查：三策略独立/拼接通过；重复 simulate 不变；采用 v2 及精确重试；另一旧版本候选返回 `409 VERSION_CONFLICT`；第二事件采用 v3；第三事件再次直接冻结并如实报告锁定冲突；reset 到 v4；原场景 GET 内容不变。未触碰真实路网。

## 已验证的假设

### 空间适配

- 两个同 Key 适配器并发，含一次 503 后重试，真实单调时钟记录三次实际 HTTP 起始间隔均 ≥0.5 秒；每次重试也经过共享门。其余矩阵测试使用 fake clock，不耗实际配额。
- 超时最多重试 2 次；9 类配额码明确报错、不重试。错误/日志不透出测试中的密钥或上游信息。
- 旧→新批量、新→PENDING 各终点增量查询；缺边不写零；实际使用边查询几何并缓存。缺 Key、缺边、缺 polyline 明确失败，不静默模拟。
- 未采用预览也可复用会话 LIVE 成本缓存，但正式版本/订单不变；第二新事件仅补 N+1 次距离请求；强制超过 300 秒后重新获取所需基础矩阵。原始响应不落盘。

### 求解与快照三补丁

- 锁定组剩余服务窗口不足可明确诊断，不把“班组不可用”误写成缺技能。
- 技能/owner/窗口/硬截止不可能弧被剪枝；非度量矩阵中有效间接路径仍保留。1/4 workers 均测试；真实极短预算产生 UNKNOWN，不冒称无解。
- 停靠显式记录出发锚点；事件边界后的空闲、行驶、等待/服务仍能直接冻结。连续两次采用后，第三次事件再冻结通过；不重解原基线、不改冻结记录。
- 校验器拦截时间、owner、重复、锁定丢单、未知 ID、静默丢单和成本篡改；普通单无法分配时显式列出。
- 贪心可行方案走同一独立校验；启发式失败返回 UNKNOWN。

### API 与前端

- 并发重复三次 simulate 只执行三次策略求解，不执行九次；同键异参冲突，失败任务可原参数重试。
- 并发竞争采用只有一次成功，另一请求 VERSION_CONFLICT；精确重试幂等；重置保持版本单调。
- 4×14、4×16 两套场景 × 三预置事件 × 三策略，共 18 个候选回归：锁定冲突均 INFEASIBLE；其他有解候选通过独立/拼接校验、覆盖检查、目标值按独立指标重算相等。这是固定样例回归，不是 p95 或性能提升实证。
- 前端表单、三策略切换、真实状态/空指标、二次确认采用、新版本下一事件、错误重试和重置通过 stub 测试；模拟虚线/真实实线、紧急点位、无解清线、单左岛/紧凑抽屉有断言。
- 未修改 `frontend/src/styles/tokens.css`、原全局样式与 D1 测试；新交互使用既有 glass 类和品牌变量。视觉最终效果仍需 Mac 浏览器确认。

## 未验证的假设 / 遗留问题

- 本轮没有真实高德 Web 成本、路径、配额扣减或 Mac 浏览器实测；mock 不能证明服务账号权限、计费、道路结果质量或真实网络耗时。
- 限速器只覆盖单进程、同一事件循环。同 Key 不得用于多个 Uvicorn 进程/副本；CP-SAT 4 workers 是求解线程，不是服务进程数。公网入口、资源防刷与多机限速尚未交付。
- 所有会话/事件/决策/几何仅存服务内存，重启丢失；64 会话、每会话 128 事件为本地演示上限。不是生产持久化或多用户权限系统。
- LIVE 成本是实际查询时刻的短期快照，可复用 300 秒，不是对模拟业务时刻的历史/未来交通预测。冻结历史可包含已标记模拟边，不能宣称整条排程全为实时道路。
- 路网许可及运行期缓存授权仍待负责人核对；不得提交真实路网响应、HAR、带密钥 URL 或地图缓存。
- DeepSeek 自然语言、MCP 感知联动、千舆单次实测、正式部署和 P3 E2 多轮对照不在本次完成范围。

## 需要 AGY 审核或负责人决策的事项

1. 审查直接冻结、历史成本信任边界、弧剪枝/诊断与采用 CAS；确认 session 内存/单进程演示边界可接受。
2. 在 Mac 用 Python 3.12.14 新隔离环境安装 `backend/requirements.txt`（已含 ortools），运行后端 84 项及前端 15 项、类型检查/build。具体命令见 backend/frontend README。
3. 负责人仅在本地用 `uv run --env-file .env` 注入 JS/Web Key，单 Uvicorn 进程启动。禁止把 Key 写进命令、截图、聊天或 Git。
4. 浏览器打开原 V2 工作台：确认左岛、地图占比、按需详情和右下抽屉没被破坏；三预置在模拟模式演练，检查紧急点、三卡、两步采用、v2→v3 连续事件和重置。
5. 重置后显式切 LIVE：等待矩阵/几何完成；核对真实道路实线、冻结历史虚线和混合来源提示，检查每卡真实状态与查询耗时，不要求三策略必然不同。真实紧急 SLA 不可达时应如实无解。
6. 核对控制台真实调用及扣费口径；用安全的本地诊断确认所有成本/几何/重试共享 ≥0.5 秒起始间隔。不要上传 Network HAR 或含 Key 请求 URL。
7. 断网/配额/缺配置时应显示失败，不自动采用、不补直线；采用旧候选应 409。真实路径 shape 若需适配，提供脱敏字段结构由主 Agent 定向修补，不提交原始路网。
8. 审核完成后由 AGY 更新根规范并决定 Git 提交推送；本 Agent 未执行该操作。

## 修订记录

| 版本 | 日期 | 变更 |
|---|---|---|
| V1.1 | 2026-12-13 | D2–D4 实现、自测证据、协议与限制、AGY/Mac 真实路网验收清单 |
