"""Deterministic nearest feasible, skill-constrained baseline, not an infeasibility proof."""
import time
from .engine import (CandidatePlan, RouteStop, independent_validate_and_evaluate, validate_inputs)


def solve_greedy(teams, orders, travel_sec, event_effective_time=0, baseline_stops=None):
    started = time.perf_counter()
    validate_inputs(teams, orders, travel_sec, event_effective_time, baseline_stops)
    plan = CandidatePlan('greedy', 'UNKNOWN', False, 0, {t.id: [] for t in teams}, [])
    positions = {t.id: (t.start_node, t.available_from) for t in teams}
    remaining = [o for o in orders if o.status == 'PENDING']
    while remaining:
        mandatory = [o for o in remaining if o.locked or o.priority == 'EMERGENCY']
        pool = mandatory or remaining
        choices = []
        for order in pool:
            for team in teams:
                if not order.required_skills <= team.skills or (order.locked and order.locked_team_id != team.id):
                    continue
                node, depart = positions[team.id]
                leg = travel_sec[node, order.node]
                arrival = depart + leg
                service = max(arrival, order.earliest_start)
                if service + order.service_seconds > team.available_to:
                    continue
                if (order.locked or order.priority == 'EMERGENCY') and arrival > order.latest_arrival:
                    continue
                choices.append((leg, order.latest_arrival, order.id, team.id, arrival, service, depart))
        if not choices:
            plan.unassigned_orders.extend(o.id for o in remaining)
            if mandatory:
                plan.infeasibility_reasons = ['贪心启发式未找到满足硬约束的方案；不构成不可行证明。']
            break
        leg, _, oid, tid, arrival, service, depart = min(choices)
        order = next(o for o in remaining if o.id == oid)
        plan.routes[tid].append(RouteStop(oid, tid, arrival, service, service + order.service_seconds, depart, leg))
        positions[tid] = order.node, service + order.service_seconds
        remaining.remove(order)
    plan.solver_status = 'FEASIBLE'
    ok, violations, metrics, changes = independent_validate_and_evaluate(
        plan, teams, orders, travel_sec, event_effective_time, baseline_stops)
    plan.validation_passed, plan.violations = ok, violations
    plan.metrics, plan.changes = metrics, changes
    plan.feasible = ok
    plan.solver_status = 'FEASIBLE' if ok else 'UNKNOWN'
    plan.solve_time_ms = plan.total_time_ms = round((time.perf_counter() - started) * 1000, 3)
    return plan
