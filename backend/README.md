# GeoPilot D1 后端

版本：V1.1

日期：2026-12-13

FastAPI + Pydantic v2 只读服务。场景是自建模拟业务，初始排程为提供的原记录，不是求解结果；D1 没有事件变更、优化、真实路网或自动派单。

## 启动与自测

以下在仓库根目录执行。单独创建临时环境，不修改仓库 `.venv/`：

```bash
uv venv --python 3.12 /tmp/geopilot-d1
uv pip install --python /tmp/geopilot-d1/bin/python -r backend/requirements.txt
cd backend
/tmp/geopilot-d1/bin/python -m pytest -q tests
cd ..
```

无地图 Key 也能启动并浏览全部业务列表：

```bash
/tmp/geopilot-d1/bin/python -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000
```

地图联调需要把 **AMAP_JS_KEY、AMAP_JS_SECRET** 放进后端进程环境。已有本地 `.env` 的负责人可显式使用 uv 注入（服务本身只读环境变量，不自动加载或改写该文件）：

```bash
uv run --no-project --no-sync --python /tmp/geopilot-d1/bin/python --env-file .env \
  /tmp/geopilot-d1/bin/python -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000
```

不要打印 `.env`，不要把任何密钥作为命令行字面值、截图内容或提交文件。`GEOPILOT_SCENARIO_DIR` 可覆盖场景目录，默认以源码位置定位仓库 `scenarios/`，不依赖当前工作目录。

## API

| 接口 | 行为 |
|---|---|
| `GET /api/health` | 服务状态、阶段、模拟模式 |
| `GET /api/scenarios` | 两个场景的 ID、名称、班组/工单数量与数据模式 |
| `GET /api/scenarios/{id}` | 完整模拟班组、工单、原排程、合成有向耗时及来源；未知 ID 返回 404 |
| `GET /api/config/map` | 公开 JS Key、版本 2.0、`SERVER_PROXY`、`/_AMapService`、ready/message；不返回其他密钥 |
| `GET /_AMapService/{path}` | JS SDK 安全代理，不是业务 Web API 适配器 |

启动时校验所有 JSON，失败则拒绝提供坏场景。契约拒绝额外字段；校验秒单位、时间窗、owner、重复 ID、完整有向矩阵、路线技能/归属、时间递推、可用窗口、硬到达期限及显式覆盖。常规单迟到属于软约束，提供的两套原排程均无普通迟到或未分配。

## 高德 JS API 2.0 安全边界

官方依据（2026-12-13 核对）：https://lbs.amap.com/api/javascript-api-v2/guide/abc/prepare ，其中“JS API 安全密钥使用”的代理方式。

1. 浏览器必须在加载 SDK **之前**设置 `window._AMapSecurityConfig.serviceHost = location.origin + '/_AMapService'`。该固定前缀不可省略。SDK Key 是公开的网页 JS Key，不是 Web 服务 Key。
2. 服务端把 `/v4/map/styles` 转发到 `https://webapi.amap.com/v4/map/styles`，把限定的 `/v3/...` 转发到 `https://restapi.amap.com/v3/...`；按官方代理示例在服务端附加 `jscode=AMAP_JS_SECRET`，并以服务端 JS Key 覆盖传入 key。不能传入任意上游主机、跳转或路径遍历。
3. 代理仅支持 GET、固定路径字符与固定主机，要求同源 Origin/Referer，有超时、并发上限、4MiB 响应上限、错误脱敏、响应不缓存。不会透传 Cookie、上游跳转、上游错误体或安全密钥。httpx 的含 jscode URL 的日志被过滤；不要启用 HTTP 线级调试/抓包日志或把环境变量打印到日志。
4. **同源检查不是登录认证，也不是防刷或配额保护。D1 仅限 loopback 本地联调，不可直接公网暴露这个代理。** 并发上限不是 QPS 限速；D2 的 Web Key 级 ≤2QPS 适配器尚未实现，也没有使用 AMAP_WEB_KEY。公网发布前由后续关卡补受控入口、限流与运维审查。
5. 负责人在高德控制台使用独立的「Web 端（JS API）」Key 与对应安全密钥，限制实际开发/部署域名。浏览器主机使用 `127.0.0.1` 或 `localhost` 时需分别核对控制台配置；Key 类型、白名单、安全密钥不匹配会导致认证失败。
6. 不提供把 `securityJsCode` 直接下发浏览器的开发降级；缺安全密钥时明确报未配置，不退回不安全模式。

测试中的代理上游使用 `httpx.MockTransport`；没有用真实 Key 调用。真实底图及 SDK 请求路径是否覆盖需 AGY 在 Mac 浏览器复验；若需要额外路径，应核对官方实际请求后定向放行，不能改成任意 URL 转发。

## 修订记录

| 版本 | 日期 | 变更 |
|---|---|---|
| V1.1 | 2026-12-13 | D1 服务、场景契约、启动与 API、安全代理边界和待实测事项 |
