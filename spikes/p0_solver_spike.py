#!/usr/bin/env python3
"""
P0-04 求解器与独立约束校验器最小 Spike（OR-Tools CP-SAT）

验证目标（对应 GEOPILOT_MASTER.md 第 4 节 & 第 11 节 P0-04）：
  1. 2 小组、5 普通工单的基础排程（技能约束、时间窗、服务时长、有向耗时矩阵）
  2. 08:30 快照动态紧急插单：保留已完成/执行中任务与锁定任务，三策略求解对比
     （response / stability / cost），验证真实求解下的多目标取舍
  3. 无可行解场景（SLA 物理不可达、技能无人具备）：严格返回 INFEASIBLE，绝不静默放宽硬约束
  4. 独立约束校验器：脱离求解器独立重算时间递推、全部硬约束与核心指标，并做篡改反向测试

数据声明：
  本脚本仅使用自建合成模拟数据（非高德真实路网），仅用于 P0 算法可行性验证。
"""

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


@dataclass(frozen=True)
class RouteStop:
    work_order_id: str
    assigned_team_id: str
    arrival_time: int
    service_start: int
    departure_time: int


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


# ---------------------------------------------------------------------------
# 2. 合成有向路网耗时矩阵（单位：秒；明确模拟有向不对称特性）
# ---------------------------------------------------------------------------

def build_synthetic_travel_matrix() -> dict[tuple[str, str], int]:
    """
    构建 2 站点 + 5 普通工单 + 紧急工单节点的合成有向耗时矩阵（秒）。
    节点布局思路（模拟广州天河-珠江新城-海珠）：
      - D1 / W1 / W2 / W4 偏北（天河片区）
      - D2 / W3 / W5 偏南（海珠片区）
      - E1 位于跨江偏南（离 D2 极近 8 分钟，但 T2 原线要走 D2->W3->W5；
        离 W1 较近 22 分钟，且 E1->W4->W2 串行顺路总里程最短）
    """
    nodes = ["D1", "D2", "W1", "W2", "W3", "W4", "W5", "E1", "E_SLA", "E_SKILL"]
    # 基础分钟表（未列出双向则补充有向偏移）
    base_min: dict[tuple[str, str], int] = {
        # D1 出发
        ("D1", "W1"): 6,  ("D1", "W2"): 16, ("D1", "W3"): 28, ("D1", "W4"): 12, ("D1", "W5"): 30, ("D1", "E1"): 24,
        # D2 出发
        ("D2", "W1"): 26, ("D2", "W2"): 32, ("D2", "W3"): 10, ("D2", "W4"): 22, ("D2", "W5"): 14, ("D2", "E1"): 8,
        # W1 出发（T1 在 08:40 完工后的重排起点）
        ("W1", "W2"): 14, ("W1", "W3"): 26, ("W1", "W4"): 10, ("W1", "W5"): 28, ("W1", "E1"): 20, ("W1", "E_SLA"): 18, ("W1", "E_SKILL"): 15,
        # W2 出发
        ("W2", "W1"): 15, ("W2", "W3"): 30, ("W2", "W4"): 12, ("W2", "W5"): 24, ("W2", "E1"): 18,
        # W3 出发
        ("W3", "W1"): 28, ("W3", "W2"): 34, ("W3", "W4"): 20, ("W3", "W5"): 12, ("W3", "E1"): 14,
        # W4 出发
        ("W4", "W1"): 11, ("W4", "W2"): 10, ("W4", "W3"): 22, ("W4", "W5"): 18, ("W4", "E1"): 12,
        # W5 出发
        ("W5", "W1"): 30, ("W5", "W2"): 26, ("W5", "W3"): 13, ("W5", "W4"): 19, ("W5", "E1"): 16,
        # E1 出发（E1 接 W4/W2 顺路，但 E1 回 W3 需要跨桥绕行 22 分钟）
        ("E1", "W1"): 22, ("E1", "W2"): 12, ("E1", "W3"): 22, ("E1", "W4"): 8,  ("E1", "W5"): 15,
        # 不可行测试节点
        ("D1", "E_SLA"): 20, ("D2", "E_SLA"): 25, ("W2", "E_SLA"): 16, ("W3", "E_SLA"): 22, ("W4", "E_SLA"): 14, ("W5", "E_SLA"): 20, ("E1", "E_SLA"): 15,
        ("D1", "E_SKILL"): 12, ("D2", "E_SKILL"): 12, ("W2", "E_SKILL"): 12, ("W3", "E_SKILL"): 12, ("W4", "E_SKILL"): 12, ("W5", "E_SKILL"): 12, ("E1", "E_SKILL"): 12,
    }
    matrix: dict[tuple[str, str], int] = {}
    for u in nodes:
        for v in nodes:
            if u == v:
                matrix[(u, v)] = 0
            elif (u, v) in base_min:
                matrix[(u, v)] = base_min[(u, v)] * 60
            elif (v, u) in base_min:
                # 若仅定义了反向，加 2 分钟模拟单行道/跨江有向不对称
                matrix[(u, v)] = (base_min[(v, u)] + 2) * 60
            else:
                matrix[(u, v)] = 25 * 60
    return matrix


# ---------------------------------------------------------------------------
# 3. 前置冲突诊断（用于在不可行时给出可核实的客观证据）
# ---------------------------------------------------------------------------

def validate_inputs(
    teams: list[TechnicianTeam],
    orders: list[WorkOrder],
    travel_sec: dict[tuple[str, str], int],
    event_effective_time: int = 0,
    baseline_stops: dict[str, RouteStop] | None = None,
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
        require(type(order.locked) is bool, "locked 须为布尔值")
        require((order.locked and order.locked_team_id in team_ids)
                or (not order.locked and order.locked_team_id is None),
                f"工单 {order.id} locked_team_id 非法")
        require(isinstance(order.required_skills, (set, frozenset))
                and all(isinstance(s, str) and s.strip() for s in order.required_skills), "所需技能格式非法")
    nodes = {t.start_node for t in teams} | {o.node for o in orders if o.status == "PENDING"}
    for u in nodes:
        for v in nodes:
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
    shortest = {(u, v): travel_sec[(u, v)] for u in nodes for v in nodes}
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
    time_limit_seconds: float = 5.0,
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
    arc: dict[tuple[int, int, int], cp_model.IntVar] = {}

    for k, team in enumerate(teams):
        # 允许车辆空跑：START -> END
        arc[(k, START, END)] = model.new_bool_var(f"arc_{k}_S_E")
        for i in range(n_orders):
            arc[(k, START, i)] = model.new_bool_var(f"arc_{k}_S_{i}")
            arc[(k, i, END)] = model.new_bool_var(f"arc_{k}_{i}_E")
            for j in range(n_orders):
                if i != j:
                    arc[(k, i, j)] = model.new_bool_var(f"arc_{k}_{i}_{j}")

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
            model.add(resp_var >= arrival[i] - event_effective_time)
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
    solver.parameters.num_search_workers = 1
    solver.parameters.random_seed = 20261213
    status = solver.solve(model)
    status_name = solver.status_name(status)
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
) -> tuple[bool, list[str], dict[str, Any], list[dict[str, Any]]]:
    """返回 (is_valid, violations, metrics, changes)。"""
    try:
        validate_inputs(teams, orders, travel_sec, event_effective_time, baseline_stops)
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
            leg = travel_sec[(cur_node, order.node)]
            total_travel_sec += leg
            expected_arrival = cur_time + leg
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
                emergency_response_sec[order.id] = expected_arrival - event_effective_time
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


def format_routes(routes: dict[str, list[RouteStop]]) -> str:
    lines = []
    for tid, stops in routes.items():
        if not stops:
            lines.append(f"  {tid}: (空闲)")
            continue
        seq = " -> ".join(
            f"{s.work_order_id}[到{sec_to_hm(s.arrival_time)}/开{sec_to_hm(s.service_start)}/完{sec_to_hm(s.departure_time)}]"
            for s in stops
        )
        lines.append(f"  {tid}: {seq}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 6. 运行 4 个 P0-04 验证用例 + 校验器反向自测
# ---------------------------------------------------------------------------

def main() -> int:
    travel = build_synthetic_travel_matrix()

    print("=== [Case 1] 基础全局排程（08:00 快照：2 小组、5 普通工单） ===")
    teams_0800 = [
        TechnicianTeam("T1", "天河一班", frozenset({"HV", "LV", "METER"}), "D1", hm_to_sec("08:00"), hm_to_sec("12:00")),
        TechnicianTeam("T2", "海珠二班", frozenset({"LV", "METER"}), "D2", hm_to_sec("08:00"), hm_to_sec("12:00")),
    ]
    orders_0800 = [
        WorkOrder("W1", "低压巡检", "W1", frozenset({"LV"}), "NORMAL", 34 * 60, hm_to_sec("08:00"), hm_to_sec("08:30")),
        WorkOrder("W2", "高压配电箱检修", "W2", frozenset({"HV"}), "NORMAL", 30 * 60, hm_to_sec("08:30"), hm_to_sec("10:30")),
        WorkOrder("W3", "表计预约更换", "W3", frozenset({"METER"}), "NORMAL", 25 * 60, hm_to_sec("08:15"), hm_to_sec("09:00"), locked=True, locked_team_id="T2"),
        WorkOrder("W4", "低压线路排查", "W4", frozenset({"LV"}), "NORMAL", 25 * 60, hm_to_sec("08:45"), hm_to_sec("10:30")),
        WorkOrder("W5", "低压故障复查", "W5", frozenset({"LV"}), "NORMAL", 25 * 60, hm_to_sec("08:50"), hm_to_sec("10:30")),
    ]

    base_plan = solve_with_cpsat(teams_0800, orders_0800, travel, STRATEGIES["cost"], event_effective_time=0)
    ok, viol, metrics, _ = independent_validate_and_evaluate(base_plan, teams_0800, orders_0800, travel, 0)
    print(f"状态: {base_plan.solver_status} | 求解耗时: {base_plan.solve_time_ms} ms | 独立校验: {'PASS' if ok else 'FAIL'}")
    print(format_routes(base_plan.routes))
    print(f"指标: {metrics}")
    assert ok, f"基础排程校验失败: {viol}"

    # 原排程只求解一次；事件时刻直接冻结，绝不重算基线或修改 W3 时间窗。
    from p1_snapshot import freeze_snapshot, simulated_execution_states

    print("\n=== [Case 2] 08:30 直接冻结实际原排程 + 紧急插单（三策略） ===")
    event_t = hm_to_sec("08:30")
    snapshot = freeze_snapshot(
        "p0-original-v1", base_plan, teams_0800, orders_0800, travel, event_t,
        simulated_execution_states(base_plan, teams_0800, event_t),
    )
    teams_0830, orders_0830_base = snapshot.teams, snapshot.orders
    snap_base_stops = snapshot.baseline_stops
    print("冻结前缀（保留原记录）:")
    print(format_routes(snapshot.frozen_prefix))
    print(f"剩余基线工单: {sorted(snap_base_stops)}")

    emergency_e1 = WorkOrder(
        "E1", "突发配电房跳闸抢修", "E1", frozenset({"LV"}), "EMERGENCY", 20 * 60,
        earliest_start=event_t, latest_arrival=hm_to_sec("09:10"),
    )
    orders_0830_with_e1 = orders_0830_base + [emergency_e1]

    for strat_key in ("response", "stability", "cost"):
        plan = solve_with_cpsat(
            teams_0830,
            orders_0830_with_e1,
            travel,
            STRATEGIES[strat_key],
            event_effective_time=event_t,
            baseline_stops=snap_base_stops,
        )
        ok, viol, metrics, changes = independent_validate_and_evaluate(
            plan, teams_0830, orders_0830_with_e1, travel, event_t, snap_base_stops
        )
        print(f"\n--- 策略 [{strat_key}] | 状态={plan.solver_status} | 求解={plan.solve_time_ms}ms | 校验={'PASS' if ok else 'FAIL'} ---")
        print(format_routes(plan.routes))
        print(f"指标: {metrics}")
        print(f"变更明细 ({len(changes)}项): {changes}")
        assert ok, f"策略 {strat_key} 校验失败: {viol}"

    # --- Case 3: 不可行场景 A（SLA 物理不可达） ---
    print("\n=== [Case 3] 不可行场景 A：高压紧急单 SLA 物理不可达 ===")
    e_bad_sla = WorkOrder(
        "E_SLA", "特级高压故障(超紧SLA)", "E_SLA", frozenset({"HV"}), "EMERGENCY", 20 * 60,
        earliest_start=event_t, latest_arrival=hm_to_sec("08:50"),  # T1 08:40 出发 + 18分钟 = 08:58 > 08:50
    )
    plan_sla = solve_with_cpsat(teams_0830, orders_0830_base + [e_bad_sla], travel, STRATEGIES["response"], event_t, snap_base_stops)
    print(f"状态: {plan_sla.solver_status} | feasible={plan_sla.feasible} | 耗时={plan_sla.solve_time_ms}ms")
    print(f"不可行原因: {plan_sla.infeasibility_reasons}")
    assert plan_sla.solver_status == "INFEASIBLE" and not plan_sla.feasible

    # --- Case 4: 不可行场景 B（无匹配技能） ---
    print("\n=== [Case 4] 不可行场景 B：所需特种技能无人具备 ===")
    e_bad_skill = WorkOrder(
        "E_SKILL", "特种吊车抢修", "E_SKILL", frozenset({"TRANSFORMER_CRANE"}), "EMERGENCY", 30 * 60,
        earliest_start=event_t, latest_arrival=hm_to_sec("10:00"),
    )
    plan_skill = solve_with_cpsat(teams_0830, orders_0830_base + [e_bad_skill], travel, STRATEGIES["response"], event_t, snap_base_stops)
    print(f"状态: {plan_skill.solver_status} | feasible={plan_skill.feasible} | 耗时={plan_skill.solve_time_ms}ms")
    print(f"不可行原因: {plan_skill.infeasibility_reasons}")
    assert plan_skill.solver_status == "INFEASIBLE" and not plan_skill.feasible

    # --- Case 5: 独立校验器反向自测（故意静默丢单 + 篡改到达时间） ---
    print("\n=== [Case 5] 独立校验器反向自测（确认能捕获静默丢单与时间篡改） ===")
    tampered = CandidatePlan(
        strategy="tampered",
        solver_status="FEASIBLE",
        feasible=True,
        solve_time_ms=0.0,
        routes={
            "T1": [RouteStop("W2", "T1", hm_to_sec("08:41"), hm_to_sec("08:41"), hm_to_sec("09:11"))],  # 故意篡改到达时间
            "T2": [RouteStop("W3", "T2", hm_to_sec("08:40"), hm_to_sec("08:40"), hm_to_sec("09:05"))],  # 故意静默丢掉 W4, W5
        },
        unassigned_orders=[],
    )
    ok_t, viol_t, _, _ = independent_validate_and_evaluate(tampered, teams_0830, orders_0830_base, travel, event_t)
    print(f"篡改方案校验结果: {'PASS' if ok_t else 'BLOCKED (符合预期)'}")
    for v in viol_t:
        print(f"  - 捕获违规: {v}")
    assert not ok_t and len(viol_t) >= 2

    print("\nALL P0-04 CHECKS PASSED.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
