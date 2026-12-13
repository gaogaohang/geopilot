"""JS API 2.0 serviceHost proxy following AMap's preparation guide.
Only for local D1 integration: bind to loopback, do not publish an open proxy.
"""
import logging
import re
from urllib.parse import quote, quote_plus, urlsplit

import httpx
from fastapi import APIRouter, HTTPException, Request, Response

router = APIRouter()


class SuppressCredentialURL(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return "jscode" not in record.getMessage().lower()


# httpx INFO logs include the full outbound URL; never log proxy credentials.
logging.getLogger("httpx").addFilter(SuppressCredentialURL())


def upstream_url(path: str) -> str:
    if path == "v4/map/styles":
        return "https://webapi.amap.com/v4/map/styles"
    if path.startswith("v3/") and re.fullmatch(r"v3/[A-Za-z0-9_/-]+", path):
        return "https://restapi.amap.com/" + path
    raise HTTPException(404, "MAP_PROXY_PATH_NOT_ALLOWED")


@router.get("/_AMapService/{path:path}")
async def proxy(path: str, request: Request):
    url = upstream_url(path)
    settings = request.app.state.settings
    if not settings.amap_js_key or not settings.amap_js_secret:
        raise HTTPException(503, "MAP_PROXY_NOT_CONFIGURED")
    # Same-origin browser traffic only; this is not authentication/public quota protection.
    origin = request.headers.get("origin") or request.headers.get("referer", "")
    if not origin or urlsplit(origin).netloc != request.url.netloc:
        raise HTTPException(403, "MAP_PROXY_SAME_ORIGIN_REQUIRED")
    params = [(k, v) for k, v in request.query_params.multi_items() if k.lower() not in ("key", "jscode")]
    params += [("key", settings.amap_js_key), ("jscode", settings.amap_js_secret)]
    try:
        async with request.app.state.map_proxy_slots:
            async with request.app.state.http_client.stream("GET", url, params=params) as upstream:
                if upstream.status_code != 200:
                    raise HTTPException(502, "MAP_UPSTREAM_ERROR")
                content_type = upstream.headers.get("content-type", "application/octet-stream")
                if "html" in content_type.lower():
                    raise HTTPException(502, "MAP_UPSTREAM_CONTENT_REJECTED")
                chunks, size = [], 0
                async for chunk in upstream.aiter_bytes():
                    size += len(chunk)
                    if size > 4 * 1024 * 1024:
                        raise HTTPException(502, "MAP_UPSTREAM_RESPONSE_TOO_LARGE")
                    chunks.append(chunk)
                body = b"".join(chunks)
    except httpx.HTTPError:
        # Never expose an exception containing upstream URL / jscode.
        raise HTTPException(502, "MAP_UPSTREAM_UNAVAILABLE") from None
    for secret in {settings.amap_js_secret, quote(settings.amap_js_secret, safe=""), quote_plus(settings.amap_js_secret)}:
        body = body.replace(secret.encode(), b"[REDACTED]")
    return Response(content=body, headers={"Content-Type": content_type, "Cache-Control": "no-store",
                                           "X-Content-Type-Options": "nosniff"})
