"""Natural-language event extraction (DeepSeek OpenAI-compatible) + AMap official MCP grounding.

Strict separation of responsibilities:
- LLM only extracts structured intent (event_kind, location_query, skills, SLA, service duration, team reference).
- Coordinates are NEVER accepted from LLM output; GCJ-02 coordinates come strictly from AMap official MCP Server.
"""
from __future__ import annotations

import copy
import json
import re
import time
from typing import Any

import httpx

from app.domain.events import ParseEventRequest
from app.spatial.amap import KeyLimiter, shared_limiter

VALID_SKILLS = {"HV", "LV", "METER"}
GZ_LNG_MIN, GZ_LNG_MAX = 112.8, 114.0
GZ_LAT_MIN, GZ_LAT_MAX = 22.5, 24.0


class AgentError(Exception):
    def __init__(self, status: int, code: str, message: str):
        self.status, self.code, self.message = status, code, message
        super().__init__(message)


def _parse_mcp_envelope(content_type: str, body: str) -> dict[str, Any]:
    if "text/event-stream" in content_type.lower():
        for line in body.splitlines():
            if line.startswith("data:"):
                payload = line[5:].strip()
                if payload:
                    return json.loads(payload)
        raise ValueError("missing SSE data")
    return json.loads(body)


def _valid_gz_coord(lng: float, lat: float) -> bool:
    return GZ_LNG_MIN <= lng <= GZ_LNG_MAX and GZ_LAT_MIN <= lat <= GZ_LAT_MAX


def _parse_location_str(value: str) -> tuple[float, float] | None:
    parts = value.strip().split(",")
    if len(parts) != 2:
        return None
    try:
        lng, lat = float(parts[0]), float(parts[1])
    except ValueError:
        return None
    return (round(lng, 6), round(lat, 6)) if _valid_gz_coord(lng, lat) else None


def _extract_candidates_from_tool_result(result: dict[str, Any], fallback_name: str) -> list[dict[str, Any]]:
    """Parse AMap official MCP maps_text_search / maps_geo tool responses into GCJ-02 candidates."""
    raw_items: list[dict[str, Any]] = []
    content = result.get("content")
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict) and isinstance(block.get("text"), str):
                text = block["text"].strip()
                if not text:
                    continue
                try:
                    parsed = json.loads(text)
                    if isinstance(parsed, dict):
                        raw_items.append(parsed)
                    elif isinstance(parsed, list):
                        raw_items.extend(x for x in parsed if isinstance(x, dict))
                except ValueError:
                    # Fallback regex if MCP returns plain text lines with coordinates
                    for match in re.finditer(r"(11[23]\.\d+)\s*,\s*(2[23]\.\d+)", text):
                        raw_items.append({"name": fallback_name, "address": fallback_name, "location": match.group(0)})
    elif isinstance(result, dict):
        raw_items.append(result)

    candidates: list[dict[str, Any]] = []
    seen: set[tuple[float, float]] = set()

    def push(name: str, address: str, loc_str: str) -> None:
        coords = _parse_location_str(loc_str)
        if not coords or coords in seen:
            return
        seen.add(coords)
        candidates.append({
            "name": name.strip() or fallback_name,
            "address": address.strip() or name.strip() or fallback_name,
            "longitude": coords[0],
            "latitude": coords[1],
            "coordinate_system": "GCJ-02",
        })

    for item in raw_items:
        pois = item.get("pois")
        if isinstance(pois, list):
            for poi in pois:
                if not isinstance(poi, dict):
                    continue
                loc = str(poi.get("location") or "")
                pname = str(poi.get("name") or fallback_name)
                paddr = str(poi.get("address") or "")
                district = str(poi.get("adname") or poi.get("district") or "")
                full_addr = f"{district} · {paddr}" if district and paddr and district not in paddr else (paddr or district or pname)
                push(pname, full_addr, loc)
        results = item.get("results") or item.get("geocodes")
        if isinstance(results, list):
            for geo in results:
                if not isinstance(geo, dict):
                    continue
                loc = str(geo.get("location") or "")
                gaddr = str(geo.get("formatted_address") or geo.get("address") or fallback_name)
                district = str(geo.get("district") or "")
                full_addr = f"{district} · {gaddr}" if district and district not in gaddr else gaddr
                push(fallback_name, full_addr, loc)
        if isinstance(item.get("location"), str):
            push(str(item.get("name") or fallback_name), str(item.get("address") or fallback_name), item["location"])

    return candidates[:5]


class AmapMcpClient:
    """Streamable HTTP client for AMap Official MCP Server sharing the Key rate limiter."""

    def __init__(self, mcp_url: str, api_key: str, client: httpx.AsyncClient, *, limiter: KeyLimiter | None = None):
        self._url = mcp_url.rstrip("?")
        self._key = api_key
        self.client = client
        self.limiter = limiter or shared_limiter(api_key)

    def _endpoint(self) -> str:
        sep = "&" if "?" in self._url else "?"
        return f"{self._url}{sep}key={self._key}"

    async def _post(self, payload: dict[str, Any], session_id: str | None = None) -> tuple[dict[str, Any], str | None]:
        if not self._key:
            raise AgentError(503, "MCP_NOT_CONFIGURED", "服务端未配置 AMAP_WEB_KEY，无法调用高德 MCP 地理编码。")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if session_id:
            headers["Mcp-Session-Id"] = session_id
        try:
            async with self.limiter.slot():
                resp = await self.client.post(self._endpoint(), json=payload, headers=headers, timeout=15)
        except (httpx.TimeoutException, httpx.TransportError):
            raise AgentError(502, "MCP_UNAVAILABLE", "高德官方 MCP 服务连接超时或不可用，请改用地图选点或稍后重试。") from None
        if resp.status_code != 200:
            raise AgentError(502, "MCP_UNAVAILABLE", f"高德官方 MCP 返回异常状态（HTTP {resp.status_code}）。")
        try:
            data = _parse_mcp_envelope(resp.headers.get("content-type", "application/json"), resp.text)
        except ValueError:
            raise AgentError(502, "MCP_UNAVAILABLE", "高德官方 MCP 返回了无法解析的响应。") from None
        if "error" in data:
            raise AgentError(502, "MCP_UNAVAILABLE", "高德官方 MCP 工具调用失败，请稍后重试或使用地图选点。")
        new_sid = resp.headers.get("mcp-session-id") or resp.headers.get("Mcp-Session-Id") or session_id
        return data, new_sid

    async def search_location(self, query: str, city: str = "广州") -> list[dict[str, Any]]:
        init_payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "geopilot-backend", "version": "0.2.0"},
            },
        }
        _, sid = await self._post(init_payload)

        # Primary: POI text search in Guangzhou
        text_resp, sid = await self._post({
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "maps_text_search",
                "arguments": {"keywords": query, "city": city, "citylimit": True},
            },
        }, session_id=sid)
        candidates = _extract_candidates_from_tool_result(text_resp.get("result") or {}, query)
        if candidates:
            return candidates

        # Fallback: structured geocoding
        geo_resp, _ = await self._post({
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "maps_geo",
                "arguments": {"address": query if city in query else f"{city}{query}", "city": city},
            },
        }, session_id=sid)
        return _extract_candidates_from_tool_result(geo_resp.get("result") or {}, query)


class EventParserService:
    """Orchestrates strict JSON intent extraction via DeepSeek + GCJ-02 grounding via AMap MCP."""

    def __init__(self, *, llm_base_url: str, llm_api_key: str, llm_model: str,
                 mcp_client: AmapMcpClient, client: httpx.AsyncClient,
                 max_new_calls: int = 60, cache_ttl_seconds: int = 3600):
        self._base_url = llm_base_url.rstrip("/")
        self._api_key = llm_api_key
        self._model = llm_model or "deepseek-chat"
        self.mcp = mcp_client
        self.client = client
        self._max_new_calls = max(1, int(max_new_calls))
        self._cache_ttl = max(60, int(cache_ttl_seconds))
        self._new_calls_used = 0
        self._cache: dict[tuple[str, str, int], tuple[float, dict[str, Any]]] = {}

    async def _extract_intent(self, text: str, team_roster: list[tuple[str, str]]) -> dict[str, Any]:
        if not self._base_url or not self._api_key:
            raise AgentError(
                503,
                "LLM_NOT_CONFIGURED",
                "服务端尚未配置 LLM_BASE_URL 或 LLM_API_KEY；请先使用下方结构化表单或地图选点推演。",
            )
        if self._new_calls_used >= self._max_new_calls:
            raise AgentError(
                429,
                "LLM_QUOTA_PROTECTED",
                f"当前演示实例已达到自然语言新解析保护上限（{self._max_new_calls} 次），已冻结新增大模型消耗；"
                "预设示例仍可 0 成本复用，也可直接使用下方结构化表单或地图选点推演。",
            )
        self._new_calls_used += 1
        roster_text = "、".join(f"{tid}({tname})" for tid, tname in team_roster)
        system_prompt = (
            "你是广州城市电力运维突发事件结构化解析器。只输出严格 JSON 对象，不要输出 Markdown 或额外解释。\n"
            f"当前班组列表：{roster_text}。\n"
            "合法技能枚举：HV（高压）、LV（低压）、METER（表计）。\n"
            "输出 JSON 字段（未知字段填 null 或空数组，禁止编造坐标、经纬度、行驶耗时或排程）：\n"
            "{\n"
            '  "event_kind": "EMERGENCY_INSERT" | "TEAM_UNAVAILABLE" | "UNKNOWN",\n'
            '  "location_query": "广州地点或地标关键词，仅在紧急插单时填写，否则 null",\n'
            '  "task_name": "简短故障/任务名，如 花城汇配电房抢修，未知为 null",\n'
            '  "required_skills": ["HV"|"LV"|"METER"],\n'
            '  "sla_minutes": 整数(1-240)或 null,\n'
            '  "service_minutes": 整数(1-240)或 null,\n'
            '  "team_ref": "班组ID或名称，仅人员不可用时填写，否则 null",\n'
            '  "summary": "一句话中文摘要"\n'
            "}"
        )
        url = self._base_url if self._base_url.endswith("/chat/completions") else f"{self._base_url}/chat/completions"
        try:
            resp = await self.client.post(
                url,
                headers={"Authorization": f"Bearer {self._api_key}", "Content-Type": "application/json"},
                json={
                    "model": self._model,
                    "temperature": 0,
                    "response_format": {"type": "json_object"},
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": text},
                    ],
                },
                timeout=20,
            )
        except (httpx.TimeoutException, httpx.TransportError):
            raise AgentError(502, "LLM_UNAVAILABLE", "大模型解析超时或网络不可用，请稍后重试或改用结构化表单。") from None
        if resp.status_code != 200:
            raise AgentError(502, "LLM_UNAVAILABLE", f"大模型服务返回异常（HTTP {resp.status_code}），请检查配置或稍后重试。")
        try:
            envelope = resp.json()
            raw_content = envelope["choices"][0]["message"]["content"]
            # Strip accidental markdown code fences if a provider ignores response_format
            cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", str(raw_content).strip())
            parsed = json.loads(cleaned)
            if not isinstance(parsed, dict):
                raise ValueError("not dict")
            return parsed
        except (KeyError, IndexError, ValueError, TypeError):
            raise AgentError(422, "LLM_INVALID_RESPONSE", "模型返回非预期 JSON 结构，已拒绝解析，请改写描述或用表单输入。") from None

    async def parse(self, scenario, request: ParseEventRequest) -> dict[str, Any]:
        norm_text = " ".join(request.text.strip().split())
        cache_key = (scenario.id, norm_text, int(request.effective_time))
        now = time.monotonic()
        hit = self._cache.get(cache_key)
        if hit is not None:
            ts, cached_payload = hit
            if now - ts <= self._cache_ttl:
                out = copy.deepcopy(cached_payload)
                out.setdefault("provenance", {})["cached"] = True
                return out
            self._cache.pop(cache_key, None)

        result = await self._parse_uncached(scenario, request)
        result.setdefault("provenance", {})["cached"] = False
        if len(self._cache) >= 128:
            oldest_key = min(self._cache.items(), key=lambda kv: kv[1][0])[0]
            self._cache.pop(oldest_key, None)
        self._cache[cache_key] = (now, copy.deepcopy(result))
        return result

    async def _parse_uncached(self, scenario, request: ParseEventRequest) -> dict[str, Any]:
        roster = [(t.id, t.name) for t in scenario.teams]
        raw = await self._extract_intent(request.text, roster)

        # Hard guardrail: strip any LLM-fabricated coordinates or routes
        fabricated_coords_blocked = any(k in raw and raw[k] is not None for k in ("longitude", "latitude", "location", "coordinates", "routes"))
        kind = str(raw.get("event_kind") or "UNKNOWN").upper()
        if kind not in {"EMERGENCY_INSERT", "TEAM_UNAVAILABLE"}:
            kind = "UNKNOWN"

        summary = str(raw.get("summary") or "").strip() or "已提取事件意图，请核对下方字段后推演。"
        missing_fields: list[str] = []
        questions: list[str] = []
        location_candidates: list[dict[str, Any]] = []
        spatial_tool = "NONE"

        if kind == "TEAM_UNAVAILABLE":
            team_ref = str(raw.get("team_ref") or "").strip()
            matched_id = None
            for tid, tname in roster:
                if team_ref and (team_ref.upper() == tid.upper() or team_ref in tname or tname in team_ref):
                    matched_id = tid
                    break
            if not matched_id:
                missing_fields.append("team_id")
                questions.append("请明确不可用的运维班组（如：天河一班 / T1、珠江二班 / T2）。")
            return {
                "status": "READY_TO_CONFIRM" if not missing_fields else "NEEDS_CLARIFICATION",
                "event_kind": "TEAM_UNAVAILABLE",
                "summary": summary,
                "draft": {
                    "kind": "TEAM_UNAVAILABLE",
                    "team_id": matched_id,
                    "effective_time": request.effective_time,
                },
                "location_candidates": [],
                "missing_fields": missing_fields,
                "questions": questions,
                "provenance": {
                    "llm_model": self._model,
                    "spatial_tool": spatial_tool,
                    "llm_fabricated_coords_blocked": fabricated_coords_blocked,
                },
            }

        if kind == "EMERGENCY_INSERT":
            loc_query = str(raw.get("location_query") or "").strip()
            task_name = str(raw.get("task_name") or "").strip()
            raw_skills = raw.get("required_skills") or []
            skills = [s for s in (raw_skills if isinstance(raw_skills, list) else []) if isinstance(s, str) and s.upper() in VALID_SKILLS]
            skills = list(dict.fromkeys(s.upper() for s in skills))

            sla_raw = raw.get("sla_minutes")
            sla_min = int(sla_raw) if isinstance(sla_raw, (int, float)) and not isinstance(sla_raw, bool) and 1 <= int(sla_raw) <= 240 else None
            srv_raw = raw.get("service_minutes")
            srv_min = int(srv_raw) if isinstance(srv_raw, (int, float)) and not isinstance(srv_raw, bool) and 1 <= int(srv_raw) <= 240 else 20

            selected_location = None
            resolved_address = loc_query
            if not loc_query:
                missing_fields.append("location")
                questions.append("请补充突发事件在广州的具体位置或地标（或直接使用「地图选点」）。")
            else:
                spatial_tool = "AMAP_MCP"
                location_candidates = await self.mcp.search_location(loc_query, city="广州")
                if len(location_candidates) == 1:
                    c0 = location_candidates[0]
                    selected_location = {"longitude": c0["longitude"], "latitude": c0["latitude"], "coordinate_system": "GCJ-02"}
                    resolved_address = c0["address"]
                    task_name = task_name or f"{c0['name']}紧急抢修"
                elif len(location_candidates) > 1:
                    missing_fields.append("location_candidate")
                    questions.append(f"高德 MCP 为「{loc_query}」找到 {len(location_candidates)} 个广州候选地点，请点选精确位置。")
                else:
                    missing_fields.append("location")
                    questions.append(f"高德 MCP 未在广州找到「{loc_query}」的有效坐标，请补充更具体路名或点击「地图选点」。")

            if not skills:
                missing_fields.append("required_skills")
                questions.append("请确认所需技能（HV 高压 / LV 低压 / METER 表计）。")
            if sla_min is None:
                missing_fields.append("sla_minutes")
                questions.append("请补充紧急响应时限 SLA（例如 35 分钟内到达）。")

            return {
                "status": "READY_TO_CONFIRM" if not missing_fields else "NEEDS_CLARIFICATION",
                "event_kind": "EMERGENCY_INSERT",
                "summary": summary,
                "draft": {
                    "kind": "EMERGENCY_INSERT",
                    "name": task_name or (f"{loc_query}紧急抢修" if loc_query else "突发抢修工单"),
                    "address": resolved_address,
                    "location": selected_location,
                    "required_skills": skills,
                    "sla_minutes": sla_min,
                    "service_minutes": srv_min,
                    "effective_time": request.effective_time,
                },
                "location_candidates": location_candidates,
                "missing_fields": missing_fields,
                "questions": questions,
                "provenance": {
                    "llm_model": self._model,
                    "spatial_tool": spatial_tool,
                    "llm_fabricated_coords_blocked": fabricated_coords_blocked,
                },
            }

        return {
            "status": "NEEDS_CLARIFICATION",
            "event_kind": "UNKNOWN",
            "summary": summary,
            "draft": None,
            "location_candidates": [],
            "missing_fields": ["event_kind"],
            "questions": ["未识别出明确的调度事件类型，请说明是「紧急抢修插单」（含广州地点、技能与时限）还是「某运维班组临时不可用」。"],
            "provenance": {
                "llm_model": self._model,
                "spatial_tool": "NONE",
                "llm_fabricated_coords_blocked": fabricated_coords_blocked,
            },
        }
