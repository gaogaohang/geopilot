import asyncio
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from app.api.dispatch import router as dispatch_router
from app.services.dispatch import DispatchError, DispatchService
from app.spatial.amap import AmapAdapter, SpatialError

from app.api.map_proxy import router as proxy_router
from app.api.routes import router
from app.services.scenarios import ScenarioCatalog
from app.services.settings import Settings


def create_app(settings: Settings | None = None, transport: httpx.AsyncBaseTransport | None = None) -> FastAPI:
    config = settings or Settings.from_env()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.settings = config
        app.state.catalog = ScenarioCatalog(config.scenario_dir)
        app.state.map_proxy_slots = asyncio.Semaphore(4)
        async with httpx.AsyncClient(timeout=10, follow_redirects=False, trust_env=False, transport=transport) as client:
            app.state.http_client = client
            app.state.dispatch = DispatchService(app.state.catalog, AmapAdapter(config.amap_web_key, client), config.solver_workers, config.amap_cache_ttl_seconds)
            try:
                yield
            finally:
                await app.state.dispatch.close()

    app = FastAPI(title="域策 GeoPilot", version="0.2.0", lifespan=lifespan)

    @app.exception_handler(DispatchError)
    async def dispatch_error(request, error):
        return JSONResponse(status_code=error.status, content={'code': error.code, 'message': error.message})

    @app.exception_handler(SpatialError)
    async def spatial_error(request, error):
        status = 429 if error.code == 'AMAP_QUOTA' else 503 if error.code == 'AMAP_NOT_CONFIGURED' else 502
        return JSONResponse(status_code=status, content={'code': error.code, 'message': error.message})

    app.include_router(dispatch_router)
    app.include_router(router)
    app.include_router(proxy_router)
    return app


app = create_app()
