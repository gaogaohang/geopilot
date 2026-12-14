"""Tests for D6 Amap Qianyu Isochrone on-demand service & API."""
import asyncio
import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.services.settings import Settings
from app.spatial.qianyu import QianyuIsochroneService, parse_polygon_rings, point_in_polygons

SCENARIOS = Path(__file__).resolve().parents[2] / "scenarios"

# Simple square covering Tianhe / Zhujiang New Town (113.30..113.36, 23.10..23.15)
SQUARE_POLYGON = "113.30,23.10;113.36,23.10;113.36,23.15;113.30,23.15;113.30,23.10"


def test_polygon_parser_and_point_in_polygon():
    rings = parse_polygon_rings(f"{SQUARE_POLYGON}|113.40,23.10;113.42,23.10;113.42,23.12;113.40,23.10")
    assert len(rings) == 2
    assert point_in_polygons(113.328, 23.125, rings) is True
    assert point_in_polygons(113.41, 23.105, rings) is True
    assert point_in_polygons(113.20, 23.05, rings) is False


def test_isochrone_async_lifecycle_and_session_dedup():
    calls = {"submit": 0, "status": 0, "result": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("key") == "test-qianyu-key"
        path = request.url.path
        if path.endswith("/task/submit/isochrone"):
            calls["submit"] += 1
            body = json.loads(request.content.decode("utf-8"))
            assert body["request"]["transportModeCode"] == 5
            assert body["request"]["excludeWater"] is True
            assert body["requestId"].startswith("gp-iso-")
            return httpx.Response(
                200,
                json={"code": 0, "message": "success", "data": {"taskId": "task-123", "taskType": "ISOCHRONE_TASK"}},
            )
        if path.endswith("/task/status"):
            calls["status"] += 1
            if calls["status"] == 1:
                return httpx.Response(
                    200,
                    json={"code": 0, "message": "success", "data": {"taskId": "task-123", "status": 1, "percent": 20}},
                )
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "message": "success",
                    "data": {"taskId": "task-123", "status": 2, "statusName": "任务完成", "percent": 100, "executionTime": 3.4},
                },
            )
        if path.endswith("/task/result"):
            calls["result"] += 1
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "message": "success",
                    "data": {
                        "taskId": "task-123",
                        "status": 2,
                        "result": {"polygon": SQUARE_POLYGON, "polygonFormat": "lnglat_semicolon"},
                    },
                },
            )
        return httpx.Response(404)

    settings = Settings(SCENARIOS, qianyu_api_key="test-qianyu-key")
    app = create_app(settings, transport=httpx.MockTransport(handler))
    with TestClient(app) as client:
        # Speed up polling in test
        app.state.qianyu._poll_intervals = (0.0, 0.0, 0.0)
        payload = {
            "session_id": "sess-iso-1",
            "origin_label": "天河一班驻点",
            "location": {"longitude": 113.32452, "latitude": 23.13221, "coordinate_system": "GCJ-02"},
            "travel_time_minutes": 15,
            "transport_mode_code": 5,
            "smooth": True,
            "exclude_water": True,
            "target_point": {"longitude": 113.328, "latitude": 23.12, "coordinate_system": "GCJ-02"},
        }
        r1 = client.post("/api/scenarios/gz_power_4x16/isochrone", json=payload)
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["cached"] is False
        assert d1["task_id"] == "task-123"
        assert d1["vertex_count"] == 5
        assert d1["target_inside"] is True
        assert len(d1["covered_order_ids"]) >= 1
        assert "不单独作为全局排程有解或无解证明" in d1["disclaimer"]
        assert calls == {"submit": 1, "status": 2, "result": 1}

        # Second call with same parameters in same session must reuse cache (0 credits, 0 upstream submit)
        r2 = client.post(
            "/api/scenarios/gz_power_4x16/isochrone",
            json={**payload, "target_point": {"longitude": 113.15, "latitude": 23.02, "coordinate_system": "GCJ-02"}},
        )
        assert r2.status_code == 200
        d2 = r2.json()
        assert d2["cached"] is True
        assert d2["target_inside"] is False
        assert "0 积分" in d2["credits_note"]
        assert calls["submit"] == 1


def test_isochrone_concurrent_coalescing():
    submits = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal submits
        if request.url.path.endswith("/task/submit/isochrone"):
            submits += 1
            await asyncio.sleep(0.02)
            return httpx.Response(200, json={"code": 0, "data": {"taskId": "t-conc", "taskType": "ISOCHRONE_TASK"}})
        if request.url.path.endswith("/task/status"):
            return httpx.Response(200, json={"code": 0, "data": {"taskId": "t-conc", "status": 2, "executionTime": 1.1}})
        return httpx.Response(200, json={"code": 0, "data": {"taskId": "t-conc", "status": 2, "result": {"polygon": SQUARE_POLYGON}}})

    class DummyScenario:
        id = "gz_power_4x16"
        orders = []

    class DummyLoc:
        longitude = 113.32452
        latitude = 23.13221

    class DummyReq:
        session_id = "sess-conc"
        origin_label = "T1"
        location = DummyLoc()
        travel_time_minutes = 15
        transport_mode_code = 5
        smooth = True
        exclude_water = True
        target_point = None

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            svc = QianyuIsochroneService("key-secret", "https://aicloud.amap.com/rest/api/qianyu", client, poll_intervals=(0.01,))
            a, b = await asyncio.gather(svc.query(DummyScenario(), DummyReq()), svc.query(DummyScenario(), DummyReq()))
            return a, b

    a, b = asyncio.run(run())
    assert submits == 1
    assert {a["cached"], b["cached"]} == {False, True}


def test_isochrone_failures_do_not_cache_and_never_block_dispatch():
    attempt = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempt
        if request.url.path.endswith("/task/submit/isochrone"):
            attempt += 1
            if attempt == 1:
                return httpx.Response(200, json={"code": 40003, "message": "账户积分不足"})
            return httpx.Response(200, json={"code": 0, "data": {"taskId": "t-retry", "taskType": "ISOCHRONE_TASK"}})
        if request.url.path.endswith("/task/status"):
            return httpx.Response(200, json={"code": 0, "data": {"taskId": "t-retry", "status": 3, "errorMessage": "路网范围异常"}})
        return httpx.Response(404)

    settings = Settings(SCENARIOS, qianyu_api_key="test-qianyu-key")
    app = create_app(settings, transport=httpx.MockTransport(handler))
    with TestClient(app) as client:
        app.state.qianyu._poll_intervals = (0.0,)
        req = {
            "session_id": "sess-fail",
            "origin_label": "天河一班",
            "location": {"longitude": 113.32452, "latitude": 23.13221, "coordinate_system": "GCJ-02"},
            "travel_time_minutes": 15,
        }
        r1 = client.post("/api/scenarios/gz_power_4x16/isochrone", json=req)
        assert r1.status_code == 429
        assert r1.json()["code"] == "QIANYU_QUOTA"

        # Retry is allowed because failure was not cached
        r2 = client.post("/api/scenarios/gz_power_4x16/isochrone", json=req)
        assert r2.status_code == 502
        assert r2.json()["code"] == "QIANYU_TASK_FAILED"
        assert "test-qianyu-key" not in r2.text

        # Main solver still works completely unblocked
        sim = client.post(
            "/api/scenarios/gz_power_4x16/simulate",
            json={
                "session_id": "sess-fail",
                "event_id": "evt-unblocked",
                "effective_time": 600,
                "spatial_mode": "SIMULATED",
                "time_budget_seconds": 1,
                "event": {"kind": "TEAM_UNAVAILABLE", "team_id": "T4"},
            },
        )
        assert sim.status_code == 200
        assert len(sim.json()["candidates"]) == 3


def test_isochrone_unconfigured_degrades_gracefully():
    app = create_app(Settings(SCENARIOS, qianyu_api_key=""))
    with TestClient(app) as client:
        r = client.post(
            "/api/scenarios/gz_power_4x16/isochrone",
            json={
                "session_id": "sess-empty",
                "origin_label": "天河一班",
                "location": {"longitude": 113.32452, "latitude": 23.13221, "coordinate_system": "GCJ-02"},
                "travel_time_minutes": 15,
            },
        )
        assert r.status_code == 503
        assert r.json()["code"] == "QIANYU_NOT_CONFIGURED"
