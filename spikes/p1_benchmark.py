#!/usr/bin/env python3
"""P1 固定种子合成有向矩阵压测。无地图调用；不是实际导航数据。

原排程 14/16 个普通单；插单后总量 15/17，遵循主文档的“另含紧急单”。
其他事件从 14/16 单原排程冻结，不增加任务。
"""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import asdict, dataclass, replace
import hashlib
import json
from pathlib import Path
import platform
import random

import ortools

from p0_solver_spike import (
    CandidatePlan, RouteStop, STRATEGIES, TechnicianTeam, WorkOrder,
    independent_validate_and_evaluate, solve_with_cpsat,
)
from p1_snapshot import (
    FrozenSnapshot, freeze_snapshot, mark_unavailable_after_commitment,
    simulated_execution_states, validate_composed_plan,
)

SEED = 20261213
EVENT_TIME = 10 * 60
CASES = ("emergency_insert", "locked_conflict", "sla_unreachable", "personnel_unavailable")


@dataclass
class Scenario:
    teams: list[TechnicianTeam]
    orders: list[WorkOrder]
    travel: dict[tuple[str, str], int]
    snapshot: FrozenSnapshot
    added_orders: list[WorkOrder]
    evidence: dict


def build_fixture(order_count: int):
    """提供固定、可行的原执行排程；不是事件时重新求解的基线。"""
    rng = random.Random(SEED)
    nodes = [f"D{i}" for i in range(1, 5)] + [f"W{i}" for i in range(1, 17)] + ["E"]
    travel = {(u, v): (0 if u == v else rng.randint(3, 20) * 60) for u in nodes for v in nodes}
    # 有向最短路径闭包使本合成矩阵满足三角不等式，不抹掉有向不对称。
    for k in nodes:
        for u in nodes:
            for v in nodes:
                travel[u, v] = min(travel[u, v], travel[u, k] + travel[k, v])
    teams = [TechnicianTeam(f"T{i}", f"模拟小组{i}", frozenset({"LV", "METER"} | ({"HV"} if i in (1, 3) else set())),
                            f"D{i}", 0, 6 * 3600) for i in range(1, 5)]
    routes: dict[str, list[RouteStop]] = {t.id: [] for t in teams}
    orders: list[WorkOrder] = []
    for i in range(1, order_count + 1):
        team = teams[(i - 1) % 4]
        prior = routes[team.id]
        prev_node = f"W{i - 4}" if prior else team.start_node
        prev_time = prior[-1].departure_time if prior else team.available_from
        arrival = prev_time + travel[prev_node, f"W{i}"]
        locked = i == 5  # T1 第二单，事件时尚未执行
        skill = "METER" if locked else ("HV" if i in (9, 11) else "LV")
        service = 35 * 60 if i <= 4 else rng.randint(15, 25) * 60
        order = WorkOrder(f"W{i}", f"模拟工单{i}", f"W{i}", frozenset({skill}), "NORMAL", service,
                          0, arrival + (12 * 60 if locked else 45 * 60),
                          locked=locked, locked_team_id=team.id if locked else None)
        stop = RouteStop(order.id, team.id, arrival, arrival, arrival + service)
        orders.append(order)
        prior.append(stop)
    # FEASIBLE 在此仅为导入排程的可校验标识，不是宣称 CP-SAT 跑过；耗时为 0。
    original = CandidatePlan("provided_original_not_solved", "FEASIBLE", False, 0.0, routes)
    ok, violations, metrics, _ = independent_validate_and_evaluate(original, teams, orders, travel)
    if not ok:
        raise AssertionError(violations)
    original.feasible = original.validation_passed = True
    original.metrics = metrics
    return teams, orders, travel, original


def make_scenario(case: str, total_orders: int) -> Scenario:
    if case not in CASES or total_orders not in (14, 16):
        raise ValueError("只支持登记的四类场景和 14/16 单")
    add_emergency = case in {"emergency_insert", "sla_unreachable"}
    teams, original_orders, travel, original = build_fixture(total_orders)
    snapshot = freeze_snapshot(f"synthetic-original-{len(original_orders)}-seed-{SEED}", original,
                               teams, original_orders, travel, EVENT_TIME,
                               simulated_execution_states(original, teams, EVENT_TIME))
    new_teams, orders = snapshot.teams, list(snapshot.orders)
    added = []
    evidence = {"source_schedule_id": snapshot.source_schedule_id,
                "original_order_count": len(original_orders),
                "frozen_order_ids": [s.work_order_id for stops in snapshot.frozen_prefix.values() for s in stops],
                "baseline_order_ids": sorted(snapshot.baseline_stops),
                "baseline_origin": "direct copy of provided original; no re-solve"}
    if add_emergency:
        deadline = EVENT_TIME + (60 if case == "sla_unreachable" else 60 * 60)
        emergency = WorkOrder("E", "模拟紧急插单", "E", frozenset({"LV"}), "EMERGENCY",
                              20 * 60, EVENT_TIME, deadline)
        added = [emergency]
        orders.append(emergency)
        evidence["emergency_deadline_seconds"] = deadline
        evidence["earliest_direct_arrival_seconds"] = min(t.available_from + travel[t.start_node, "E"] for t in new_teams)
    elif case == "locked_conflict":
        # 外部事件把预约期限收紧到当前已承诺任务完成前，保留 owner、禁止自动解锁。
        orders = [replace(o, latest_arrival=EVENT_TIME + 60) if o.id == "W5" else o for o in orders]
        evidence["locked_deadline_seconds"] = EVENT_TIME + 60
        evidence["locked_owner_available_from_seconds"] = new_teams[0].available_from
    else:
        new_teams = mark_unavailable_after_commitment(snapshot, "T4")
        evidence["unavailable_team"] = "T4"
        evidence["effective_after_current_commitment"] = True
    return Scenario(new_teams, orders, travel, snapshot, added, evidence)


def objective_from_metrics(metrics: dict, strategy: str) -> int:
    w = STRATEGIES[strategy]
    return (w.w_travel * metrics["total_travel_seconds"]
            + w.w_lateness * metrics["normal_lateness_seconds"]
            + w.w_unassigned * metrics["unassigned_count"]
            + w.w_team_change * metrics["team_changed_count"]
            + w.w_time_shift * metrics["total_abs_shift_seconds"]
            + w.w_emergency * sum(metrics["emergency_response_seconds"].values()))


def run_one(case: str, size: int, strategy: str, budget: float) -> dict:
    s = make_scenario(case, size)
    plan = solve_with_cpsat(s.teams, s.orders, s.travel, STRATEGIES[strategy], EVENT_TIME,
                           s.snapshot.baseline_stops, budget)
    validation = "N/A"
    composed = "N/A"
    if plan.solver_status in {"OPTIMAL", "FEASIBLE"}:
        ok, violations, metrics, _ = independent_validate_and_evaluate(
            plan, s.teams, s.orders, s.travel, EVENT_TIME, s.snapshot.baseline_stops)
        validation = "PASS" if ok else "FAIL"
        if not ok or not plan.feasible or not plan.validation_passed:
            raise AssertionError((case, size, strategy, violations))
        # 冲突 case 的 payload 修改时间窗，拼接时也必须使用已应用的订单，而非旧窗。
        snapshot = replace(s.snapshot, orders=[o for o in s.orders if o.id not in {a.id for a in s.added_orders}])
        ok_composed, composed_violations = validate_composed_plan(snapshot, plan, s.teams, s.travel, s.added_orders)
        composed = "PASS" if ok_composed else "FAIL"
        if not ok_composed:
            raise AssertionError(composed_violations)
        objective = objective_from_metrics(metrics, strategy)
        if abs(objective - plan.objective_value) > 0.01:
            raise AssertionError((objective, plan.objective_value))
    else:
        metrics = None
        if plan.feasible or plan.validation_passed is not None:
            raise AssertionError("无解/UNKNOWN 不得声明已通过校验")
    if case in {"locked_conflict", "sla_unreachable"} and plan.solver_status != "INFEASIBLE":
        raise AssertionError(f"预设简单硬冲突未被证明: {plan.solver_status}")
    travel_digest = hashlib.sha256(json.dumps(sorted((u, v, t) for (u, v), t in s.travel.items())).encode()).hexdigest()
    return {"case": case, "original_normal_orders": size, "total_orders": len(s.orders),
            "strategy": strategy, "budget_seconds": budget,
            "solver_status": plan.solver_status, "solver_time_ms": plan.solve_time_ms,
            "total_time_ms": plan.total_time_ms, "independent_validation": validation,
            "composed_validation": composed, "objective_value": plan.objective_value,
            "best_objective_bound": plan.best_objective_bound, "metrics": metrics,
            "reasons": plan.infeasibility_reasons, "evidence": s.evidence,
            "travel_sha256": travel_digest,
            "routes": {k: [asdict(stop) for stop in stops] for k, stops in plan.routes.items()},
            "unassigned_orders": plan.unassigned_orders, "changes": plan.changes}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sizes", nargs="+", type=int, choices=(14, 16), default=[14, 16])
    parser.add_argument("--budgets", nargs="+", type=float, default=[1, 3, 5])
    parser.add_argument("--output", type=Path, default=Path("spikes/results/p1_benchmark.json"))
    args = parser.parse_args()
    print("SIMULATED: fixed-seed directed costs; no Amap requests; seconds since 08:00 Asia/Shanghai", flush=True)
    rows = []
    for size in args.sizes:
        for case in CASES:
            for budget in args.budgets:
                for strategy in STRATEGIES:
                    row = run_one(case, size, strategy, budget)
                    rows.append(row)
                    print(json.dumps({k: row[k] for k in ("original_normal_orders", "total_orders", "case", "budget_seconds", "strategy",
                                                           "solver_status", "solver_time_ms", "independent_validation",
                                                           "metrics")}, ensure_ascii=False), flush=True)
    result = {"data_mode": "SIMULATED", "seed": SEED, "workers": 1, "timezone": "Asia/Shanghai",
              "time_origin": "08:00", "time_unit": "seconds", "distance_unit": "meters (not modeled in this spike)",
              "python": platform.python_version(), "platform": platform.platform(), "ortools": ortools.__version__,
              "baseline": "provided original schedule, independently checked, never re-solved at event time",
              "rows": rows, "status_counts": dict(Counter(r["solver_status"] for r in rows))}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"SUMMARY {json.dumps(result['status_counts'])}; rows={len(rows)}; output={args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
