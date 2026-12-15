"""Amap Qianyu Isochrone (on-demand, non-blocking, session-deduplicated) client.

Official contract verified via live probe (2026-12-14):
  - Submit: POST {base_url}/task/submit/isochrone  (250 credits / successful task)
  - Status: GET  {base_url}/task/status            (0 credits)
  - Result: GET  {base_url}/task/result            (0 credits)
  - Auth:   HTTP header `key: <QIANYU_API_KEY>`
  - Output: data.result.polygon (`lnglat_semicolon`, optionally `|` separated multi-ring)
"""
from __future__ import annotations

import asyncio
import hashlib
import time
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx

SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")

ISOCHRONE_DISCLAIMER = (
    "仅展示指定起点与时间预算下的高德千舆静态路网可达范围，供空间覆盖参考；"
    "不单独作为全局排程有解或无解证明（实际排程还受班组当前任务、技能与锁定预约约束）。"
)

TRANSPORT_LABELS = {
    1: "步行距离",
    2: "步行导航",
    3: "自行车",
    4: "电动车",
    5: "驾车",
    6: "公交",
}


class QianyuError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def parse_polygon_rings(polygon_text: str) -> list[list[list[float]]]:
    """Parse Amap lnglat_semicolon polygon string into rings of [lng, lat]."""
    rings: list[list[list[float]]] = []
    if not polygon_text or not isinstance(polygon_text, str):
        return rings
    for raw_ring in polygon_text.split("|"):
        pts: list[list[float]] = []
        for token in raw_ring.split(";"):
            token = token.strip()
            if not token or "," not in token:
                continue
            parts = token.split(",", 1)
            try:
                lng = float(parts[0].strip())
                lat = float(parts[1].strip())
            except ValueError:
                continue
            if 70.0 <= lng <= 140.0 and 15.0 <= lat <= 55.0:
                pts.append([round(lng, 6), round(lat, 6)])
        if len(pts) >= 3:
            rings.append(pts)
    return rings


def _point_in_ring(lng: float, lat: float, ring: list[list[float]]) -> bool:
    inside = False
    n = len(ring)
    j = n - 1
    for i in range(n):
        xi, yi = ring[i][0], ring[i][1]
        xj, yj = ring[j][0], ring[j][1]
        intersects = ((yi > lat) != (yj > lat)) and (
            lng < (xj - xi) * (lat - yi) / ((yj - yi) or 1e-12) + xi
        )
        if intersects:
            inside = not inside
        j = i
    return inside


def point_in_polygons(lng: float, lat: float, rings: list[list[list[float]]]) -> bool:
    return any(_point_in_ring(lng, lat, ring) for ring in rings)


def _is_quota_message(code: Any, message: str) -> bool:
    text = f"{code} {message}".lower()
    return any(tok in text for tok in ("积分", "余额", "配额", "quota", "credit", "insufficient", "limit", "429"))


class QianyuIsochroneService:
    def __init__(
        self,
        api_key: str,
        base_url: str,
        client: httpx.AsyncClient,
        poll_intervals: tuple[float, ...] | None = None,
        max_new_calls: int = 12,
    ):
        self._api_key = api_key.strip()
        self._base_url = base_url.rstrip("/")
        self.client = client
        # Default backoff: 5x1s + 8x2s + 7x3s = 42s max polling window
        self._poll_intervals = poll_intervals or (1.0,) * 5 + (2.0,) * 8 + (3.0,) * 7
        self._max_new_calls = max(1, int(max_new_calls))
        self._new_calls_used = 0
        self._cache: dict[tuple[Any, ...], dict[str, Any]] = {}
        self._inflight: dict[tuple[Any, ...], asyncio.Task[dict[str, Any]]] = {}
        self._retry_counter = 0

    def _fingerprint(self, scenario_id: str, req) -> tuple[Any, ...]:
        return (
            scenario_id,
            req.session_id,
            round(float(req.location.longitude), 5),
            round(float(req.location.latitude), 5),
            int(req.travel_time_minutes),
            int(req.transport_mode_code),
            bool(req.smooth),
            bool(req.exclude_water),
        )

    def _annotate_coverage(self, base: dict[str, Any], scenario, target_point) -> dict[str, Any]:
        rings = base["polygons"]
        covered_ids = [
            order.id
            for order in scenario.orders
            if point_in_polygons(order.location.longitude, order.location.latitude, rings)
        ]
        target_inside: bool | None = None
        if target_point is not None:
            target_inside = point_in_polygons(target_point.longitude, target_point.latitude, rings)
        return {
            **base,
            "covered_order_ids": covered_ids,
            "total_order_count": len(scenario.orders),
            "target_inside": target_inside,
            "disclaimer": ISOCHRONE_DISCLAIMER,
        }

    async def query(self, scenario, req) -> dict[str, Any]:
        if not self._api_key:
            raise QianyuError(
                503,
                "QIANYU_NOT_CONFIGURED",
                "后端未配置 QIANYU_API_KEY，高德千舆等时圈暂不可用（不影响主排程求解）。",
            )

        fp = self._fingerprint(scenario.id, req)
        cached = self._cache.get(fp)
        if cached is not None:
            return self._annotate_coverage(
                {
                    **cached,
                    "cached": True,
                    "credits_note": "同会话参数复用（0 积分）",
                },
                scenario,
                req.target_point,
            )

        task = self._inflight.get(fp)
        coalesced = task is not None
        if task is None:
            if self._new_calls_used >= self._max_new_calls:
                raise QianyuError(
                    429,
                    "QIANYU_QUOTA",
                    f"已达当前演示实例千舆新查询保护上限（{self._max_new_calls} 次），已冻结新增积分消耗；"
                    "已查询参数仍可 0 积分复用，且不影响主排程求解。",
                )
            self._retry_counter += 1
            request_id = self._build_request_id(fp, self._retry_counter)
            task = asyncio.create_task(self._execute_async_job(req, request_id))
            self._inflight[fp] = task

        try:
            result = await task
        finally:
            if self._inflight.get(fp) is task:
                self._inflight.pop(fp, None)

        if not coalesced:
            self._new_calls_used += 1
        self._cache[fp] = result
        return self._annotate_coverage(
            {
                **result,
                "cached": coalesced,
                "credits_note": (
                    "同会话并发合并复用（0 积分）"
                    if coalesced
                    else "高德千舆本次新算（250 积分/成功任务，状态与结果查询免费）"
                ),
            },
            scenario,
            req.target_point,
        )

    def _build_request_id(self, fp: tuple[Any, ...], nonce: int) -> str:
        digest = hashlib.sha256(f"{fp}:{nonce}".encode("utf-8")).hexdigest()[:24]
        return f"gp-iso-{digest}"

    async def _execute_async_job(self, req, request_id: str) -> dict[str, Any]:
        t0 = time.perf_counter()
        headers = {"key": self._api_key, "Content-Type": "application/json"}
        loc_str = f"{req.location.longitude:.6f},{req.location.latitude:.6f}"
        origin_name = (req.origin_label or "查询起点").strip()[:120] or "查询起点"
        payload = {
            "request": {
                "location": loc_str,
                "travelTimeMinutes": int(req.travel_time_minutes),
                "transportModeCode": int(req.transport_mode_code),
                "calculateMethod": 2,
                "smooth": bool(req.smooth),
                "excludeWater": bool(req.exclude_water),
                "originName": origin_name,
            },
            "requestId": request_id,
        }

        try:
            sub_resp = await self.client.post(
                f"{self._base_url}/task/submit/isochrone",
                headers=headers,
                json=payload,
                timeout=15,
            )
        except (httpx.TimeoutException, httpx.TransportError):
            raise QianyuError(502, "QIANYU_UNAVAILABLE", "高德千舆等时圈提交超时或网络不可用，请稍后重试。") from None

        if sub_resp.status_code == 429:
            raise QianyuError(429, "QIANYU_QUOTA", "高德千舆等时圈触发限流或积分不足，已停止本次查询（不影响主求解）。")
        if sub_resp.status_code != 200:
            raise QianyuError(502, "QIANYU_UNAVAILABLE", f"高德千舆等时圈提交失败（HTTP {sub_resp.status_code}）。")

        try:
            sub_json = sub_resp.json()
        except ValueError:
            raise QianyuError(502, "QIANYU_INVALID_RESPONSE", "高德千舆返回非 JSON 响应。") from None

        if sub_json.get("code") != 0:
            msg = str(sub_json.get("message") or "提交失败")
            if _is_quota_message(sub_json.get("code"), msg):
                raise QianyuError(429, "QIANYU_QUOTA", f"高德千舆积分不足或配额受限：{msg}")
            raise QianyuError(502, "QIANYU_TASK_FAILED", f"高德千舆提交被拒绝：{msg}")

        sub_data = sub_json.get("data") or {}
        task_id = str(sub_data.get("taskId") or "").strip()
        task_type = str(sub_data.get("taskType") or "ISOCHRONE_TASK").strip()
        if not task_id:
            raise QianyuError(502, "QIANYU_INVALID_RESPONSE", "高德千舆未返回有效 taskId。")

        # Poll task status (0 credits)
        execution_time_s: float | None = None
        completed = False
        for delay in self._poll_intervals:
            await asyncio.sleep(delay)
            try:
                st_resp = await self.client.get(
                    f"{self._base_url}/task/status",
                    headers={"key": self._api_key},
                    params={"taskId": task_id, "taskType": task_type},
                    timeout=10,
                )
            except (httpx.TimeoutException, httpx.TransportError):
                continue
            if st_resp.status_code != 200:
                continue
            try:
                st_json = st_resp.json()
            except ValueError:
                continue
            if st_json.get("code") != 0:
                msg = str(st_json.get("message") or "状态查询失败")
                if _is_quota_message(st_json.get("code"), msg):
                    raise QianyuError(429, "QIANYU_QUOTA", f"高德千舆配额异常：{msg}")
                raise QianyuError(502, "QIANYU_TASK_FAILED", f"千舆任务状态异常：{msg}")

            st_data = st_json.get("data") or {}
            status = st_data.get("status")
            if status == 2:
                completed = True
                if st_data.get("executionTime") is not None:
                    try:
                        execution_time_s = round(float(st_data["executionTime"]), 2)
                    except (ValueError, TypeError):
                        execution_time_s = None
                break
            if status == 3:
                err_msg = str(st_data.get("errorMessage") or st_data.get("statusName") or "任务计算失败")
                raise QianyuError(502, "QIANYU_TASK_FAILED", f"千舆等时圈计算失败：{err_msg}")

        if not completed:
            raise QianyuError(504, "QIANYU_TIMEOUT", "高德千舆等时圈计算超时，请稍后重试（不影响主排程求解）。")

        # Fetch task result (0 credits)
        try:
            res_resp = await self.client.get(
                f"{self._base_url}/task/result",
                headers={"key": self._api_key},
                params={"taskId": task_id, "taskType": task_type},
                timeout=15,
            )
        except (httpx.TimeoutException, httpx.TransportError):
            raise QianyuError(502, "QIANYU_UNAVAILABLE", "获取千舆等时圈结果超时，请稍后重试。") from None

        if res_resp.status_code != 200:
            raise QianyuError(502, "QIANYU_UNAVAILABLE", f"获取千舆等时圈结果失败（HTTP {res_resp.status_code}）。")

        try:
            res_json = res_resp.json()
        except ValueError:
            raise QianyuError(502, "QIANYU_INVALID_RESPONSE", "千舆结果返回非 JSON 格式。") from None

        if res_json.get("code") != 0:
            msg = str(res_json.get("message") or "获取结果失败")
            raise QianyuError(502, "QIANYU_TASK_FAILED", f"千舆获取结果失败：{msg}")

        res_data = res_json.get("data") or {}
        result_payload = res_data.get("result") or {}
        rings = parse_polygon_rings(str(result_payload.get("polygon") or ""))
        if not rings:
            raise QianyuError(502, "QIANYU_INVALID_RESPONSE", "千舆等时圈未返回有效多边形坐标。")

        elapsed_ms = round((time.perf_counter() - t0) * 1000)
        mode_code = int(req.transport_mode_code)
        return {
            "task_id": task_id,
            "task_type": task_type,
            "origin_label": origin_name,
            "location": {
                "longitude": round(float(req.location.longitude), 6),
                "latitude": round(float(req.location.latitude), 6),
                "coordinate_system": "GCJ-02",
            },
            "travel_time_minutes": int(req.travel_time_minutes),
            "transport_mode_code": mode_code,
            "transport_mode_label": TRANSPORT_LABELS.get(mode_code, "驾车"),
            "smooth": bool(req.smooth),
            "exclude_water": bool(req.exclude_water),
            "queried_at": datetime.now(SHANGHAI_TZ).strftime("%Y-%m-%d %H:%M:%S %Z"),
            "execution_time_s": execution_time_s,
            "elapsed_ms": elapsed_ms,
            "polygons": rings,
            "ring_count": len(rings),
            "vertex_count": sum(len(r) for r in rings),
            "source": "AMAP_QIANYU_ISOCHRONE",
        }

    async def close(self) -> None:
        tasks = list(self._inflight.values())
        self._inflight.clear()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
