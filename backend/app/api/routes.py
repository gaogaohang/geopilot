from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel

from app.domain.models import Scenario

router = APIRouter(prefix="/api")


class ScenarioSummary(BaseModel):
    id: str
    name: str
    team_count: int
    order_count: int
    data_mode: str
    geometry_mode: str


class MapConfig(BaseModel):
    js_key: str
    api_version: str = "2.0"
    security_mode: str = "SERVER_PROXY"
    security_proxy_path: str = "/_AMapService"
    ready: bool
    message: str


@router.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "stage": "P2-D2-D4", "data_mode": "SIMULATED"}


@router.get("/scenarios", response_model=list[ScenarioSummary])
def scenarios(request: Request):
    return [ScenarioSummary(id=s.id, name=s.name, team_count=len(s.teams), order_count=len(s.orders),
                            data_mode=s.data_mode, geometry_mode=s.geometry_mode)
            for s in request.app.state.catalog.all()]


@router.get("/scenarios/{scenario_id}", response_model=Scenario)
def scenario(scenario_id: str, request: Request):
    item = request.app.state.catalog.get(scenario_id)
    if item is None:
        raise HTTPException(404, "SCENARIO_NOT_FOUND")
    return item


@router.get("/config/map", response_model=MapConfig)
def map_config(request: Request, response: Response):
    settings = request.app.state.settings
    response.headers["Cache-Control"] = "no-store"
    missing = [name for name, value in (("AMAP_JS_KEY", settings.amap_js_key),
                                       ("AMAP_JS_SECRET", settings.amap_js_secret)) if not value]
    return MapConfig(js_key=settings.amap_js_key, ready=not missing,
                     message="地图使用服务端安全代理；JS Key 应配置域名白名单。" if not missing else
                     "地图未配置：请在后端环境变量设置 " + "、".join(missing) + "；安全密钥不会下发浏览器。")
