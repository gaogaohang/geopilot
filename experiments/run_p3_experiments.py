#!/usr/bin/env python3
"""
GeoPilot P3 可复现量化对照实验脚本（E1 / E2 / E3 + 校验器拦截压测）

对齐 GEOPILOT_MASTER.md 第 6 节：
  - E1：直线/合成耗时估算 vs 高德真实有向路网耗时（统一在高德真实路网下用独立校验器复评）
  - E2：最近且满足技能约束的贪心派单 vs CP-SAT 约束优化（覆盖 4×16、4×14、跨组、锁定冲突、多事件链）
  - E3：无扰动惩罚全量重排 vs 带扰动惩罚动态重排（response / stability / cost），附独立校验器篡改拦截验证

合规声明：
  - 仅使用自建广州模拟业务场景（scenarios/gz_power_4x16.json 与 gz_power_4x14.json）
  - 高德实时路网矩阵仅在内存中用于本轮计算，脚本结束即释放，严禁持久化原始矩阵/路径或记录密钥
  - 输出 JSON（experiments/results/p3_summary.json）仅包含脱敏汇总统计与评测指标

用法：
  - 离线复现（E2 + E3，零外部请求）：
      /tmp/geopilot-d1/bin/python experiments/run_p3_experiments.py --mode offline
  - 全量复现（E1 真实高德路网 + E2 + E3，需 .env 中配置 AMAP_WEB_KEY）：
      uv run --no-project --python /tmp/geopilot-d1/bin/python --env-file .env \\
        /tmp/geopilot-d1/bin/python experiments/run_p3_experiments.py --mode all
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import statistics
import sys
import time
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import ortools

ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = ROOT / "backend"
SCENARIO_DIR = ROOT / "scenarios"
RESULTS_DIR = ROOT / "experiments" / "results"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.optimizer.engine import (  # noqa: E402
    STRATEGIES,
    CandidatePlan,
    RouteStop,
    StrategyWeights,
    TechnicianTeam,
    WorkOrder,
    independent_validate_and_evaluate,
    solve_with_cpsat,
)
from app.optimizer.greedy import solve_greedy  # noqa: E402
from app.optimizer.snapshot import (  # noqa: E402
    freeze_snapshot,
    mark_unavailable_after_commitment,
    simulated_execution_states,
    validate_composed_plan,
)
from app.services.dispatch import simulated_leg  # noqa: E402
from app.services.scenarios import ScenarioCatalog  # noqa: E402
from app.spatial.amap import AmapAdapter, SpatialSnapshot  # noqa: E402

SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")

# E3 对照基线：与 cost 相同的行驶/迟到权重，但将换组惩罚(w_team_change)与时间偏移惩罚(w_time_shift)归零
NO_PERTURBATION_STRATEGY = StrategyWeights(
    name="no_perturbation",
    w_travel=30,
    w_lateness=3,
    w_unassigned=200_000,
    w_team_change=0,
    w_time_shift=0,
    w_emergency=2,
)


def load_base_scene(catalog: ScenarioCatalog, scenario_id: str) -> dict[str, Any]:
    scenario = catalog.get(scenario_id)
    assert scenario is not None, f"Missing scenario: {scenario_id}"
    teams = [
        TechnicianTeam(t.id, t.name, t.skills, t.start_node, t.available_from, t.available_to, t.address)
        for t in scenario.teams
    ]
    orders = [
        WorkOrder(
            o.id,
            o.name,
            o.node,
            o.required_skills,
            o.priority,
            o.service_seconds,
            o.earliest_start,
            o.latest_arrival,
            o.status,
            o.locked,
            o.locked_team_id,
            o.created_at,
            o.address,
        )
        for o in scenario.orders
    ]
    nodes = {t.start_node: (t.location.longitude, t.location.latitude) for t in scenario.teams}
    nodes.update({o.node: (o.location.longitude, o.location.latitude) for o in scenario.orders})
    sim_costs = {(a, b): sec for a, row in scenario.simulated_travel_seconds.items() for b, sec in row.items()}
    by_id = {o.id: o for o in orders}
    routes: dict[str, list[RouteStop]] = {}
    for team in teams:
        prior, departure = team.start_node, team.available_from
        routes[team.id] = []
        for stop in scenario.initial_schedule.team_routes[team.id]:
            order = by_id[stop.work_order_id]
            routes[team.id].append(
                RouteStop(
                    stop.work_order_id,
                    team.id,
                    stop.arrival_time,
                    stop.service_start,
                    stop.departure_time,
                    stop.travel_start_time if stop.travel_start_time is not None else departure,
                    sim_costs[prior, order.node],
                    "SIMULATED",
                )
            )
            prior, departure = order.node, stop.departure_time
    original = CandidatePlan(
        "provided_original",
        "FEASIBLE",
        True,
        0.0,
        routes,
        list(scenario.initial_schedule.unassigned_order_ids),
        validation_passed=True,
    )
    return {
        "scenario": scenario,
        "teams": teams,
        "orders": orders,
        "nodes": nodes,
        "sim_costs": sim_costs,
        "original": original,
    }


def extend_simulated_matrix(
    base_costs: dict[tuple[str, str], int],
    nodes: dict[str, tuple[float, float]],
    extra_nodes: dict[str, tuple[float, float]],
) -> tuple[dict[tuple[str, str], int], dict[str, tuple[float, float]]]:
    merged_nodes = {**nodes, **extra_nodes}
    costs = dict(base_costs)
    all_keys = list(merged_nodes.keys())
    for a in all_keys:
        for b in all_keys:
            if (a, b) not in costs:
                costs[a, b] = simulated_leg(merged_nodes[a], merged_nodes[b])
    return costs, merged_nodes


def freeze_at(base: dict[str, Any], effective_time: int, schedule_id: str = "v1"):
    states = simulated_execution_states(base["original"], base["teams"], effective_time)
    return freeze_snapshot(
        schedule_id,
        base["original"],
        base["teams"],
        base["orders"],
        base["sim_costs"],
        effective_time,
        states,
    )


def summarize_plan(
    plan: CandidatePlan,
    snapshot,
    additional_orders: list[WorkOrder],
    travel_sec: dict[tuple[str, str], int],
    *,
    teams_override: list[TechnicianTeam] | None = None,
) -> dict[str, Any]:
    teams_used = teams_override if teams_override is not None else snapshot.teams
    composed_ok = False
    composed_violations: list[str] = []
    if plan.feasible and plan.validation_passed:
        composed_ok, composed_violations = validate_composed_plan(
            snapshot,
            plan,
            teams_used,
            travel_sec,
            additional_orders=additional_orders or None,
        )
    m = plan.metrics or {}
    emg_dict = m.get("emergency_response_min") or {}
    emg_resp = next(iter(emg_dict.values()), None) if emg_dict else None
    emg_count = int(m.get("emergency_count", 0))
    sla_attained = None
    if emg_count > 0:
        sla_attained = 1.0 if (plan.feasible and plan.validation_passed and len(emg_dict) == emg_count) else 0.0
    return {
        "strategy": plan.strategy,
        "solver_status": plan.solver_status,
        "feasible": bool(plan.feasible),
        "validation_passed": plan.validation_passed,
        "composed_validation_passed": composed_ok,
        "hard_violations": int(m.get("hard_violations", len(plan.violations or []))),
        "solve_time_ms": round(float(plan.solve_time_ms), 2),
        "emergency_response_min": emg_resp,
        "emergency_sla_rate": sla_attained,
        "total_travel_min": m.get("total_travel_min"),
        "normal_late_count": m.get("normal_late_count"),
        "normal_lateness_min": m.get("normal_lateness_min"),
        "unassigned_count": m.get("unassigned_count"),
        "unassigned_rate": m.get("unassigned_rate"),
        "team_changed_count": m.get("team_changed_count"),
        "time_shifted_count": m.get("time_shifted_count"),
        "total_abs_shift_min": m.get("total_abs_shift_min"),
        "disruption_rate": m.get("disruption_rate"),
        "adjustable_baseline_count": m.get("adjustable_baseline_count"),
        "infeasibility_reasons": plan.infeasibility_reasons,
        "violations": plan.violations[:5] if plan.violations else [],
        "composed_violations": composed_violations[:5] if composed_violations else [],
    }


def replay_plan_on_ground_truth(
    source_plan: CandidatePlan,
    teams: list[TechnicianTeam],
    orders: list[WorkOrder],
    ground_truth_travel: dict[tuple[str, str], int],
    effective_time: int,
    baseline_stops: dict[str, RouteStop],
) -> dict[str, Any]:
    """Take exact team assignments & visit sequence from source_plan and replay them on real Amap durations."""
    if not source_plan.feasible:
        return {
            "replayed_from_feasible": False,
            "ground_truth_validation_passed": False,
            "violation_count": 0,
            "violations": [],
            "emergency_sla_breached": None,
            "locked_breached": None,
            "shift_overtime_breached": None,
        }
    order_by_id = {o.id: o for o in orders}
    team_by_id = {t.id: t for t in teams}
    replayed_routes: dict[str, list[RouteStop]] = {}
    for team in teams:
        cur_node = team.start_node
        cur_time = team.available_from
        seq: list[RouteStop] = []
        for stop in source_plan.routes.get(team.id, []):
            o = order_by_id[stop.work_order_id]
            leg = ground_truth_travel[cur_node, o.node]
            arr = cur_time + leg
            svc = max(arr, o.earliest_start)
            dep = svc + o.service_seconds
            seq.append(RouteStop(o.id, team.id, arr, svc, dep, cur_time, leg, "AMAP_LIVE_REPLAY"))
            cur_node, cur_time = o.node, dep
        replayed_routes[team.id] = seq

    replayed = CandidatePlan(
        strategy=f"{source_plan.strategy}_replayed_on_amap",
        solver_status=source_plan.solver_status,
        feasible=True,
        solve_time_ms=source_plan.solve_time_ms,
        routes=replayed_routes,
        unassigned_orders=list(source_plan.unassigned_orders),
    )
    ok, violations, metrics, _ = independent_validate_and_evaluate(
        replayed,
        teams,
        orders,
        ground_truth_travel,
        effective_time,
        baseline_stops,
    )
    emg_breach = any("紧急" in v or "SLA" in v for v in violations)
    locked_breach = any("锁定预约" in v for v in violations)
    shift_breach = any("班次截止" in v for v in violations)
    emg_dict = (metrics or {}).get("emergency_response_min") or {}
    return {
        "replayed_from_feasible": True,
        "ground_truth_validation_passed": ok,
        "violation_count": len(violations),
        "violations": violations,
        "emergency_sla_breached": emg_breach,
        "locked_breached": locked_breach,
        "shift_overtime_breached": shift_breach,
        "ground_truth_emergency_response_min": next(iter(emg_dict.values()), None),
        "ground_truth_total_travel_min": (metrics or {}).get("total_travel_min"),
        "ground_truth_normal_late_count": (metrics or {}).get("normal_late_count"),
        "ground_truth_disruption_rate": (metrics or {}).get("disruption_rate"),
        "ground_truth_team_changed_count": (metrics or {}).get("team_changed_count"),
    }


def compute_matrix_distortion(
    node_keys: list[str],
    sim_costs: dict[tuple[str, str], int],
    live_costs: dict[tuple[str, str], int],
) -> dict[str, Any]:
    """Desensitized aggregate comparison ONLY — never outputs or stores raw edge durations."""
    abs_errs: list[float] = []
    rel_errs: list[float] = []
    signed_diffs: list[float] = []  # live - sim
    sim_vals: list[float] = []
    live_vals: list[float] = []
    underest_count = 0

    for a in node_keys:
        for b in node_keys:
            if a == b:
                continue
            s = sim_costs[a, b]
            l = live_costs[a, b]
            sim_vals.append(s)
            live_vals.append(l)
            diff = l - s
            signed_diffs.append(diff)
            abs_errs.append(abs(diff))
            rel_errs.append(abs(diff) / max(1, l) * 100.0)
            if l > s:
                underest_count += 1

    # Directional asymmetry on live Amap matrix
    asym_sec: list[float] = []
    asym_pct: list[float] = []
    asym_nonzero = 0
    for i, a in enumerate(node_keys):
        for b in node_keys[i + 1 :]:
            fwd = live_costs[a, b]
            rev = live_costs[b, a]
            d = abs(fwd - rev)
            asym_sec.append(d)
            asym_pct.append(d / max(1, min(fwd, rev)) * 100.0)
            if d > 0:
                asym_nonzero += 1

    def p90(vals: list[float]) -> float:
        ordered = sorted(vals)
        idx = min(len(ordered) - 1, int(len(ordered) * 0.9))
        return ordered[idx]

    n_dir = len(abs_errs)
    n_pairs = len(asym_sec)
    return {
        "node_count": len(node_keys),
        "directed_edge_count": n_dir,
        "undirected_pair_count": n_pairs,
        "synthetic_mean_min": round(statistics.mean(sim_vals) / 60.0, 2),
        "amap_live_mean_min": round(statistics.mean(live_vals) / 60.0, 2),
        "amap_live_median_min": round(statistics.median(live_vals) / 60.0, 2),
        "mae_min": round(statistics.mean(abs_errs) / 60.0, 2),
        "p90_abs_error_min": round(p90(abs_errs) / 60.0, 2),
        "max_abs_error_min": round(max(abs_errs) / 60.0, 2),
        "mape_percent": round(statistics.mean(rel_errs), 1),
        "mean_signed_bias_live_minus_sim_min": round(statistics.mean(signed_diffs) / 60.0, 2),
        "underestimated_edge_ratio_percent": round(underest_count / max(1, n_dir) * 100.0, 1),
        "directional_asymmetry": {
            "asymmetric_pair_ratio_percent": round(asym_nonzero / max(1, n_pairs) * 100.0, 1),
            "mean_asymmetry_min": round(statistics.mean(asym_sec) / 60.0, 2),
            "p90_asymmetry_min": round(p90(asym_sec) / 60.0, 2),
            "max_asymmetry_min": round(max(asym_sec) / 60.0, 2),
            "mean_asymmetry_percent": round(statistics.mean(asym_pct), 1),
            "max_asymmetry_percent": round(max(asym_pct), 1),
        },
    }


async def run_e1_live(
    catalog: ScenarioCatalog,
    api_key: str,
    workers: int,
    budget_s: float,
) -> tuple[dict[str, Any], dict[tuple[str, str], int], dict[str, tuple[float, float]]]:
    base = load_base_scene(catalog, "gz_power_4x16")
    extra_nodes = {
        "E_HUACHENG": (113.31994, 23.12440),  # 珠江新城花城汇南区配电房（高德 MCP 实测坐标）
        "E_PAZHOU": (113.36080, 23.10080),    # 琶洲会展片区（跨珠江南岸）
        "E_CANTON": (113.32346, 23.10648),    # 广州塔西（海珠区，高德 MCP 实测坐标）
    }
    sim_costs, merged_nodes = extend_simulated_matrix(base["sim_costs"], base["nodes"], extra_nodes)
    all_keys = list(merged_nodes.keys())

    # Fetch ONE in-memory live Guangzhou matrix (never persisted!)
    t_mat0 = time.perf_counter()
    snap = SpatialSnapshot(mode="AMAP_LIVE", nodes=merged_nodes)
    async with httpx.AsyncClient(timeout=15, follow_redirects=False, trust_env=False) as client:
        adapter = AmapAdapter(api_key, client)
        await adapter.fill_matrix(snap, all_keys, all_keys)
    matrix_wall_ms = round((time.perf_counter() - t_mat0) * 1000, 1)
    live_costs = dict(snap.durations)

    distortion = compute_matrix_distortion(all_keys, sim_costs, live_costs)

    snapshot = freeze_at(base, effective_time=600, schedule_id="gz_4x16_v1")
    e1_cases = [
        (
            "E1_A_花城汇高压_紧SLA35分",
            WorkOrder("E1_A", "花城汇高压跳闸", "E_HUACHENG", frozenset({"HV"}), "EMERGENCY", 1200, 600, 600 + 2100, created_at=600),
        ),
        (
            "E1_B_花城汇高压_宽SLA60分",
            WorkOrder("E1_B", "花城汇高压抢修", "E_HUACHENG", frozenset({"HV"}), "EMERGENCY", 1200, 600, 600 + 3600, created_at=600),
        ),
        (
            "E1_C_琶洲跨江低压_中SLA45分",
            WorkOrder("E1_C", "琶洲会展低压故障", "E_PAZHOU", frozenset({"LV"}), "EMERGENCY", 1200, 600, 600 + 2700, created_at=600),
        ),
        (
            "E1_D_广州塔西高压_中SLA45分",
            WorkOrder("E1_D", "广州塔西高压开关抢修", "E_CANTON", frozenset({"HV"}), "EMERGENCY", 1200, 600, 600 + 2700, created_at=600),
        ),
    ]

    case_results = []
    for label, emg in e1_cases:
        orders_ev = list(snapshot.orders) + [emg]
        per_strategy = {}
        for s_name in ("response", "stability", "cost"):
            w = STRATEGIES[s_name]
            p_sim = solve_with_cpsat(
                snapshot.teams, orders_ev, sim_costs, w, 600, snapshot.baseline_stops,
                time_limit_seconds=budget_s, workers=workers,
            )
            p_live = solve_with_cpsat(
                snapshot.teams, orders_ev, live_costs, w, 600, snapshot.baseline_stops,
                time_limit_seconds=budget_s, workers=workers,
            )
            replay = replay_plan_on_ground_truth(
                p_sim, snapshot.teams, orders_ev, live_costs, 600, snapshot.baseline_stops,
            )
            per_strategy[s_name] = {
                "synthetic_claimed": summarize_plan(p_sim, snapshot, [emg], sim_costs),
                "synthetic_replayed_on_amap_live": replay,
                "amap_live_solved": summarize_plan(p_live, snapshot, [emg], live_costs),
            }

        # Also run greedy & no_perturbation on live matrix for E2/E3 live appendix
        p_greedy_live = solve_greedy(snapshot.teams, orders_ev, live_costs, 600, snapshot.baseline_stops)
        p_nopert_live = solve_with_cpsat(
            snapshot.teams, orders_ev, live_costs, NO_PERTURBATION_STRATEGY, 600, snapshot.baseline_stops,
            time_limit_seconds=budget_s, workers=workers,
        )
        case_results.append({
            "case_id": label,
            "required_skills": sorted(emg.required_skills),
            "sla_minutes": (emg.latest_arrival - 600) // 60,
            "strategies": per_strategy,
            "live_greedy": summarize_plan(p_greedy_live, snapshot, [emg], live_costs),
            "live_no_perturbation": summarize_plan(p_nopert_live, snapshot, [emg], live_costs),
        })

    # Aggregate E1 false-feasible count (synthetic claimed feasible, but failed ground-truth Amap validation!)
    total_sim_claimed_feasible = 0
    total_sim_failed_on_live = 0
    total_live_feasible = 0
    total_live_validated_pass = 0
    for item in case_results:
        for s_data in item["strategies"].values():
            if s_data["synthetic_claimed"]["feasible"]:
                total_sim_claimed_feasible += 1
                if not s_data["synthetic_replayed_on_amap_live"]["ground_truth_validation_passed"]:
                    total_sim_failed_on_live += 1
            if s_data["amap_live_solved"]["feasible"]:
                total_live_feasible += 1
                if s_data["amap_live_solved"]["validation_passed"] and s_data["amap_live_solved"]["composed_validation_passed"]:
                    total_live_validated_pass += 1

    e1_summary = {
        "matrix_fetch_wall_ms": matrix_wall_ms,
        "amap_distance_api_calls": len(all_keys),
        "matrix_distortion": distortion,
        "aggregate": {
            "total_strategy_runs": len(case_results) * 3,
            "synthetic_claimed_feasible_runs": total_sim_claimed_feasible,
            "synthetic_failed_when_replayed_on_real_roads": total_sim_failed_on_live,
            "amap_live_feasible_runs": total_live_feasible,
            "amap_live_validated_pass_runs": total_live_validated_pass,
        },
        "cases": case_results,
    }
    return e1_summary, live_costs, merged_nodes


def run_e2_and_e3_offline(catalog: ScenarioCatalog, workers: int, budget_s: float) -> tuple[dict[str, Any], dict[str, Any]]:
    base16 = load_base_scene(catalog, "gz_power_4x16")
    base14 = load_base_scene(catalog, "gz_power_4x14")

    extra16 = {
        "E_ZHUJIANG": (113.3270, 23.1160),
        "E_SHIPAI": (113.3335, 23.1338),
        "E_CANTON": (113.3235, 23.1065),
        "E_FAR_IMPOSSIBLE": (113.3700, 23.1050),
    }
    costs16, _ = extend_simulated_matrix(base16["sim_costs"], base16["nodes"], extra16)
    extra14 = {"E_TIYUDONG": (113.3290, 23.1310)}
    costs14, _ = extend_simulated_matrix(base14["sim_costs"], base14["nodes"], extra14)

    snap16 = freeze_at(base16, 600, "gz_4x16_v1")
    snap14 = freeze_at(base14, 600, "gz_4x14_v1")

    def make_unavail_teams(snap, unavailable_ids: set[str]) -> list[TechnicianTeam]:
        teams_out = snap.teams
        for tid in unavailable_ids:
            tmp_snap = replace(snap, teams=teams_out)
            teams_out = mark_unavailable_after_commitment(tmp_snap, tid)
        return teams_out

    # 10 reproducible E2 cases (including 1 sequential multi-event v1->v2->v3 chain!)
    e2_specs: list[dict[str, Any]] = [
        {
            "case_id": "E2_01_4x16_珠江新城低压_宽SLA60m",
            "scenario": "gz_power_4x16",
            "category": "紧急插单-常规",
            "snap": snap16,
            "costs": costs16,
            "teams": snap16.teams,
            "orders": list(snap16.orders) + [WorkOrder("E2_01", "珠江新城低压抢修", "E_ZHUJIANG", frozenset({"LV"}), "EMERGENCY", 1200, 600, 4200, created_at=600)],
            "t": 600,
        },
        {
            "case_id": "E2_02_4x16_石牌桥高压_紧SLA30m",
            "scenario": "gz_power_4x16",
            "category": "紧急插单-高压紧SLA",
            "snap": snap16,
            "costs": costs16,
            "teams": snap16.teams,
            "orders": list(snap16.orders) + [WorkOrder("E2_02", "石牌桥高压跳闸", "E_SHIPAI", frozenset({"HV"}), "EMERGENCY", 1200, 600, 600 + 1800, created_at=600)],
            "t": 600,
        },
        {
            "case_id": "E2_03_4x16_广州塔西高压_中SLA35m",
            "scenario": "gz_power_4x16",
            "category": "紧急插单-跨区高压",
            "snap": snap16,
            "costs": costs16,
            "teams": snap16.teams,
            "orders": list(snap16.orders) + [WorkOrder("E2_03", "广州塔西高压抢修", "E_CANTON", frozenset({"HV"}), "EMERGENCY", 1200, 600, 600 + 2100, created_at=600)],
            "t": 600,
        },
        {
            "case_id": "E2_04_4x16_T4琶洲四班不可用",
            "scenario": "gz_power_4x16",
            "category": "班组不可用-单技能",
            "snap": snap16,
            "costs": costs16,
            "teams": make_unavail_teams(snap16, {"T4"}),
            "orders": list(snap16.orders),
            "t": 600,
        },
        {
            "case_id": "E2_05_4x16_T3海珠三班不可用",
            "scenario": "gz_power_4x16",
            "category": "班组不可用-多技能HV+METER",
            "snap": snap16,
            "costs": costs16,
            "teams": make_unavail_teams(snap16, {"T3"}),
            "orders": list(snap16.orders),
            "t": 600,
        },
        {
            "case_id": "E2_06_4x16_T1不可用触发锁定冲突",
            "scenario": "gz_power_4x16",
            "category": "不可行-锁定预约冲突",
            "snap": snap16,
            "costs": costs16,
            "teams": make_unavail_teams(snap16, {"T1"}),
            "orders": list(snap16.orders),
            "t": 600,
        },
        {
            "case_id": "E2_07_4x16_超紧SLA5m物理不可达",
            "scenario": "gz_power_4x16",
            "category": "不可行-SLA物理不可达",
            "snap": snap16,
            "costs": costs16,
            "teams": snap16.teams,
            "orders": list(snap16.orders) + [WorkOrder("E2_07", "琶洲特紧高压故障", "E_FAR_IMPOSSIBLE", frozenset({"HV"}), "EMERGENCY", 1200, 600, 600 + 300, created_at=600)],
            "t": 600,
        },
        {
            "case_id": "E2_09_4x14_体育东低压_SLA45m",
            "scenario": "gz_power_4x14",
            "category": "备用规模-紧急插单",
            "snap": snap14,
            "costs": costs14,
            "teams": snap14.teams,
            "orders": list(snap14.orders) + [WorkOrder("E2_09", "体育东低压故障", "E_TIYUDONG", frozenset({"LV"}), "EMERGENCY", 1200, 600, 600 + 2700, created_at=600)],
            "t": 600,
        },
        {
            "case_id": "E2_10_4x14_T4不可用",
            "scenario": "gz_power_4x14",
            "category": "备用规模-班组不可用",
            "snap": snap14,
            "costs": costs14,
            "teams": make_unavail_teams(snap14, {"T4"}),
            "orders": list(snap14.orders),
            "t": 600,
        },
    ]

    # Build E2_08 sequential multi-event chain (v1 -> adopt E2_01 response -> v2 -> freeze at t=2400 -> T4 unavailable)
    e2_01 = e2_specs[0]
    p_v1 = solve_with_cpsat(
        e2_01["teams"], e2_01["orders"], costs16, STRATEGIES["response"], 600, snap16.baseline_stops,
        time_limit_seconds=budget_s, workers=workers,
    )
    assert p_v1.feasible and p_v1.validation_passed
    v2_full_routes = {
        t.id: list(snap16.frozen_prefix.get(t.id, [])) + list(p_v1.routes.get(t.id, []))
        for t in base16["teams"]
    }
    v2_orders = [replace(o, status="PENDING") for o in (list(base16["orders"]) + [e2_01["orders"][-1]])]
    v2_plan = CandidatePlan("adopted_v2", "FEASIBLE", True, 0.0, v2_full_routes, list(p_v1.unassigned_orders), validation_passed=True)
    states_v2 = simulated_execution_states(v2_plan, base16["teams"], 2400)
    snap16_v2 = freeze_snapshot("gz_4x16_v2", v2_plan, base16["teams"], v2_orders, costs16, 2400, states_v2)
    e2_specs.insert(
        7,
        {
            "case_id": "E2_08_4x16_连续双事件链v2转v3_T4不可用",
            "scenario": "gz_power_4x16",
            "category": "连续多事件-v2冻结后重排",
            "snap": snap16_v2,
            "costs": costs16,
            "teams": make_unavail_teams(snap16_v2, {"T4"}),
            "orders": list(snap16_v2.orders),
            "t": 2400,
        },
    )

    e2_cases = []
    e3_cases = []
    for spec in e2_specs:
        snap = spec["snap"]
        costs = spec["costs"]
        teams = spec["teams"]
        orders = spec["orders"]
        t_eff = spec["t"]

        extra_orders = [o for o in orders if o.id not in {x.id for x in snap.orders}]
        g_plan = solve_greedy(teams, orders, costs, t_eff, snap.baseline_stops)
        g_sum = summarize_plan(g_plan, snap, extra_orders, costs, teams_override=teams)

        cpsat_sums = {}
        for s_name in ("response", "stability", "cost"):
            p = solve_with_cpsat(
                teams, orders, costs, STRATEGIES[s_name], t_eff, snap.baseline_stops,
                time_limit_seconds=budget_s, workers=workers,
            )
            cpsat_sums[s_name] = summarize_plan(p, snap, extra_orders, costs, teams_override=teams)

        e2_cases.append({
            "case_id": spec["case_id"],
            "scenario": spec["scenario"],
            "category": spec["category"],
            "effective_time_s": t_eff,
            "greedy": g_sum,
            "cpsat": cpsat_sums,
        })

        # E3: Compare unpenalized full reschedule vs response/stability/cost on all feasible cases
        if cpsat_sums["cost"]["feasible"]:
            p_nopert = solve_with_cpsat(
                teams, orders, costs, NO_PERTURBATION_STRATEGY, t_eff, snap.baseline_stops,
                time_limit_seconds=budget_s, workers=workers,
            )
            e3_cases.append({
                "case_id": spec["case_id"],
                "scenario": spec["scenario"],
                "category": spec["category"],
                "no_perturbation": summarize_plan(p_nopert, snap, extra_orders, costs, teams_override=teams),
                "response": cpsat_sums["response"],
                "stability": cpsat_sums["stability"],
                "cost": cpsat_sums["cost"],
            })

    # E2 aggregates across feasible cases
    feasible_e2 = [c for c in e2_cases if c["cpsat"]["cost"]["feasible"]]
    infeasible_e2 = [c for c in e2_cases if not c["cpsat"]["cost"]["feasible"]]
    both_feasible = [c for c in feasible_e2 if c["greedy"]["feasible"]]
    greedy_travel_mean = round(statistics.mean(c["greedy"]["total_travel_min"] for c in both_feasible), 2) if both_feasible else None
    cost_travel_mean = round(statistics.mean(c["cpsat"]["cost"]["total_travel_min"] for c in both_feasible), 2) if both_feasible else None
    stab_disrupt_mean = round(statistics.mean(c["cpsat"]["stability"]["disruption_rate"] * 100 for c in both_feasible), 1) if both_feasible else None
    greedy_disrupt_mean = round(statistics.mean(c["greedy"]["disruption_rate"] * 100 for c in both_feasible), 1) if both_feasible else None

    e2_summary = {
        "total_cases": len(e2_cases),
        "feasible_cases": len(feasible_e2),
        "infeasible_cases": len(infeasible_e2),
        "greedy_feasible_on_feasible_cases": sum(1 for c in feasible_e2 if c["greedy"]["feasible"]),
        "cpsat_feasible_on_feasible_cases": sum(1 for c in feasible_e2 if c["cpsat"]["cost"]["feasible"]),
        "cpsat_proved_infeasible_on_infeasible_cases": sum(1 for c in infeasible_e2 if c["cpsat"]["cost"]["solver_status"] == "INFEASIBLE"),
        "greedy_status_on_infeasible_cases": [c["greedy"]["solver_status"] for c in infeasible_e2],
        "both_feasible_comparison": {
            "count": len(both_feasible),
            "greedy_mean_travel_min": greedy_travel_mean,
            "cpsat_cost_mean_travel_min": cost_travel_mean,
            "travel_saving_percent": round((greedy_travel_mean - cost_travel_mean) / greedy_travel_mean * 100, 1)
            if (greedy_travel_mean and cost_travel_mean) else None,
            "greedy_mean_disruption_percent": greedy_disrupt_mean,
            "cpsat_stability_mean_disruption_percent": stab_disrupt_mean,
            "greedy_total_unassigned": sum(c["greedy"]["unassigned_count"] or 0 for c in both_feasible),
            "cpsat_cost_total_unassigned": sum(c["cpsat"]["cost"]["unassigned_count"] or 0 for c in both_feasible),
            "greedy_total_team_changes": sum(c["greedy"]["team_changed_count"] or 0 for c in both_feasible),
            "cpsat_stability_total_team_changes": sum(c["cpsat"]["stability"]["team_changed_count"] or 0 for c in both_feasible),
        },
        "cases": e2_cases,
    }

    # E3 aggregates
    e3_agg = {}
    for key in ("no_perturbation", "response", "stability", "cost"):
        rows = [c[key] for c in e3_cases]
        e3_agg[key] = {
            "mean_travel_min": round(statistics.mean(r["total_travel_min"] for r in rows), 2),
            "mean_disruption_percent": round(statistics.mean(r["disruption_rate"] * 100 for r in rows), 1),
            "total_team_changes": sum(r["team_changed_count"] for r in rows),
            "mean_abs_shift_min": round(statistics.mean(r["total_abs_shift_min"] for r in rows), 2),
            "total_normal_late": sum(r["normal_late_count"] for r in rows),
            "total_unassigned": sum(r["unassigned_count"] for r in rows),
            "total_hard_violations": sum(r["hard_violations"] for r in rows),
            "mean_solve_ms": round(statistics.mean(r["solve_time_ms"] for r in rows), 2),
            "optimal_count": sum(1 for r in rows if r["solver_status"] == "OPTIMAL"),
        }

    # E3 Guardrail tamper test: 4 deliberate corruptions must be 100% caught
    ref_spec = e2_specs[0]
    ref_plan = solve_with_cpsat(
        ref_spec["teams"], ref_spec["orders"], ref_spec["costs"], STRATEGIES["stability"], 600, snap16.baseline_stops,
        time_limit_seconds=budget_s, workers=workers,
    )
    assert ref_plan.feasible and ref_plan.validation_passed
    tamper_checks = []

    # 1. Silent drop (remove a stop without adding to unassigned_orders)
    drop_routes = {tid: list(stops) for tid, stops in ref_plan.routes.items()}
    dropped_oid = drop_routes["T4"].pop().work_order_id
    p_drop = CandidatePlan("tamper_drop", "FEASIBLE", True, 0.0, drop_routes, [])
    ok_drop, v_drop, _, _ = independent_validate_and_evaluate(p_drop, ref_spec["teams"], ref_spec["orders"], ref_spec["costs"], 600, snap16.baseline_stops)
    tamper_checks.append({"attack": "silent_order_drop", "target": dropped_oid, "blocked": not ok_drop, "violation_count": len(v_drop), "sample_violation": v_drop[0] if v_drop else ""})

    # 2. Arrival time tampering (-120s forged arrival)
    time_routes = {tid: list(stops) for tid, stops in ref_plan.routes.items()}
    s0 = time_routes["T1"][0]
    time_routes["T1"][0] = replace(s0, arrival_time=s0.arrival_time - 120)
    p_time = CandidatePlan("tamper_time", "FEASIBLE", True, 0.0, time_routes, [])
    ok_time, v_time, _, _ = independent_validate_and_evaluate(p_time, ref_spec["teams"], ref_spec["orders"], ref_spec["costs"], 600, snap16.baseline_stops)
    tamper_checks.append({"attack": "forged_arrival_time", "target": s0.work_order_id, "blocked": not ok_time, "violation_count": len(v_time), "sample_violation": v_time[0] if v_time else ""})

    # 3. Locked appointment team swap (move locked W5 from T1 to T3)
    swap_routes = {tid: list(stops) for tid, stops in ref_plan.routes.items()}
    w5_stop = next(s for s in swap_routes["T1"] if s.work_order_id == "W5")
    swap_routes["T1"] = [s for s in swap_routes["T1"] if s.work_order_id != "W5"]
    swap_routes["T3"].append(replace(w5_stop, assigned_team_id="T3"))
    p_swap = CandidatePlan("tamper_locked_swap", "FEASIBLE", True, 0.0, swap_routes, [])
    ok_swap, v_swap, _, _ = independent_validate_and_evaluate(p_swap, ref_spec["teams"], ref_spec["orders"], ref_spec["costs"], 600, snap16.baseline_stops)
    tamper_checks.append({"attack": "locked_team_swap", "target": "W5", "blocked": not ok_swap, "violation_count": len(v_swap), "sample_violation": v_swap[0] if v_swap else ""})

    # 4. Locked appointment deadline breach (tighten W5 latest_arrival below actual arrival)
    tight_orders = [replace(o, latest_arrival=600) if o.id == "W5" else o for o in ref_spec["orders"]]
    ok_late, v_late, _, _ = independent_validate_and_evaluate(ref_plan, ref_spec["teams"], tight_orders, ref_spec["costs"], 600, snap16.baseline_stops)
    tamper_checks.append({"attack": "locked_deadline_breach", "target": "W5", "blocked": not ok_late, "violation_count": len(v_late), "sample_violation": v_late[0] if v_late else ""})

    e3_summary = {
        "feasible_case_count": len(e3_cases),
        "strategy_weights": {
            "no_perturbation": NO_PERTURBATION_STRATEGY.__dict__,
            "response": STRATEGIES["response"].__dict__,
            "stability": STRATEGIES["stability"].__dict__,
            "cost": STRATEGIES["cost"].__dict__,
        },
        "aggregate": e3_agg,
        "guardrail_tamper_checks": {
            "total": len(tamper_checks),
            "blocked": sum(1 for c in tamper_checks if c["blocked"]),
            "cases": tamper_checks,
        },
        "cases": e3_cases,
    }
    return e2_summary, e3_summary


async def main_async(args: argparse.Namespace) -> int:
    catalog = ScenarioCatalog(SCENARIO_DIR)
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter()

    output: dict[str, Any] = {
        "metadata": {
            "generated_at": datetime.now(SHANGHAI_TZ).strftime("%Y-%m-%d %H:%M:%S %Z"),
            "mode": args.mode,
            "platform": f"{platform.system()} {platform.machine()}",
            "python": platform.python_version(),
            "ortools": ortools.__version__,
            "solver_workers": args.workers,
            "time_budget_seconds": args.budget,
            "data_compliance": "SELF_BUILT_SIMULATED_BUSINESS_DATA; NO_RAW_AMAP_MATRIX_PERSISTED",
        }
    }

    if args.mode == "all":
        api_key = os.environ.get("AMAP_WEB_KEY", "").strip()
        if not api_key:
            print("ERROR: --mode all requires AMAP_WEB_KEY in environment.", file=sys.stderr)
            return 2
        print("[E1] Running live Guangzhou Amap directed matrix vs synthetic straight-line cross-evaluation...")
        e1_summary, _, _ = await run_e1_live(catalog, api_key, args.workers, args.budget)
        output["E1"] = e1_summary
        print(
            f"  [E1 DONE] matrix={e1_summary['matrix_fetch_wall_ms']}ms | "
            f"MAPE={e1_summary['matrix_distortion']['mape_percent']}% | "
            f"underestimated={e1_summary['matrix_distortion']['underestimated_edge_ratio_percent']}% | "
            f"max_asym={e1_summary['matrix_distortion']['directional_asymmetry']['max_asymmetry_min']}min | "
            f"sim_failed_on_live={e1_summary['aggregate']['synthetic_failed_when_replayed_on_real_roads']}/{e1_summary['aggregate']['synthetic_claimed_feasible_runs']}"
        )

    print("[E2 & E3] Running Greedy vs CP-SAT (10 cases) + No-Perturbation vs Perturbation-Penalized + Guardrails...")
    e2_summary, e3_summary = run_e2_and_e3_offline(catalog, args.workers, args.budget)
    output["E2"] = e2_summary
    output["E3"] = e3_summary
    output["metadata"]["total_elapsed_s"] = round(time.perf_counter() - t0, 2)

    out_path = RESULTS_DIR / "p3_summary.json"
    out_path.write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"[ALL DONE] Saved desensitized summary -> {out_path.relative_to(ROOT)} ({output['metadata']['total_elapsed_s']}s)")
    print(
        f"  [E2] greedy feasible={e2_summary['greedy_feasible_on_feasible_cases']}/{e2_summary['feasible_cases']} | "
        f"cpsat feasible={e2_summary['cpsat_feasible_on_feasible_cases']}/{e2_summary['feasible_cases']} | "
        f"travel saving vs greedy={e2_summary['both_feasible_comparison']['travel_saving_percent']}%"
    )
    print(
        f"  [E3] tamper blocked={e3_summary['guardrail_tamper_checks']['blocked']}/{e3_summary['guardrail_tamper_checks']['total']} | "
        f"no_pert team_changes={e3_summary['aggregate']['no_perturbation']['total_team_changes']} vs "
        f"stability team_changes={e3_summary['aggregate']['stability']['total_team_changes']}"
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="GeoPilot P3 E1-E3 reproducible evaluation harness")
    parser.add_argument("--mode", choices=("offline", "all"), default="offline")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--budget", type=float, default=2.0)
    args = parser.parse_args()
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    raise SystemExit(main())
