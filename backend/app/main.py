import asyncio
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI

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
            yield

    app = FastAPI(title="域策 GeoPilot · D1", version="0.1.0", lifespan=lifespan)
    app.include_router(router)
    app.include_router(proxy_router)
    return app


app = create_app()
