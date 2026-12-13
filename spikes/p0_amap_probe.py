#!/usr/bin/env python3
"""
P0-02 & P0-03 高德 Web 服务 API 与官方 MCP Server 脱敏探测脚本（零第三方依赖）

用法：
  1. 复制 .env.example 为 .env，填入 AMAP_WEB_KEY
  2. 运行：python3 spikes/p0_amap_probe.py

安全声明：
  - 仅从本地 .env 或环境变量读取 AMAP_WEB_KEY
  - 所有终端输出均严格脱敏，绝不打印密钥或带 key 的 URL
  - 不持久化高德原始返回数据到本地文件
  - 内置请求间隔（0.6s，<= 1.7 QPS），严格低于个人开发者 3 QPS 限额
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any


ROOT_DIR = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT_DIR / ".env"
MIN_INTERVAL_SECONDS = 0.65

# 广州公开坐标（GCJ-02，与 GEOPILOT_MASTER.md 5.2 一致）
POINTS = {
    "P1_珠江新城附近": "113.324520,23.105350",
    "P2_体育西附近": "113.330000,23.130000",
    "P3_天河公园附近": "113.361990,23.124630",
}


def load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v


def sanitize(text: str, secret: str) -> str:
    if not secret:
        return text
    return text.replace(secret, "***REDACTED***")


def http_get_json(base_url: str, params: dict[str, str], secret: str, timeout: float = 10.0) -> tuple[dict[str, Any], float]:
    query = urllib.parse.urlencode(params)
    full_url = f"{base_url}?{query}"
    req = urllib.request.Request(full_url, method="GET")
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            elapsed_ms = (time.perf_counter() - t0) * 1000
            return json.loads(body), elapsed_ms
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code}: {sanitize(body[:300], secret)}") from None
    except Exception as exc:
        raise RuntimeError(sanitize(str(exc), secret)) from None


def probe_distance_matrix(api_key: str) -> dict[str, Any]:
    print("\n=== [1/3] 探测 /v3/distance 批量驾车耗时矩阵（正向 + 反向） ===")
    url = "https://restapi.amap.com/v3/distance"

    # 正向：P1, P2 -> P3（单次批量请求）
    fwd_data, fwd_ms = http_get_json(
        url,
        {
            "key": api_key,
            "origins": f"{POINTS['P1_珠江新城附近']}|{POINTS['P2_体育西附近']}",
            "destination": POINTS["P3_天河公园附近"],
            "type": "1",
        },
        secret=api_key,
    )
    print(f"正向批量 (P1,P2 -> P3): {fwd_ms:.0f} ms | status={fwd_data.get('status')} | infocode={fwd_data.get('infocode')} | info={fwd_data.get('info')}")
    for item in fwd_data.get("results", []):
        print(f"  origin_id={item.get('origin_id')} dest_id={item.get('dest_id')} distance={item.get('distance')}m duration={item.get('duration')}s")

    time.sleep(MIN_INTERVAL_SECONDS)

    # 反向：P3 -> P1（验证有向差异）
    rev_data, rev_ms = http_get_json(
        url,
        {
            "key": api_key,
            "origins": POINTS["P3_天河公园附近"],
            "destination": POINTS["P1_珠江新城附近"],
            "type": "1",
        },
        secret=api_key,
    )
    print(f"反向查询 (P3 -> P1):    {rev_ms:.0f} ms | status={rev_data.get('status')} | infocode={rev_data.get('infocode')} | info={rev_data.get('info')}")
    for item in rev_data.get("results", []):
        print(f"  origin_id={item.get('origin_id')} dest_id={item.get('dest_id')} distance={item.get('distance')}m duration={item.get('duration')}s")

    fwd_p1 = fwd_data.get("results", [{}])[0] if fwd_data.get("results") else {}
    rev_p1 = rev_data.get("results", [{}])[0] if rev_data.get("results") else {}
    asymmetric = (fwd_p1.get("distance") != rev_p1.get("distance")) or (fwd_p1.get("duration") != rev_p1.get("duration"))
    print(f"有向性检查 (P1->P3 vs P3->P1): {'存在有向差异' if asymmetric else '当前两点正反向数值一致（不代表全图对称）'}")

    return {
        "ok": fwd_data.get("status") == "1" and rev_data.get("status") == "1",
        "fwd_infocode": fwd_data.get("infocode"),
        "rev_infocode": rev_data.get("infocode"),
        "fwd_ms": round(fwd_ms, 1),
        "rev_ms": round(rev_ms, 1),
    }


def probe_driving_route(api_key: str) -> dict[str, Any]:
    print("\n=== [2/3] 探测 /v5/direction/driving 路径规划 2.0（路线几何） ===")
    url = "https://restapi.amap.com/v5/direction/driving"
    data, elapsed_ms = http_get_json(
        url,
        {
            "key": api_key,
            "origin": POINTS["P1_珠江新城附近"],
            "destination": POINTS["P3_天河公园附近"],
            "show_fields": "cost,polyline",
        },
        secret=api_key,
    )
    paths = data.get("route", {}).get("paths", [])
    polyline_points = 0
    first_summary = {}
    if paths:
        p0 = paths[0]
        steps = p0.get("steps", [])
        for step in steps:
            poly = step.get("polyline", "")
            if poly:
                polyline_points += len(poly.split(";"))
        first_summary = {
            "distance_m": p0.get("distance"),
            "duration_s": p0.get("cost", {}).get("duration"),
            "steps": len(steps),
            "polyline_points": polyline_points,
        }
    print(f"路径规划 2.0: {elapsed_ms:.0f} ms | status={data.get('status')} | infocode={data.get('infocode')} | info={data.get('info')}")
    if first_summary:
        print(f"  首条路线摘要: {first_summary}")
    return {
        "ok": data.get("status") == "1" and bool(paths),
        "infocode": data.get("infocode"),
        "elapsed_ms": round(elapsed_ms, 1),
        "summary": first_summary,
    }


def _parse_mcp_response(content_type: str, body: str) -> dict[str, Any]:
    if "text/event-stream" in content_type.lower():
        for line in body.splitlines():
            if line.startswith("data:"):
                payload = line[len("data:") :].strip()
                if payload:
                    return json.loads(payload)
        raise RuntimeError(f"SSE 响应中未找到 JSON data 行: {body[:200]}")
    return json.loads(body)


def _mcp_post(endpoint: str, payload: dict[str, Any], secret: str, session_id: str | None = None, timeout: float = 15.0) -> tuple[dict[str, Any], str | None, float]:
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    if session_id:
        headers["Mcp-Session-Id"] = session_id
    req = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            elapsed_ms = (time.perf_counter() - t0) * 1000
            new_sid = resp.headers.get("Mcp-Session-Id") or resp.headers.get("mcp-session-id") or session_id
            ct = resp.headers.get("Content-Type", "application/json")
            return _parse_mcp_response(ct, raw), new_sid, elapsed_ms
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"MCP HTTP {exc.code}: {sanitize(body[:300], secret)}") from None
    except Exception as exc:
        raise RuntimeError(sanitize(str(exc), secret)) from None


def probe_amap_mcp(api_key: str) -> dict[str, Any]:
    print("\n=== [3/3] 探测高德官方 MCP Server (Streamable HTTP) ===")
    base_mcp_url = os.environ.get("AMAP_MCP_URL", "https://mcp.amap.com/mcp").rstrip("?")
    sep = "&" if "?" in base_mcp_url else "?"
    endpoint = f"{base_mcp_url}{sep}key={urllib.parse.quote(api_key)}"

    init_resp, sid, init_ms = _mcp_post(
        endpoint,
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "geopilot-p0-probe", "version": "0.1.0"},
            },
        },
        secret=api_key,
    )
    server_info = init_resp.get("result", {}).get("serverInfo", {})
    print(f"MCP initialize: {init_ms:.0f} ms | session={'有' if sid else '无'} | serverInfo={server_info}")

    time.sleep(MIN_INTERVAL_SECONDS)

    tools_resp, _, list_ms = _mcp_post(
        endpoint,
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/list",
            "params": {},
        },
        secret=api_key,
        session_id=sid,
    )
    tools = tools_resp.get("result", {}).get("tools", [])
    tool_names = [t.get("name", "") for t in tools]
    print(f"MCP tools/list: {list_ms:.0f} ms | 可用工具数={len(tool_names)}")
    for name in tool_names:
        print(f"  - {name}")

    return {
        "ok": len(tool_names) > 0,
        "server_info": server_info,
        "tool_count": len(tool_names),
        "tools": tool_names,
        "init_ms": round(init_ms, 1),
        "list_ms": round(list_ms, 1),
    }


def main() -> int:
    load_dotenv(ENV_FILE)
    api_key = os.environ.get("AMAP_WEB_KEY", "").strip()
    if not api_key or api_key == "your_amap_web_service_key_here":
        print("错误：未检测到有效的 AMAP_WEB_KEY。", file=sys.stderr)
        print("请先复制 .env.example 为 .env 并填入你的高德 Web 服务 Key，再运行本脚本。", file=sys.stderr)
        return 2

    print("GeoPilot P0 高德能力探测启动（所有输出已启用密钥脱敏）")
    summary: dict[str, Any] = {}

    for label, fn in [
        ("distance_v3", probe_distance_matrix),
        ("driving_v5", probe_driving_route),
        ("mcp_server", probe_amap_mcp),
    ]:
        try:
            summary[label] = fn(api_key)
        except Exception as exc:
            msg = sanitize(str(exc), api_key)
            print(f"[{label}] 探测失败: {msg}")
            summary[label] = {"ok": False, "error": msg}
        time.sleep(MIN_INTERVAL_SECONDS)

    print("\n=== 脱敏汇总（可直接复制到 P0 反馈模板） ===")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print("\n提醒：请顺便打开高德控制台「配额管理」，核对本次探测（2次distance+1次driving）实际扣减的配额口径。")
    return 0 if all(v.get("ok") for v in summary.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
