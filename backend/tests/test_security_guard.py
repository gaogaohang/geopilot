"""Tests for public-demo security guards: credit caps, rate limits, and optional demo token."""
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from app.main import create_app
from app.services.settings import Settings

SCENARIOS = Path(__file__).resolve().parents[2] / "scenarios"
SQUARE_POLY = "113.30,23.10;113.36,23.10;113.36,23.15;113.30,23.15;113.30,23.10"


def test_qianyu_new_call_cap_blocks_excess_while_preserving_cached_replays():
    submits = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal submits
        if request.url.path.endswith("/task/submit/isochrone"):
            submits += 1
            return httpx.Response(200, json={"code": 0, "data": {"taskId": f"t-{submits}", "taskType": "ISOCHRONE_TASK"}})
        if request.url.path.endswith("/task/status"):
            return httpx.Response(200, json={"code": 0, "data": {"taskId": "t-1", "status": 2, "executionTime": 1.0}})
        return httpx.Response(200, json={"code": 0, "data": {"taskId": "t-1", "status": 2, "result": {"polygon": SQUARE_POLY}}})

    settings = Settings(SCENARIOS, qianyu_api_key="key-1", isochrone_max_new_calls=1)
    app = create_app(settings, transport=httpx.MockTransport(handler))
    with TestClient(app) as client:
        app.state.qianyu._poll_intervals = (0.0,)
        req_a = {
            "session_id": "s-cap",
            "origin_label": "T1",
            "location": {"longitude": 113.32452, "latitude": 23.13221, "coordinate_system": "GCJ-02"},
            "travel_time_minutes": 15,
        }
        r1 = client.post("/api/scenarios/gz_power_4x16/isochrone", json=req_a)
        assert r1.status_code == 200
        assert r1.json()["cached"] is False

        # Same params must still reuse cache (0 credits) even after cap is reached
        r_cached = client.post("/api/scenarios/gz_power_4x16/isochrone", json=req_a)
        assert r_cached.status_code == 200
        assert r_cached.json()["cached"] is True

        # New distinct params exceed cap=1 and must be rejected with 429 QIANYU_QUOTA
        r_blocked = client.post("/api/scenarios/gz_power_4x16/isochrone", json={**req_a, "travel_time_minutes": 20})
        assert r_blocked.status_code == 429
        assert r_blocked.json()["code"] == "QIANYU_QUOTA"
        assert submits == 1


def test_parse_event_rate_limit_blocks_excess_requests():
    settings = Settings(SCENARIOS, parse_rate_limit_per_min=2)
    app = create_app(settings)
    with TestClient(app) as client:
        # First 2 calls pass rate limiter (hit 503 LLM_NOT_CONFIGURED since no LLM key)
        for _ in range(2):
            r = client.post("/api/scenarios/gz_power_4x16/parse-event", json={"text": "天河一班故障"})
            assert r.status_code == 503
        # 3rd call within 60s hits rate limit 429
        r3 = client.post("/api/scenarios/gz_power_4x16/parse-event", json={"text": "天河一班故障"})
        assert r3.status_code == 429
        assert r3.json()["code"] == "RATE_LIMITED"


def test_optional_demo_token_protects_paid_endpoints_only():
    settings = Settings(SCENARIOS, demo_token="contest-secret-token")
    app = create_app(settings)
    with TestClient(app) as client:
        # SIMULATED solve stays open without token
        sim_ok = client.post(
            "/api/scenarios/gz_power_4x16/simulate",
            json={
                "session_id": "s-open",
                "event_id": "evt-sim-1",
                "effective_time": 600,
                "spatial_mode": "SIMULATED",
                "time_budget_seconds": 1,
                "event": {"kind": "TEAM_UNAVAILABLE", "team_id": "T4"},
            },
        )
        assert sim_ok.status_code == 200

        # AMAP_LIVE, parse-event, isochrone require token
        live_denied = client.post(
            "/api/scenarios/gz_power_4x16/simulate",
            json={
                "session_id": "s-open",
                "event_id": "evt-live-1",
                "effective_time": 600,
                "spatial_mode": "AMAP_LIVE",
                "time_budget_seconds": 1,
                "event": {"kind": "TEAM_UNAVAILABLE", "team_id": "T4"},
            },
        )
        assert live_denied.status_code == 401
        assert live_denied.json()["code"] == "DEMO_TOKEN_REQUIRED"

        parse_denied = client.post("/api/scenarios/gz_power_4x16/parse-event", json={"text": "花城汇跳闸"})
        assert parse_denied.status_code == 401

        iso_denied = client.post(
            "/api/scenarios/gz_power_4x16/isochrone",
            json={
                "session_id": "s-open",
                "origin_label": "T1",
                "location": {"longitude": 113.32452, "latitude": 23.13221, "coordinate_system": "GCJ-02"},
                "travel_time_minutes": 15,
            },
        )
        assert iso_denied.status_code == 401

        # Providing valid token passes auth guard (reaches 503 QIANYU_NOT_CONFIGURED)
        iso_authed = client.post(
            "/api/scenarios/gz_power_4x16/isochrone",
            headers={"X-GeoPilot-Token": "contest-secret-token"},
            json={
                "session_id": "s-open",
                "origin_label": "T1",
                "location": {"longitude": 113.32452, "latitude": 23.13221, "coordinate_system": "GCJ-02"},
                "travel_time_minutes": 15,
            },
        )
        assert iso_authed.status_code == 503
        assert iso_authed.json()["code"] == "QIANYU_NOT_CONFIGURED"


def test_parse_event_caches_identical_text_and_enforces_global_new_call_cap():
    llm_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal llm_calls
        if request.url.path.endswith("/chat/completions"):
            llm_calls += 1
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "content": (
                                    '{"event_kind":"TEAM_UNAVAILABLE","team_ref":"天河一班",'
                                    '"summary":"天河一班临时不可用"}'
                                )
                            }
                        }
                    ]
                },
            )
        return httpx.Response(404)

    settings = Settings(
        SCENARIOS,
        llm_base_url="https://mock-llm.local/v1",
        llm_api_key="mock-key",
        llm_model="mock-model",
        parse_max_new_calls=1,
    )
    app = create_app(settings, transport=httpx.MockTransport(handler))
    with TestClient(app) as client:
        r1 = client.post(
            "/api/scenarios/gz_power_4x16/parse-event",
            json={"text": "天河一班抢修车辆突发故障，当前任务完成后暂时不可用", "effective_time": 600},
        )
        assert r1.status_code == 200
        assert r1.json()["provenance"]["cached"] is False
        assert llm_calls == 1

        # Same text (even with extra spaces) must hit 0-cost memory cache even after cap=1 is reached
        r2 = client.post(
            "/api/scenarios/gz_power_4x16/parse-event",
            json={"text": "  天河一班抢修车辆突发故障，当前任务完成后暂时不可用  ", "effective_time": 600},
        )
        assert r2.status_code == 200
        assert r2.json()["provenance"]["cached"] is True
        assert llm_calls == 1

        # New distinct text must be blocked by global cap=1 without calling upstream LLM
        r3 = client.post(
            "/api/scenarios/gz_power_4x16/parse-event",
            json={"text": "珠江二班临时不可用", "effective_time": 600},
        )
        assert r3.status_code == 429
        assert r3.json()["code"] == "LLM_QUOTA_PROTECTED"
        assert llm_calls == 1

