"""D5 & UX upgrade backend tests: DeepSeek extraction, AMap MCP grounding, and ORDER_UPDATE."""
import json
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from app.main import create_app
from app.services.settings import Settings

SCENARIOS = Path(__file__).resolve().parents[2] / "scenarios"


def _settings(**overrides) -> Settings:
    base = dict(
        scenario_dir=SCENARIOS,
        amap_web_key="test-web-key",
        amap_mcp_url="https://mcp.amap.com/mcp",
        llm_base_url="https://api.deepseek.com",
        llm_api_key="test-llm-key",
        llm_model="deepseek-chat",
        solver_workers=1,
    )
    base.update(overrides)
    return Settings(**base)


def _mock_transport(llm_payload: dict, mcp_pois: list[dict] | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.startswith("https://api.deepseek.com"):
            return httpx.Response(200, json={
                "choices": [{"message": {"content": json.dumps(llm_payload, ensure_ascii=False)}}]
            })
        if url.startswith("https://mcp.amap.com/mcp"):
            body = json.loads(request.content.decode())
            method = body.get("method")
            if method == "initialize":
                return httpx.Response(
                    200,
                    headers={"Mcp-Session-Id": "mcp-sid-1"},
                    json={"jsonrpc": "2.0", "id": body["id"], "result": {"serverInfo": {"name": "amap-mcp"}}},
                )
            if method == "tools/call":
                tool = body["params"]["name"]
                if tool == "maps_text_search":
                    return httpx.Response(200, json={
                        "jsonrpc": "2.0",
                        "id": body["id"],
                        "result": {"content": [{"type": "text", "text": json.dumps({"pois": mcp_pois or []})}]},
                    })
                return httpx.Response(200, json={
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {"content": [{"type": "text", "text": json.dumps({"results": []})}]},
                })
        return httpx.Response(404, json={"error": "unexpected"})
    return httpx.MockTransport(handler)


def test_parse_emergency_with_mcp_grounding_and_blocks_llm_coords():
    transport = _mock_transport(
        {
            "event_kind": "EMERGENCY_INSERT",
            "location_query": "花城汇南区",
            "task_name": "花城汇南区配电房抢修",
            "required_skills": ["HV"],
            "sla_minutes": 35,
            "service_minutes": 20,
            "longitude": 113.999999,  # LLM tries to fabricate coordinates; must be ignored!
            "latitude": 23.999999,
            "summary": "花城汇南区配电房高压抢修，35 分钟内到场。",
        },
        mcp_pois=[{
            "name": "花城汇南区",
            "address": "珠江新城花城大道89号",
            "adname": "天河区",
            "location": "113.324520,23.118210",
        }],
    )
    with TestClient(create_app(_settings(), transport=transport)) as client:
        res = client.post("/api/scenarios/gz_power_4x16/parse-event", json={
            "text": "花城汇南区配电房突发跳闸，35分钟内要高压组抢修",
            "effective_time": 600,
        })
        assert res.status_code == 200
        body = res.json()
        assert body["status"] == "READY_TO_CONFIRM"
        assert body["provenance"]["spatial_tool"] == "AMAP_MCP"
        assert body["provenance"]["llm_fabricated_coords_blocked"] is True
        assert body["draft"]["location"]["longitude"] == 113.32452
        assert body["draft"]["location"]["latitude"] == 23.11821
        assert body["draft"]["required_skills"] == ["HV"]
        assert body["draft"]["sla_minutes"] == 35


def test_parse_multi_candidate_address_and_missing_fields():
    transport = _mock_transport(
        {
            "event_kind": "EMERGENCY_INSERT",
            "location_query": "正佳广场",
            "required_skills": [],
            "sla_minutes": None,
            "summary": "正佳广场突发故障",
        },
        mcp_pois=[
            {"name": "正佳广场北门", "address": "天河路228号北门", "adname": "天河区", "location": "113.3271,23.1332"},
            {"name": "正佳广场南门", "address": "天河路228号南门", "adname": "天河区", "location": "113.3275,23.1318"},
        ],
    )
    with TestClient(create_app(_settings(), transport=transport)) as client:
        res = client.post("/api/scenarios/gz_power_4x16/parse-event", json={"text": "正佳广场附近停电了"})
        assert res.status_code == 200
        body = res.json()
        assert body["status"] == "NEEDS_CLARIFICATION"
        assert len(body["location_candidates"]) == 2
        assert "location_candidate" in body["missing_fields"]
        assert "required_skills" in body["missing_fields"]
        assert "sla_minutes" in body["missing_fields"]
        assert body["draft"]["location"] is None


def test_parse_team_unavailable_by_chinese_name():
    transport = _mock_transport({
        "event_kind": "TEAM_UNAVAILABLE",
        "team_ref": "天河一班",
        "summary": "天河一班抢修车故障暂时不可用",
    })
    with TestClient(create_app(_settings(), transport=transport)) as client:
        res = client.post("/api/scenarios/gz_power_4x16/parse-event", json={"text": "天河一班车坏了暂时不能派单"})
        assert res.status_code == 200
        body = res.json()
        assert body["status"] == "READY_TO_CONFIRM"
        assert body["draft"]["team_id"] == "T1"
        assert body["provenance"]["spatial_tool"] == "NONE"


def test_parse_graceful_error_when_llm_unconfigured():
    with TestClient(create_app(_settings(llm_base_url="", llm_api_key=""))) as client:
        res = client.post("/api/scenarios/gz_power_4x16/parse-event", json={"text": "珠江新城跳闸"})
        assert res.status_code == 503
        assert res.json()["code"] == "LLM_NOT_CONFIGURED"


def test_order_update_simulation_adoption_and_guardrails():
    with TestClient(create_app(_settings())) as client:
        # 1) Valid ORDER_UPDATE on pending order W5 (unlock & adjust service duration) -> simulate -> adopt
        sim = client.post("/api/scenarios/gz_power_4x14/simulate", json={
            "session_id": "S_edit1",
            "event_id": "EV_edit1",
            "effective_time": 600,
            "spatial_mode": "SIMULATED",
            "time_budget_seconds": 1,
            "base_schedule_version": 1,
            "event": {
                "kind": "ORDER_UPDATE",
                "order_id": "W5",
                "locked": False,
                "locked_team_id": None,
                "latest_arrival": 10800,
                "service_seconds": 1800,
            },
        })
        assert sim.status_code == 200
        bundle = sim.json()
        w5 = next(o for o in bundle["orders"] if o["id"] == "W5")
        assert w5["locked"] is False
        assert w5["service_seconds"] == 1800
        feasible = next(c for c in bundle["candidates"] if c["feasible"])
        adopt = client.post("/api/scenarios/gz_power_4x14/adopt", json={
            "session_id": "S_edit1",
            "event_id": "EV_edit1",
            "candidate_id": feasible["candidate_id"],
            "base_schedule_version": 1,
            "confirmed": True,
        })
        assert adopt.status_code == 200
        adopted_w5 = next(o for o in adopt.json()["orders"] if o["id"] == "W5")
        assert adopted_w5["locked"] is False
        assert adopted_w5["service_seconds"] == 1800

        # 2) Frozen order W1 (in progress at t=600) must be rejected with 422 ORDER_FROZEN
        bad_frozen = client.post("/api/scenarios/gz_power_4x14/simulate", json={
            "session_id": "S_edit1",
            "event_id": "EV_edit_frozen",
            "effective_time": 600,
            "spatial_mode": "SIMULATED",
            "time_budget_seconds": 1,
            "base_schedule_version": 2,
            "event": {
                "kind": "ORDER_UPDATE",
                "order_id": "W1",
                "locked": False,
                "locked_team_id": None,
                "latest_arrival": 9000,
                "service_seconds": 1200,
            },
        })
        assert bad_frozen.status_code == 422
        assert bad_frozen.json()["code"] == "ORDER_FROZEN"

        # 3) Invalid time window (latest_arrival < earliest_start=3600 for W5) rejected
        bad_window = client.post("/api/scenarios/gz_power_4x14/simulate", json={
            "session_id": "S_edit1",
            "event_id": "EV_edit_window",
            "effective_time": 600,
            "spatial_mode": "SIMULATED",
            "time_budget_seconds": 1,
            "base_schedule_version": 2,
            "event": {
                "kind": "ORDER_UPDATE",
                "order_id": "W5",
                "locked": False,
                "locked_team_id": None,
                "latest_arrival": 1800,
                "service_seconds": 1200,
            },
        })
        assert bad_window.status_code == 422
        assert bad_window.json()["code"] == "INVALID_ORDER_UPDATE"
