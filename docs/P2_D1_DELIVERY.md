# P2 D1 阶段交付与审核反馈

版本：V1.1

日期：2026-12-13

状态：实现与本环境自测完成；等待 AGY 代码审核、Mac 构建及浏览器真实高德底图验收。**JS API 必关项尚未因本次自动测试而关闭。**

## 任务编号

P2 D1：最小前后端骨架、广州 4×14 / 4×16 自建模拟场景、高德 JS API 2.0 工作台首屏。

已阅读 `GEOPILOT_MASTER.md` v0.3.0、最新 `AGENTS.md` 与 `docs/P1_DESIGN.md` V1.2。P1 的 AGY/Mac 审核结果按负责人反馈已接受；本次未改 P1 业务代码，也未提前实现 D2 的路网适配、LLM、正式求解或事件采用。

## 本地环境与依赖版本

- Linux aarch64，Python 3.12.14，Node.js 24.22.3，npm 11.19.1。
- Python 实际环境仍为 `/tmp/geopilot-p1-py31214`，本次安装 D1 依赖于这个隔离环境；仓库 `.venv/` 未使用、未修改。
- 最终后端直接依赖：FastAPI 0.168.0、Pydantic 2.14.4、Uvicorn 0.56.0、httpx 0.29.0、pytest 9.2.0（`backend/requirements.txt`）。
- 最终前端：Vue 3.5.47、Vite 7.3.8、TypeScript 5.9.3、vue-tsc 3.4.1、官方 amap-jsapi-loader 1.0.1、Vitest 4.1.12、happy-dom 21.0.4；其余版本见 package.json/package-lock.json。
- 查阅了高德官方准备文档 https://lbs.amap.com/api/javascript-api-v2/guide/abc/prepare 的 `serviceHost` / `/_AMapService` 代理规范。没有读取真实密钥、没有访问带 Key 的高德业务接口、没有地图缓存或真实路线数据落盘。

## 变更文件清单

全部为新增源码/资料及目录交接更新；没有改 `GEOPILOT_MASTER.md`、`AGENTS.md`、`.env`、`.venv/`，没有 git commit/push。未引入数据库、Redis/Kafka、权限系统或 Docker 部署。

| 范围 | 文件与用途 |
|---|---|
| 场景 | `scenarios/gz_power_4x14.json`、`scenarios/gz_power_4x16.json`；备用/主示范各 4 组、14/16 普通单，两个锁定预约 W5/T1、W6/T2；无紧急单预注入 |
| 场景重建 | `scenarios/generate.py`；确定性手工模拟 GCJ-02 点位、完整有向合成耗时、提供的初始原排程；不进行地理编码或求解 |
| 后端入口与配置 | `backend/app/main.py`、`backend/requirements.txt`、`backend/.gitignore`、`backend/README.md`；仅按当前阶段创建需要的目录，不预建空中间件 |
| 后端契约 | `backend/app/domain/models.py`；实体、秒单位、时间窗、引用唯一性、完整有向矩阵、原排程技能/owner/精确时间递推、显式覆盖与硬 SLA |
| 后端服务 | `backend/app/services/settings.py`、`backend/app/services/scenarios.py`；仅读环境变量、启动时校验目录中的模拟 JSON |
| API | `backend/app/api/routes.py`；health、场景列表/详情、地图公开配置；`backend/app/api/map_proxy.py` 为 JS 安全代理 |
| Python 包 | `backend/app/__init__.py`、`backend/app/api/__init__.py`、`backend/app/domain/__init__.py`、`backend/app/services/__init__.py` |
| 后端验证 | `backend/tests/test_d1.py`；`backend/tests/results/d1_pytest.log`、`backend/tests/results/d1_http_smoke.log` 为真实测试与 HTTP 联调记录 |
| 前端工具链 | `frontend/package.json`、`frontend/package-lock.json`、`frontend/tsconfig.json`、`frontend/vite.config.ts`、`frontend/index.html`、`frontend/.gitignore`、`frontend/README.md` |
| 页面与地图 | `frontend/src/main.ts`、`frontend/src/App.vue`、`frontend/src/components/MapPanel.vue`、`frontend/src/style.css`；三栏、状态栏、抽屉、详情与真实 SDK 加载路径 |
| 前端契约与测试 | `frontend/src/types.ts`、`frontend/src/api.ts`、`frontend/src/amap-loader.d.ts`、`frontend/src/d1.test.ts` |
| 前端证据 | `frontend/test-results/d1_vitest.log`、`frontend/test-results/d1_build.log`、`frontend/test-results/d1_audit.log` |
| 交接 | 各新增目录的 `agent.md`、更新 `docs/agent.md` 与本报告；这些本地交接文件是否入库由 AGY 按仓库约定决定 |

`node_modules/`、`dist/`、Python 缓存和 pytest 缓存已由子目录 .gitignore 排除，不应提交。既有根 `agent.md`、`spikes/agent.md` 未改动。

## 实际执行命令（脱敏）

主要命令在仓库根目录执行（前端/后端测试命令注明子目录）：

```bash
/tmp/geopilot-p1-py31214/bin/python scenarios/generate.py
/tmp/geopilot-p1-bootstrap-tools/bin/uv pip install --python /tmp/geopilot-p1-py31214/bin/python -r backend/requirements.txt
cd backend
/tmp/geopilot-p1-py31214/bin/python -m pytest -q tests
cd ../frontend
npm install --no-fund --no-audit
npm test
npm run build
npm audit --audit-level=moderate
cd ..
/tmp/geopilot-p1-py31214/bin/python -m compileall -q backend/app
```

`npm run build` 内包含 `vue-tsc --noEmit`，不是跳过类型检查的构建。另实际运行 Uvicorn 与 Vite，用 HTTP 客户端经 **5173 的 /api 代理** 请求五个 API 和 HTML：

```bash
# 此次烟测刻意禁用地图凭证；并未读取根 .env。
AMAP_JS_KEY= AMAP_JS_SECRET= /tmp/geopilot-p1-py31214/bin/python -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000 --no-access-log
node frontend/node_modules/vite/bin/vite.js --config frontend/vite.config.ts --host 127.0.0.1 --port 5173 frontend
```

烟测结束已停止这两个由本次创建的服务。上述烟测证明 HTTP 连接与代理可用，不代表浏览器执行过真实 SDK。还对 dist 检查了 `AMAP_WEB_KEY`、`LLM_API_KEY`、`AMAP_JS_SECRET` 及测试 Key 哨兵，均无匹配；这项检查不等于穷尽式凭证扫描，主要保障是没有构建期环境注入与私钥下发代码。

## 返回结果或测试输出（脱敏）

- 后端：**37 passed**。含两份 fixture 的完整校验、24 类非法输入/排程变体、显式未分配、场景目录、API、缺地图配置、固定代理主机/Key 覆盖/日志与响应脱敏、异常上游。
- 前端：**9 passed**。覆盖 20 个 Marker + 4 条线（4×16）、切换后的 18 个 Marker + 4 条线（4×14）、两个锁定样式、点位详情、旧覆盖物清理、地图销毁、缺 Key、不安全异常信息屏蔽、SDK 超时/重试、切换失败回退与服务不可达。
- `vue-tsc --noEmit && vite build`：通过；产物约 HTML 0.50kB、CSS 8.45kB、JS 86kB（未包含运行时从高德加载的 SDK、地图瓦片）。
- `npm audit --audit-level=moderate`：`found 0 vulnerabilities`。最初旧版包被审计命中，已升级修复并移除不需要的测试辅助依赖；保留最终 lockfile。
- 最终后端测试有一个依赖弃用提醒：Starlette TestClient 提示将来使用 httpx2 替代 httpx；不影响当前 37 项结果。没有将提醒隐藏或写为零警告。
- 实际 HTTP 烟测：HTML、health、列表、两份详情、缺 Key 的配置均 **HTTP 200**，经 Vite 代理通过；配置返回 ready=false 和空 JS Key，符合预期。

## 已验证的假设

1. 两份自建场景各有 4 组、14/16 普通单，HV/LV/METER 技能差异、两条硬锁定预约及完整有向合成耗时。原排程无漏单、无技能/归属/时间递推/硬时限违规，所有数值均为模拟，未冒充真实路网。
2. health、列表/详情及地图配置可通过真实 HTTP/Vite 代理访问。未知场景返回 404，场景文件非法时启动拒绝服务，不静默跳过坏数据。
3. 地图组件在 SDK 加载前设置官方 serviceHost；后端仅向浏览器返回公开 JS Key 与安全代理路径。Mock 上游验证代理附加的是服务端 JS 安全密钥，不使用/下发 AMAP_WEB_KEY 或 LLM_API_KEY；不接受任意上游地址。
4. 组件测试验证覆盖物、点击详情、切换和销毁逻辑；API/SDK 失败有提示，不通过渲染假底图掩盖失败。占位按钮禁用，没有伪造事件处理、求解指标或千舆结果。

## 未验证的假设 / 遗留问题

- **真实高德底图、浏览器鉴权、全部实际代理请求路径、控制台扣费与 Mac 视觉布局未实测。** 本环境未读取真实 Key；happy-dom 的 SDK 是 stub，不能据此宣布 JS API 关卡完成。
- JS API 安全代理按官方方式实现，但只供 **本机 loopback** 开发联调。Origin/Referer 不是身份认证，代理并发上限不等于 QPS 限流。公网防刷与发布入口仍需后续安全关卡；不要直接将 D1 代理部署公网。
- 本次没有生产部署、真实路网距离/几何、LLM/MCP、千舆、冻结与求解 API、候选采用或连续多事件。JS API 失败时仅保留业务面板，不生成替代导航；D2 再接真实路径，当前始终显示示意连线。
- AMAP_JS_KEY 是浏览器必需的公开网页 Key，需控制台域名限制；AMAP_JS_SECRET 仅服务端持有。不要把二者误换成 Web 服务 Key 或误将安全密钥填到前端。

## 需要 AGY 审核或负责人决策的事项

### Mac 启动与自动复验

仓库根目录创建独立环境，避免修改既有 .venv：

```bash
uv venv --python 3.12 /tmp/geopilot-d1
uv pip install --python /tmp/geopilot-d1/bin/python -r backend/requirements.txt
cd backend
/tmp/geopilot-d1/bin/python -m pytest -q tests
cd ../frontend
npm ci
npm test
npm run build
npm audit --audit-level=moderate
cd ..
```

随后两个终端分别运行：

```bash
# 终端 A，仓库根目录。仅负责人/AGY 显式加载已有本地 .env；不输出其内容。
uv run --no-project --no-sync --python /tmp/geopilot-d1/bin/python --env-file .env \
  /tmp/geopilot-d1/bin/python -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000

# 终端 B
cd frontend
npm run dev
```

### Mac 浏览器验收清单

1. 高德控制台确认独立网页 JS Key、安全密钥与访问域名白名单；浏览器打开 `http://127.0.0.1:5173`。若改用 localhost，核对对应域名配置，前后端仍使用同源代理。
2. 首屏选中 4×16：底图为真实高德地图，Logo/版权保留；4 个 T 起点、16 个 W 点位、两个金色锁定预约、4 色虚线可见。图例/状态栏始终标“模拟业务数据 · 示意连线”，不能描述为导航路线。
3. 切换 4×14：数量更新，W15/W16 旧覆盖物消失、视野适配；多次切换不重复叠点。点击班组、普通点和锁定点，右侧详情、技能和时间窗正确；左侧点击能定位到地图。
4. 展开底部抽屉，核对到达/开工/离开三列及模拟来源；事件、三策略与千舆均为禁用占位。试用常见 Mac 窗口尺寸，确认三栏与版权不被遮挡。
5. DevTools Network 核对：`/api/config/map` 仅公开 JS Key；浏览器本身的 `/_AMapService` 请求中不应出现服务端安全密钥，安全密钥应在服务端转发时附加。不得复制含完整 Key 的 URL、HAR 或请求响应原文进 Git/聊天；审核证据仅记录域名、路径、状态码和脱敏截图。
6. 若底图失败，检查 SDK 请求与代理路径/状态、Key 类型/白名单，不先放开任意 URL 代理。错误页应可重试，业务列表仍可使用。真实服务如返回新路径，只把脱敏路径交 GPT 定向补丁，源码仍由 GPT 修改。
7. 不修改原 .env 的前提下，用单独后端进程取消 JS 环境变量，或浏览器拦截 webapi.amap.com，确认缺配置/加载失败提示；恢复后重试能加载。测试时避免与现有 8000 端口服务冲突。

AGY 完成审核与真实浏览器实测后再回写 JS API 必关项、D1 状态及 Git；本次不擅自宣布进入 D2。

## 修订记录

| 版本 | 日期 | 变更 |
|---|---|---|
| V1.1 | 2026-12-13 | D1 场景、前后端骨架与地图接入实现；记录真实自测、官方代理边界及待 Mac 浏览器验收步骤 |
