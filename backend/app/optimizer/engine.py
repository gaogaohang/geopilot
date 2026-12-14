"""Formal CP-SAT engine and independent evaluator, migrated from the P1 spike."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
import math
import time

from ortools.sat.python import cp_model


# ---------------------------------------------------------------------------
# 1. 最小领域模型（时间统一为自 08:00 起的秒偏移，避免浮点误差）
# ---------------------------------------------------------------------------

def hm_to_sec(hhmm: str) -> int:
    """将 '08:30' 转为相对 08:00 的秒数。"""
    h, m = map(int, hhmm.split(":"))
    return (h - 8) * 3600 + m * 60


def sec_to_hm(sec: int) -> str:
    total_min = 8 * 60 + sec // 60
    rem_s = sec % 60
    h, m = divmod(total_min, 60)
    return f"{h:02d}:{m:02d}" if rem_s == 0 else f"{h:02d}:{m:02d}:{rem_s:02d}"


@dataclass(frozen=True)
class TechnicianTeam:
    id: str
    name: str
    skills: frozenset[str]
    start_node: str
    available_from: int  # 秒（相对 08:00）
    available_to: int
    address: str = ""


@dataclass(frozen=True)
class WorkOrder:
    id: str
    name: str
    node: str
    required_skills: frozenset[str]
    priority: str  # "NORMAL" | "EMERGENCY"
    service_seconds: int
    earliest_start: int
    latest_arrival: int  # 最晚到达：紧急/locked 为硬约束，其余普通单为软上限
    status: str = "PENDING"  # "COMPLETED" | "IN_PROGRESS" | "PENDING"
    locked: bool = False
    locked_team_id: str | None = None
    created_at: int | None = None
    address: str = ""


@dataclass(frozen=True)
class RouteStop:
    work_order_id: str
    assigned_team_id: str
    arrival_time: int
    service_start: int
    departure_time: int
    # Explicit departure anchor preserves legal idle gaps across adopted events.
    travel_start_time: int | None = None
    travel_seconds: int | None = None
    spatial_source: str | None = None


@dataclass
class CandidatePlan:
    strategy: str
    solver_status: str  # OPTIMAL | FEASIBLE | INFEASIBLE | UNKNOWN
    feasible: bool
    solve_time_ms: float
    routes: dict[str, list[RouteStop]] = field(default_factory=dict)
    unassigned_orders: list[str] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)
    changes: list[dict[str, Any]] = field(default_factory=list)
    infeasibility_reasons: list[str] = field(default_factory=list)
    validation_passed: bool | None = None
    violations: list[str] = field(default_factory=list)
    total_time_ms: float = 0.0
    objective_value: float | None = None
    best_objective_bound: float | None = None


@dataclass(frozen=True)
class StrategyWeights:
    name: str
    w_travel: int        # α: 每秒行驶成本
    w_lateness: int      # β: 普通工单每秒迟到惩罚
    w_unassigned: int    # γ: 每个未分配普通工单惩罚
    w_team_change: int   # δ1: 原排程换组惩罚
    w_time_shift: int    # δ2: 原排程到达时间每秒偏差惩罚
    w_emergency: int     # ε: 紧急工单每秒响应时间惩罚


STRATEGIES: dict[str, StrategyWeights] = {
    "response": StrategyWeights(
        name="response",
        w_travel=1,
        w_lateness=2,
        w_unassigned=200_000,
        w_team_change=100,
        w_time_shift=1,
        w_emergency=50,
    ),
    "stability": StrategyWeights(
        name="stability",
        w_travel=1,
        w_lateness=3,
        w_unassigned=200_000,
        w_team_change=40_000,
        w_time_shift=25,
        w_emergency=2,
    ),
    "cost": StrategyWeights(
        name="cost",
        w_travel=30,
        w_lateness=3,
        w_unassigned=200_000,
        w_team_change=200,
        w_time_shift=1,
        w_emergency=2,
    ),
}


def validate_inputs(
    teams: list[TechnicianTeam],
    orders: list[WorkOrder],
    travel_sec: dict[tuple[str, str], int],
    event_effective_time: int = 0,
    baseline_stops: dict[str, RouteStop] | None = None,
    *, check_matrix: bool = True,
) -> None:
    """结构错误抛 ValueError(INPUT_INVALID)，不混同业务无解。"""
    def require(condition: bool, message: str) -> None:
        if not condition:
            raise ValueError(f"INPUT_INVALID: {message}")

    def seconds(value: int) -> bool:
        return type(value) is int and 0 <= value <= 7 * 86400

    require(bool(teams), "至少需要一个小组")
    require(seconds(event_effective_time), "事件时刻须为非负整数秒且在七日内")
    for entities, label in ((teams, "小组"), (orders, "工单")):
        ids = [e.id for e in entities]
        require(all(isinstance(i, str) and i.strip() for i in ids), f"{label} ID 非空")
        require(len(ids) == len(set(ids)), f"{label} ID 重复")
    team_ids = {t.id for t in teams}
    for team in teams:
        require(isinstance(team.start_node, str) and bool(team.start_node), "小组起点非法")
        require(seconds(team.available_from) and seconds(team.available_to)
                and event_effective_time <= team.available_from <= team.available_to,
                f"小组 {team.id} 可用窗口非法或早于事件")
        require(isinstance(team.skills, (set, frozenset))
                and all(isinstance(s, str) and s.strip() for s in team.skills), "技能格式非法")
    for order in orders:
        require(isinstance(order.node, str) and bool(order.node), "工单节点非法")
        require(order.priority in {"NORMAL", "EMERGENCY"}, "未知优先级")
        require(order.status in {"PENDING", "COMPLETED", "IN_PROGRESS"}, "未知工单状态")
        require(seconds(order.earliest_start) and seconds(order.latest_arrival)
                and order.earliest_start <= order.latest_arrival,
                f"工单 {order.id} earliest_start > latest_arrival 或时间非法")
        require(seconds(order.service_seconds) and order.service_seconds > 0, "服务时长须为正整数秒")
        require(order.created_at is None or (seconds(order.created_at) and order.created_at <= order.earliest_start),
                "工单创建时刻须为整数秒且不晚于最早开工")
        require(type(order.locked) is bool, "locked 须为布尔值")
        require((order.locked and order.locked_team_id in team_ids)
                or (not order.locked and order.locked_team_id is None),
                f"工单 {order.id} locked_team_id 非法")
        require(isinstance(order.required_skills, (set, frozenset))
                and all(isinstance(s, str) and s.strip() for s in order.required_skills), "所需技能格式非法")
    nodes = {t.start_node for t in teams} | {o.node for o in orders if o.status == "PENDING"}
    # Routes only enter pending orders; no artificial new-order -> old-start edges.
    destinations = {o.node for o in orders if o.status == "PENDING"}
    for u in nodes if check_matrix else ():
        for v in destinations:
            value = travel_sec.get((u, v))
            require(seconds(value), f"缺边或耗时非法: {u}->{v}")
            require(u != v or value == 0, "矩阵对角必须为零")
    order_map = {o.id: o for o in orders}
    for oid, stop in (baseline_stops or {}).items():
        require(oid in order_map and order_map[oid].status == "PENDING"
                and stop.work_order_id == oid and stop.assigned_team_id in team_ids,
                f"基线引用非法: {oid}")
        require(all(seconds(v) for v in (stop.arrival_time, stop.service_start, stop.departure_time))
                and stop.arrival_time <= stop.service_start < stop.departure_time,
                f"基线时间非法: {oid}")


def diagnose_conflicts(
    teams: list[TechnicianTeam],
    orders: list[WorkOrder],
    travel_sec: dict[tuple[str, str], int],
) -> list[str]:
    # 任意合成有向矩阵未必满足三角不等式；Floyd 最短路径才是保守下界。
    nodes = sorted({t.start_node for t in teams} | {o.node for o in orders if o.status == "PENDING"})
    shortest = {(u, v): travel_sec.get((u, v), 0 if u == v else 10**12) for u in nodes for v in nodes}
    for mid in nodes:
        for u in nodes:
            for v in nodes:
                shortest[u, v] = min(shortest[u, v], shortest[u, mid] + shortest[mid, v])
    reasons: list[str] = []
    for order in orders:
        if order.status != "PENDING":
            continue
        eligible_teams = [
            t for t in teams
            if order.required_skills.issubset(t.skills)
            and (not order.locked or order.locked_team_id in (None, t.id))
        ]
        if not eligible_teams:
            reasons.append(
                f"工单 {order.id}({order.name}) 需要技能 {sorted(order.required_skills)}，"
                f"当前无满足技能/锁定条件的可用小组。"
            )
            continue
        usable = [t for t in eligible_teams if
                  max(t.available_from + shortest[t.start_node, order.node], order.earliest_start)
                  + order.service_seconds <= t.available_to]
        if not usable:
            reasons.append(f"工单 {order.id}：满足技能/锁定归属的小组剩余可用时段不足以容纳服务时长（含不可用班组）。")
        if order.priority == "EMERGENCY" or order.locked:
            best_arrival = min(
                t.available_from + shortest[(t.start_node, order.node)]
                for t in eligible_teams
            )
            if best_arrival > order.latest_arrival:
                reasons.append(
                    f"硬期限工单 {order.id}({order.name}) 要求最晚 {sec_to_hm(order.latest_arrival)} 到达，"
                    f"即使忽略其他服务，最短路径到达下界 {sec_to_hm(best_arrival)} 仍超限（物理不可达）。"
                )
    return reasons


# ---------------------------------------------------------------------------
# 4. CP-SAT 求解器（支持初始排程 & 动态插单多策略重排）
# ---------------------------------------------------------------------------

def solve_with_cpsat(
    teams: list[TechnicianTeam],
    orders: list[WorkOrder],
    travel_sec: dict[tuple[str, str], int],
    weights: StrategyWeights,
    event_effective_time: int = 0,
    baseline_stops: dict[str, RouteStop] | None = None,
    time_limit_seconds: float = 2.0,
    workers: int = 4,
) -> CandidatePlan:
    """
    使用 OR-Tools CP-SAT 精确建模：
      - 多车开放路径（不强制回仓库）
      - 技能硬约束、锁定工单硬约束、紧急工单强制分配 + 硬 SLA
      - 精确时间递推（arrival -> service_start -> departure）
      - 精确目标函数：行驶成本 + 普通迟到 + 丢单惩罚 + 换组扰动 + 到达时间偏差 + 紧急响应时间
    """
    started = time.perf_counter()
    validate_inputs(teams, orders, travel_sec, event_effective_time, baseline_stops)
    if (isinstance(time_limit_seconds, bool) or not isinstance(time_limit_seconds, (int, float))
            or not math.isfinite(time_limit_seconds) or time_limit_seconds <= 0):
        raise ValueError("INPUT_INVALID: 求解预算须为有限正数")
    if any(type(value) is not int or value < 0 or value > 1_000_000
           for name, value in vars(weights).items() if name != "name"):
        raise ValueError("INPUT_INVALID: 策略权重须为 0..1000000 整数")
    if type(workers) is not int or not 1 <= workers <= 32:
        raise ValueError("INPUT_INVALID: workers must be 1..32")
    pending_orders = [o for o in orders if o.status == "PENDING"]
    n_teams = len(teams)
    n_orders = len(pending_orders)
    horizon = max([t.available_to for t in teams] + [o.latest_arrival + o.service_seconds + 7200 for o in pending_orders])

    model = cp_model.CpModel()

    # 决策变量：
    # assign[k, i] = 小组 k 是否承接工单 i
    # unassigned[i] = 工单 i 是否未分配
    assign: dict[tuple[int, int], cp_model.IntVar] = {}
    unassigned: dict[int, cp_model.IntVar] = {}

    for i, order in enumerate(pending_orders):
        unassigned[i] = model.new_bool_var(f"unassigned_{order.id}")
        eligible_vars = []
        for k, team in enumerate(teams):
            can_do = order.required_skills.issubset(team.skills)
            if order.locked and order.locked_team_id is not None and order.locked_team_id != team.id:
                can_do = False
            if team.available_to - team.available_from < order.service_seconds:
                can_do = False
            v = model.new_bool_var(f"assign_{team.id}_{order.id}")
            if not can_do:
                model.add(v == 0)
            assign[(k, i)] = v
            eligible_vars.append(v)

        # 至多分配一次；紧急工单或锁定工单不可未分配
        if order.priority == "EMERGENCY" or order.locked:
            model.add(unassigned[i] == 0)
            model.add(sum(eligible_vars) == 1)
        else:
            model.add(sum(eligible_vars) + unassigned[i] == 1)

    # 路径弧变量（对每个小组 k，节点集合为 START(虚拟 -1)、0..n_orders-1、END(虚拟 n_orders)）
    START = -1
    END = n_orders
    class ArcMap(dict):
        def __missing__(self, key):
            return 0  # Pruned arc: constant false, never a decision variable.
    arc = ArcMap()

    def eligible(k: int, i: int) -> bool:
        team, order = teams[k], pending_orders[i]
        return (order.required_skills <= team.skills
                and (not order.locked or order.locked_team_id == team.id)
                and team.available_to - team.available_from >= order.service_seconds)

    for k, team in enumerate(teams):
        # 允许车辆空跑：START -> END
        arc[(k, START, END)] = model.new_bool_var(f"arc_{k}_S_E")
        for i, oi in enumerate(pending_orders):
            if eligible(k, i):
                first_arrival = team.available_from + travel_sec[team.start_node, oi.node]
                if (not (oi.locked or oi.priority == "EMERGENCY") or first_arrival <= oi.latest_arrival) and max(first_arrival, oi.earliest_start) + oi.service_seconds <= team.available_to:
                    arc[k, START, i] = model.new_bool_var(f"arc_{k}_S_{i}")
                arc[k, i, END] = model.new_bool_var(f"arc_{k}_{i}_E")
                for j, oj in enumerate(pending_orders):
                    if i == j or not eligible(k, j):
                        continue
                    # Conservative lower bound, valid even for nonmetric directed costs.
                    earliest_j = max(team.available_from, oi.earliest_start) + oi.service_seconds + travel_sec[oi.node, oj.node]
                    if (oj.locked or oj.priority == "EMERGENCY") and earliest_j > oj.latest_arrival:
                        continue
                    if max(earliest_j, oj.earliest_start) + oj.service_seconds > team.available_to:
                        continue
                    arc[k, i, j] = model.new_bool_var(f"arc_{k}_{i}_{j}")

        # 流守恒：每个小组从 START 恰好出 1 条，进 END 恰好 1 条
        model.add(arc[(k, START, END)] + sum(arc[(k, START, i)] for i in range(n_orders)) == 1)
        model.add(arc[(k, START, END)] + sum(arc[(k, i, END)] for i in range(n_orders)) == 1)

        # 每个工单 i 被小组 k 承接 <=> 在小组 k 图中入度=1 且出度=1
        for i in range(n_orders):
            in_arcs = [arc[(k, START, i)]] + [arc[(k, j, i)] for j in range(n_orders) if j != i]
            out_arcs = [arc[(k, i, END)]] + [arc[(k, i, j)] for j in range(n_orders) if j != i]
            model.add(sum(in_arcs) == assign[(k, i)])
            model.add(sum(out_arcs) == assign[(k, i)])

    # 时间变量（秒）
    arrival: dict[int, cp_model.IntVar] = {}
    service_start: dict[int, cp_model.IntVar] = {}
    departure: dict[int, cp_model.IntVar] = {}
    lateness: dict[int, cp_model.IntVar] = {}

    for i, order in enumerate(pending_orders):
        arrival[i] = model.new_int_var(0, horizon, f"arr_{order.id}")
        service_start[i] = model.new_int_var(0, horizon, f"srv_{order.id}")
        departure[i] = model.new_int_var(0, horizon, f"dep_{order.id}")
        lateness[i] = model.new_int_var(0, horizon, f"late_{order.id}")

        # 若已分配：service_start = max(arrival, earliest_start)，departure = service_start + service_seconds
        is_assigned = unassigned[i].Not()
        model.add(service_start[i] >= arrival[i]).only_enforce_if(is_assigned)
        model.add(service_start[i] >= order.earliest_start).only_enforce_if(is_assigned)
        model.add(departure[i] == service_start[i] + order.service_seconds).only_enforce_if(is_assigned)

        # 避免无意义的等待膨胀：最小化或受约束自然推紧，这里增加精确 max 约束保证不会平白拖延 service_start
        # arrival[i] <= earliest_start -> service_start = earliest_start; 否则 service_start = arrival[i]
        arr_before_earliest = model.new_bool_var(f"arr_le_es_{order.id}")
        model.add(arrival[i] <= order.earliest_start).only_enforce_if([is_assigned, arr_before_earliest])
        model.add(arrival[i] >= order.earliest_start + 1).only_enforce_if([is_assigned, arr_before_earliest.Not()])
        model.add(service_start[i] == order.earliest_start).only_enforce_if([is_assigned, arr_before_earliest])
        model.add(service_start[i] == arrival[i]).only_enforce_if([is_assigned, arr_before_earliest.Not()])

        if order.priority == "EMERGENCY" or order.locked:
            # 紧急 SLA 与锁定预约均为最晚到达硬约束，不能靠权重放宽。
            model.add(arrival[i] <= order.latest_arrival)
            model.add(lateness[i] == 0)
        else:
            model.add(lateness[i] >= arrival[i] - order.latest_arrival).only_enforce_if(is_assigned)
            model.add(lateness[i] == 0).only_enforce_if(unassigned[i])

    # 弧时间递推（自然消除子环，因为所有 travel_sec + service_seconds > 0）
    for k, team in enumerate(teams):
        for i, order_i in enumerate(pending_orders):
            # 人员可用时间窗口
            model.add(arrival[i] >= team.available_from).only_enforce_if(assign[(k, i)])
            model.add(departure[i] <= team.available_to).only_enforce_if(assign[(k, i)])

            # 起点 -> i（严格等于，避免人为拖延出发伪造到达时间）
            t_start_i = travel_sec[(team.start_node, order_i.node)]
            model.add(arrival[i] == team.available_from + t_start_i).only_enforce_if(arc[(k, START, i)])

            # i -> j（严格等于 departure[i] + travel(i, j)）
            for j, order_j in enumerate(pending_orders):
                if i == j:
                    continue
                t_ij = travel_sec[(order_i.node, order_j.node)]
                model.add(arrival[j] == departure[i] + t_ij).only_enforce_if(arc[(k, i, j)])

    # 构建目标函数 Z = αD + βL + γU + δC + εR
    obj_terms: list[cp_model.LinearExpr] = []

    # αD：行驶时间（秒）
    for k, team in enumerate(teams):
        for i, order_i in enumerate(pending_orders):
            obj_terms.append(weights.w_travel * travel_sec[(team.start_node, order_i.node)] * arc[(k, START, i)])
            for j, order_j in enumerate(pending_orders):
                if i != j:
                    obj_terms.append(weights.w_travel * travel_sec[(order_i.node, order_j.node)] * arc[(k, i, j)])

    # βL + γU
    for i, order in enumerate(pending_orders):
        if order.priority != "EMERGENCY":
            obj_terms.append(weights.w_lateness * lateness[i])
            obj_terms.append(weights.w_unassigned * unassigned[i])

    # εR：紧急工单响应时间
    for i, order in enumerate(pending_orders):
        if order.priority == "EMERGENCY":
            resp_var = model.new_int_var(0, horizon, f"resp_{order.id}")
            model.add(resp_var >= arrival[i] - (order.created_at if order.created_at is not None else event_effective_time))
            obj_terms.append(weights.w_emergency * resp_var)

    # δC：相对基线排程的扰动成本（换组 + 到达时刻绝对偏差）
    if baseline_stops:
        team_idx_by_id = {t.id: idx for idx, t in enumerate(teams)}
        for i, order in enumerate(pending_orders):
            base = baseline_stops.get(order.id)
            if base is None:
                continue
            # 换组指示变量：若未留在原组（含换到别组或被丢单）
            orig_k = team_idx_by_id.get(base.assigned_team_id)
            if orig_k is not None:
                team_changed = model.new_bool_var(f"tchg_{order.id}")
                model.add(team_changed == 1 - assign[(orig_k, i)])
                obj_terms.append(weights.w_team_change * team_changed)

            # 到达时间绝对偏差 |arrival[i] - base.arrival_time|
            shift_var = model.new_int_var(0, horizon, f"shift_{order.id}")
            model.add(shift_var >= arrival[i] - base.arrival_time).only_enforce_if(unassigned[i].Not())
            model.add(shift_var >= base.arrival_time - arrival[i]).only_enforce_if(unassigned[i].Not())
            obj_terms.append(weights.w_time_shift * shift_var)

    model.minimize(sum(obj_terms))

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = time_limit_seconds
    solver.parameters.num_search_workers = workers
    solver.parameters.random_seed = 20261213
    status = solver.solve(model)
    status_name = solver.status_name(status)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE, cp_model.INFEASIBLE, cp_model.UNKNOWN):
        raise RuntimeError('SOLVER_MODEL_ERROR: unexpected CP-SAT model status')
    solve_ms = solver.wall_time * 1000.0

    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        reasons = diagnose_conflicts(teams, orders, travel_sec) if status == cp_model.INFEASIBLE else []
        if not reasons:
            reasons = [
                "已证明当前模型无解；未提取最小冲突集。" if status == cp_model.INFEASIBLE
                else f"求解器返回 {status_name}，未证明无解；不得展示空路线为可行方案。"
            ]
        return CandidatePlan(
            strategy=weights.name,
            solver_status=status_name,
            feasible=False,
            solve_time_ms=round(solve_ms, 2),
            infeasibility_reasons=reasons,
            total_time_ms=round((time.perf_counter() - started) * 1000, 2),
        )

    # 重建每条路线
    routes: dict[str, list[RouteStop]] = {t.id: [] for t in teams}
    for k, team in enumerate(teams):
        if solver.value(arc[(k, START, END)]) == 1:
            continue
        cur = None
        for i in range(n_orders):
            if solver.value(arc[(k, START, i)]) == 1:
                cur = i
                break
        visited = set()
        while cur is not None and cur != END:
            assert cur not in visited, "检测到非法环路"
            visited.add(cur)
            order = pending_orders[cur]
            routes[team.id].append(
                RouteStop(
                    work_order_id=order.id,
                    assigned_team_id=team.id,
                    arrival_time=solver.value(arrival[cur]),
                    service_start=solver.value(service_start[cur]),
                    departure_time=solver.value(departure[cur]),
                    travel_start_time=(routes[team.id][-1].departure_time if routes[team.id] else team.available_from),
                    travel_seconds=travel_sec[(next(o.node for o in pending_orders if o.id == routes[team.id][-1].work_order_id) if routes[team.id] else team.start_node, order.node)],
                )
            )
            nxt = END
            for j in range(n_orders):
                if j != cur and solver.value(arc[(k, cur, j)]) == 1:
                    nxt = j
                    break
            cur = nxt

    unassigned_ids = [pending_orders[i].id for i in range(n_orders) if solver.value(unassigned[i]) == 1]

    plan = CandidatePlan(
        strategy=weights.name,
        solver_status=status_name,
        feasible=False,  # 只有独立校验通过后才可用。
        solve_time_ms=round(solve_ms, 2),
        routes=routes,
        unassigned_orders=unassigned_ids,
        objective_value=solver.objective_value,
        best_objective_bound=solver.best_objective_bound,
    )
    ok, violations, metrics, changes = independent_validate_and_evaluate(
        plan, teams, orders, travel_sec, event_effective_time, baseline_stops
    )
    plan.feasible = plan.validation_passed = ok
    plan.violations, plan.metrics, plan.changes = violations, metrics, changes
    plan.total_time_ms = round((time.perf_counter() - started) * 1000, 2)
    return plan


# ---------------------------------------------------------------------------
# 5. 独立约束校验器（完全不信任求解器，从头独立复核并计算所有指标）
# ---------------------------------------------------------------------------

def independent_validate_and_evaluate(
    plan: CandidatePlan,
    teams: list[TechnicianTeam],
    orders: list[WorkOrder],
    travel_sec: dict[tuple[str, str], int],
    event_effective_time: int = 0,
    baseline_stops: dict[str, RouteStop] | None = None,
    *, historical: bool = False,
) -> tuple[bool, list[str], dict[str, Any], list[dict[str, Any]]]:
    """返回 (is_valid, violations, metrics, changes)。"""
    try:
        validate_inputs(teams, orders, travel_sec, event_effective_time, baseline_stops, check_matrix=not historical)
    except ValueError as exc:
        return False, [str(exc)], {}, []
    if plan.solver_status not in {"OPTIMAL", "FEASIBLE"}:
        return False, [f"无可校验解: {plan.solver_status}"], {}, []
    violations: list[str] = []
    team_map = {t.id: t for t in teams}
    order_map = {o.id: o for o in orders}
    pending_ids = {o.id for o in orders if o.status == "PENDING"}

    seen_orders: dict[str, RouteStop] = {}
    total_travel_sec = 0
    normal_lateness_sec = 0
    normal_late_count = 0
    emergency_response_sec: dict[str, int] = {}

    for team_id, stops in plan.routes.items():
        if team_id not in team_map:
            violations.append(f"未知小组 ID: {team_id}")
            continue
        team = team_map[team_id]
        cur_node = team.start_node
        cur_time = team.available_from

        for stop in stops:
            if stop.work_order_id not in order_map:
                violations.append(f"未知工单 ID: {stop.work_order_id}")
                continue
            order = order_map[stop.work_order_id]

            # 1) 不得重新派发已完成/执行中任务
            if order.status != "PENDING":
                violations.append(f"工单 {order.id} 状态为 {order.status}，不得进入重排路线")

            # 2) 至多分配一次
            if order.id in seen_orders:
                violations.append(f"工单 {order.id} 被重复分配")
            seen_orders[order.id] = stop

            # 3) 归属小组一致 & 技能匹配 & 锁定小组
            if stop.assigned_team_id != team_id:
                violations.append(f"工单 {order.id} stop.assigned_team_id 与所在路线不一致")
            if not order.required_skills.issubset(team.skills):
                violations.append(f"小组 {team.id} 缺少工单 {order.id} 所需技能 {sorted(order.required_skills)}")
            if order.locked and order.locked_team_id and order.locked_team_id != team_id:
                violations.append(f"锁定工单 {order.id} 被擅自改派到 {team_id}（原锁定 {order.locked_team_id}）")

            if any(type(v) is not int for v in (stop.arrival_time, stop.service_start, stop.departure_time)):
                violations.append(f"工单 {order.id} 时间须为整数秒")
                continue

            # 4) 独立重算时间递推
            leg = (stop.travel_seconds if historical and stop.travel_seconds is not None
                   else travel_sec[(cur_node, order.node)])
            travel_start = cur_time if stop.travel_start_time is None else stop.travel_start_time
            if type(travel_start) is not int or travel_start < cur_time or type(leg) is not int or leg < 0:
                violations.append(f"工单 {order.id} 出发锚点/耗时非法")
                continue
            if not historical and stop.travel_seconds is not None and stop.travel_seconds != leg:
                violations.append(f"工单 {order.id} 行驶耗时与空间快照不一致")
            total_travel_sec += leg
            expected_arrival = travel_start + leg
            expected_service_start = max(expected_arrival, order.earliest_start)
            expected_departure = expected_service_start + order.service_seconds

            if stop.arrival_time != expected_arrival:
                violations.append(
                    f"工单 {order.id} 到达时间不一致：方案={stop.arrival_time}s，独立重算={expected_arrival}s"
                )
            if stop.service_start != expected_service_start:
                violations.append(
                    f"工单 {order.id} 服务开始时间不一致：方案={stop.service_start}s，独立重算={expected_service_start}s"
                )
            if stop.departure_time != expected_departure:
                violations.append(
                    f"工单 {order.id} 离开时间不一致：方案={stop.departure_time}s，独立重算={expected_departure}s"
                )

            # 5) 人员可用窗口
            if expected_arrival < team.available_from or expected_departure > team.available_to:
                violations.append(f"工单 {order.id} 超出小组 {team.id} 可用时段")

            if order.locked and expected_arrival > order.latest_arrival:
                violations.append(
                    f"锁定预约 {order.id} 到达超时: {expected_arrival} > {order.latest_arrival}"
                )

            # 6) 紧急 SLA 硬约束 vs 普通迟到统计
            if order.priority == "EMERGENCY":
                if expected_arrival > order.latest_arrival:
                    violations.append(
                        f"紧急工单 {order.id} 违反硬 SLA：到达 {sec_to_hm(expected_arrival)} > 上限 {sec_to_hm(order.latest_arrival)}"
                    )
                emergency_response_sec[order.id] = expected_arrival - (order.created_at if order.created_at is not None else event_effective_time)
            else:
                if expected_arrival > order.latest_arrival:
                    normal_lateness_sec += expected_arrival - order.latest_arrival
                    normal_late_count += 1

            cur_node = order.node
            cur_time = expected_departure

    # 7) 检查静默丢单 & 必分配工单
    declared_unassigned = set(plan.unassigned_orders)
    if len(declared_unassigned) != len(plan.unassigned_orders):
        violations.append("未分配列表存在重复 ID")
    if declared_unassigned - pending_ids:
        violations.append(f"未分配列表含未知或非待执行工单: {sorted(declared_unassigned - pending_ids)}")
    accounted = set(seen_orders.keys()) | declared_unassigned
    silent_dropped = pending_ids - accounted
    if silent_dropped:
        violations.append(f"检测到静默丢单: {sorted(silent_dropped)}")

    overlap = set(seen_orders.keys()) & declared_unassigned
    if overlap:
        violations.append(f"工单同时出现在已分配与未分配列表: {sorted(overlap)}")

    for oid in declared_unassigned & pending_ids:
        o = order_map[oid]
        if o.priority == "EMERGENCY":
            violations.append(f"紧急工单 {oid} 未被分配")
        if o.locked:
            violations.append(f"锁定工单 {oid} 被丢弃")

    # 8) 对比基线计算变更清单与扰动率
    changes: list[dict[str, Any]] = []
    team_changed_count = 0
    time_shifted_count = 0
    total_abs_shift_sec = 0
    if baseline_stops:
        for oid, base in baseline_stops.items():
            if oid not in pending_ids:
                continue
            new_stop = seen_orders.get(oid)
            if new_stop is None:
                team_changed_count += 1
                changes.append({"order_id": oid, "change": "UNASSIGNED", "old_team": base.assigned_team_id})
                continue
            t_chg = new_stop.assigned_team_id != base.assigned_team_id
            delta = new_stop.arrival_time - base.arrival_time
            if t_chg:
                team_changed_count += 1
            if delta != 0:
                time_shifted_count += 1
                total_abs_shift_sec += abs(delta)
            if t_chg or delta != 0:
                changes.append(
                    {
                        "order_id": oid,
                        "old_team": base.assigned_team_id,
                        "new_team": new_stop.assigned_team_id,
                        "old_arrival": sec_to_hm(base.arrival_time),
                        "new_arrival": sec_to_hm(new_stop.arrival_time),
                        "delta_min": round(delta / 60.0, 1),
                    }
                )

    adjustable_baseline_count = sum(1 for oid in (baseline_stops or {}) if oid in pending_ids)
    disruption_rate = (
        round(len(changes) / adjustable_baseline_count, 3) if adjustable_baseline_count > 0 else 0.0
    )

    metrics = {
        "total_travel_seconds": total_travel_sec,
        "normal_lateness_seconds": normal_lateness_sec,
        "total_abs_shift_seconds": total_abs_shift_sec,
        "emergency_response_seconds": emergency_response_sec,
        "pending_count": len(pending_ids),
        "normal_count": sum(o.status == "PENDING" and o.priority == "NORMAL" for o in orders),
        "emergency_count": sum(o.status == "PENDING" and o.priority == "EMERGENCY" for o in orders),
        "adjustable_baseline_count": adjustable_baseline_count,
        "unassigned_rate": round(len(declared_unassigned) / len(pending_ids), 3) if pending_ids else 0.0,
        "total_travel_min": round(total_travel_sec / 60.0, 1),
        "emergency_response_min": {k: round(v / 60.0, 1) for k, v in emergency_response_sec.items()},
        "normal_late_count": normal_late_count,
        "normal_lateness_min": round(normal_lateness_sec / 60.0, 1),
        "unassigned_count": len(declared_unassigned),
        "team_changed_count": team_changed_count,
        "time_shifted_count": time_shifted_count,
        "total_abs_shift_min": round(total_abs_shift_sec / 60.0, 1),
        "disruption_rate": disruption_rate,
        "hard_violations": len(violations),
    }
    return len(violations) == 0, violations, metrics, changes
