import hmac
import time
from collections import deque

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from app.domain.events import (
    AdoptionRequest,
    IsochroneRequest,
    ParseEventRequest,
    ResetRequest,
    SimulationRequest,
)

router = APIRouter(prefix='/api/scenarios')


def _require_demo_token(request: Request) -> JSONResponse | None:
    expected = request.app.state.settings.demo_token
    if not expected:
        return None
    provided = request.headers.get('x-geopilot-token', '').strip()
    if not provided or not hmac.compare_digest(provided, expected):
        return JSONResponse(
            status_code=401,
            content={'code': 'DEMO_TOKEN_REQUIRED', 'message': '公网演示模式已启用外部额度保护，请提供有效访问口令或切换模拟路网。'},
        )
    return None


def _check_parse_rate(request: Request) -> JSONResponse | None:
    limit = request.app.state.settings.parse_rate_limit_per_min
    buckets = request.app.state.parse_rate_buckets
    client_ip = request.client.host if request.client else 'unknown'
    now = time.monotonic()
    window = buckets.setdefault(client_ip, deque())
    while window and now - window[0] >= 60.0:
        window.popleft()
    if len(window) >= limit:
        return JSONResponse(
            status_code=429,
            content={'code': 'RATE_LIMITED', 'message': f'自然语言解析频率受限（每分钟最多 {limit} 次），请稍后再试或直接使用表单/地图选点。'},
        )
    window.append(now)
    return None


@router.post('/{scenario_id}/simulate')
async def simulate(scenario_id: str, command: SimulationRequest, request: Request):
    if command.spatial_mode == 'AMAP_LIVE':
        denied = _require_demo_token(request)
        if denied is not None:
            return denied
    return await request.app.state.dispatch.simulate(scenario_id, command)


@router.post('/{scenario_id}/adopt')
async def adopt(scenario_id: str, command: AdoptionRequest, request: Request):
    return await request.app.state.dispatch.adopt(scenario_id, command)


@router.post('/{scenario_id}/reset')
async def reset(scenario_id: str, command: ResetRequest, request: Request):
    return await request.app.state.dispatch.reset(scenario_id, command.session_id)


@router.post('/{scenario_id}/parse-event')
async def parse_event(scenario_id: str, payload: ParseEventRequest, request: Request):
    denied = _require_demo_token(request)
    if denied is not None:
        return denied
    limited = _check_parse_rate(request)
    if limited is not None:
        return limited
    scenario = request.app.state.catalog.get(scenario_id)
    if scenario is None:
        raise HTTPException(404, 'SCENARIO_NOT_FOUND')
    return await request.app.state.parser.parse(scenario, payload)


@router.post('/{scenario_id}/isochrone')
async def query_isochrone(scenario_id: str, payload: IsochroneRequest, request: Request):
    denied = _require_demo_token(request)
    if denied is not None:
        return denied
    scenario = request.app.state.catalog.get(scenario_id)
    if scenario is None:
        raise HTTPException(404, 'SCENARIO_NOT_FOUND')
    return await request.app.state.qianyu.query(scenario, payload)
