# GeoPilot 后端

版本：V1.2

日期：2026-12-13

FastAPI + Pydantic + OR-Tools CP-SAT。P2 D2–D4 已实现结构化事件、直接冻结、三策略预览、独立校验与人工采用。业务数据始终为自建模拟；真实高德 Web 路网本轮只做 mock 测试，待 AGY/Mac 联调。D1 底图与安全代理已由负责人确认验收。

## 启动与自测

在仓库根目录新建隔离环境，不改仓库 `.venv/`：

```bash
uv venv --python 3.12.14 /tmp/geopilot-d2-d4
uv pip install --python /tmp/geopilot-d2-d4/bin/python -r backend/requirements.txt
/tmp/geopilot-d2-d4/bin/python -m pytest -q backend/tests
/tmp/geopilot-d2-d4/bin/python -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000 --workers 1 --no-access-log
```

`backend/pytest.ini` 使根目录和 `cd backend && python -m pytest -q tests` 都能正确导入 `app`。requirements 已固定 `ortools==9.15.6755`。

服务只读进程环境，不自动加载 `.env`。负责人可在根目录显式注入已有本地配置；下列联调命令尚未在本轮执行：

```bash
uv run --no-project --no-sync --python /tmp/geopilot-d2-d4/bin/python --env-file .env \
  /tmp/geopilot-d2-d4/bin/python -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000 --workers 1 --no-access-log
```

不要打印 `.env`，不要将密钥作为命令行字面值、截图内容或提交文件。

| 环境变量 | 用途 / 默认 |
|---|---|
| `AMAP_JS_KEY` / `AMAP_JS_SECRET` | 原有 JS SDK 公开 Key / 服务端安全密钥 |
| `AMAP_WEB_KEY` | 仅服务端 Web 适配器读取；缺失时模拟可用，LIVE 返回 503 |
| `GEOPILOT_SOLVER_WORKERS` | 每次 CP-SAT 默认 4；1–32，压测建议 1 |
| `AMAP_CACHE_TTL_SECONDS` | 会话内实时成本缓存寿命，默认 300 秒，1–3600 |
| `GEOPILOT_SCENARIO_DIR` | 默认按源码位置定位仓库 `scenarios/` |

## API 与采用语义

| 接口 | 行为 |
|---|---|
| `GET /api/health` | 服务状态，阶段 `P2-D2-D4` |
| `GET /api/scenarios` / `GET /api/scenarios/{id}` | 只读原始模拟场景；不会返回会话采用后的状态 |
| `GET /api/config/map` | 仅公开 JS Key、2.0、安全代理路径及配置状态 |
| `POST /api/scenarios/{id}/simulate` | 冻结 → 空间成本 → response/stability/cost → 双重校验 → 候选；不采用 |
| `POST /api/scenarios/{id}/adopt` | 人工确认、版本 CAS、再次校验、拼接前缀/后缀、生成新版本 |
| `POST /api/scenarios/{id}/reset` | 恢复原场景，版本仍递增，旧候选不能覆盖 |
| `GET /_AMapService/{path}` | 原有 JS SDK 安全代理，不是 Web 成本适配器 |

simulate 请求示例（时间自场景当日 08:00 起，单位秒，坐标 GCJ-02）：

```json
{
  "session_id": "demo_session",
  "event_id": "event_1",
  "base_schedule_version": 1,
  "effective_time": 600,
  "spatial_mode": "SIMULATED",
  "time_budget_seconds": 2,
  "event": {
    "kind": "EMERGENCY_INSERT",
    "location": {"longitude": 113.327, "latitude": 23.116, "coordinate_system": "GCJ-02"},
    "required_skills": ["LV"],
    "sla_seconds": 3600,
    "service_seconds": 1200
  }
}
```

另一事件：`{"kind":"TEAM_UNAVAILABLE","team_id":"T4"}`。该组完成当前已承诺的行驶/等待/服务后不可继续接单；不会解锁未来锁定单。初始场景把 T1 设为不可用会触发未来锁定预约冲突，真实路网下仍以实际约束与状态为准。

预算按每策略计，默认 2 秒、最大 5 秒，三策略顺序执行；可显式传 `workers: 1` 重现单核测试。`OPTIMAL`、`FEASIBLE`、`INFEASIBLE`、`UNKNOWN` 分开返回；后两者不提供可采用路线与伪造指标。求解时间不是包含 HTTP/几何查询的整次耗时。

采用请求：

```json
{"session_id":"demo_session","event_id":"event_1","candidate_id":"从 simulate 原样取得","base_schedule_version":1,"confirmed":true}
```

同会话、同事件 ID、同请求重试返回同一候选包；并发重复只执行一次三策略。不同请求复用事件 ID 返回 409。失败的空间请求允许原参数重试。同一次采用的精确重试返回原回执；其他旧版本采用返回 `409 VERSION_CONFLICT`。连续事件必须用采用回执中的新版本和不回退的事件时刻；重置后也应使用新事件 ID。返回的停靠记录保留 `travel_start_time`、`travel_seconds`、`spatial_source`，合法空闲间隙不会在下次冻结时丢失。

状态和决策日志只在单服务内存，重启即丢失。每服务最多 64 个会话、每会话 128 个事件；这是本地演示边界，不是持久化生产服务。页面重载创建新会话。

## 空间与独立校验

- `spatial/amap.py`：固定高德主机，10 秒单请求超时，最多 2 次重试；同 Key 的调用和重试串行，实际请求起始间隔至少 0.5 秒。配额异常明确返回 `AMAP_QUOTA`，不自动切换模拟。
- `/v3/distance` 按终点批量旧起点；插单反向旧节点→新点一次批量，正向新点→剩余 PENDING 终点逐次补查。缺边报错，绝不补零；合法自身对角为零。
- `/v5/direction/driving` 只查询三候选实际使用边，复用相同边几何。缺几何就明确失败，不用直线冒充道路。
- LIVE 成本与模拟成本分开；缓存过期后重新获取待办所需成本。响应包含快照 ID、查询时间、TTL。真实查询时间不是模拟业务时钟，也不是未来交通预测。
- 已承诺历史保持原停靠成本、时间和逐段来源；从模拟切到 LIVE 不会把过去的虚线改成真实道路。历史校验仅信任服务内部保存的停靠成本，新后缀仍严格按当次成本矩阵独立校验。
- `optimizer/engine.py` 正式 CP-SAT 与独立评价器；`snapshot.py` 保守直接冻结，不重解基线；`greedy.py` 提供技能约束下最近可行基线。贪心找不到方案只报告 UNKNOWN，不证明全局无解。
- 原始高德响应、矩阵与几何不写仓库；仅进程/会话运行期内存使用，授权及配额口径仍待负责人核对。

## JS 安全代理及部署边界

D1 官方代理方式保持不变：https://lbs.amap.com/api/javascript-api-v2/guide/abc/prepare 。SDK 加载前设 `serviceHost=location.origin+'/_AMapService'`；固定主机、限定 GET 路径、同源检查、服务端注入 jscode、超时/响应上限与错误脱敏，不下发 JS 安全密钥。Web Key 与公开 JS Key 分离，含 key/jscode 的 httpx/httpcore URL 日志被过滤；不得启用线级网络调试或打印环境变量。

**仅限单 Uvicorn 服务进程、同一事件循环、loopback 联调。** Key 限速器不跨操作系统进程、机器或独立事件循环；不要用多进程/多副本共用同一 Web Key，并把 CP-SAT 的 4 workers 误当成 Uvicorn 的 4 workers。同源检查不是认证，也不是公网防刷。JS SDK 代理与 Web 成本适配器使用不同 Key，前者未冒称适用 Web Key 的限速策略。公网发布前另做受控入口和资源限制审核。

真实 HTTP 自测入口：启动后端和 Vite 后执行 `python backend/tests/http_smoke.py`。完整证据与 Mac 验收清单见 `../docs/P2_D2_D4_DELIVERY.md`。

## 修订记录

| 版本 | 日期 | 变更 |
|---|---|---|
| V1.1 | 2026-12-13 | D1 服务、场景契约、启动与 API、安全代理边界 |
| V1.2 | 2026-12-13 | D2–D4 空间/优化器/人工采用闭环、配置、幂等 CAS、缓存及单进程边界；登记 D1 已验收 |
