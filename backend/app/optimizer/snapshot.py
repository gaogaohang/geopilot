"""P1 原执行排程直接冻结；纯计算，不调用求解器。时间单位：08:00 起整数秒。"""
from __future__ import annotations

from dataclasses import dataclass, replace

from .engine import (
    CandidatePlan, RouteStop, TechnicianTeam, WorkOrder,
    independent_validate_and_evaluate,
)


@dataclass(frozen=True)
class ExecutionState:
    phase: str  # IDLE / EN_ROUTE / WAITING / IN_SERVICE
    current_work_order_id: str | None = None


@dataclass(frozen=True)
class FrozenSnapshot:
    source_schedule_id: str
    effective_time: int
    teams: list[TechnicianTeam]
    orders: list[WorkOrder]
    baseline_stops: dict[str, RouteStop]
    frozen_prefix: dict[str, list[RouteStop]]
    original_unassigned_ids: tuple[str, ...]
    # 元组内 RouteStop 与 frozenset 均不可变，用于复核外层可变容器未被改写。
    prefix_reference: tuple[tuple[str, tuple[RouteStop, ...]], ...]
    start_reference: tuple[TechnicianTeam, ...]


def _clock_state(stops: list[RouteStop], team: TechnicianTeam, t: int) -> ExecutionState:
    """仅供自建模拟执行记录使用；真实现场不可用钟表代替执行记录。"""
    previous_departure = team.available_from
    for stop in stops:
        if stop.departure_time <= t:
            previous_departure = stop.departure_time
            continue
        planned_start = previous_departure if stop.travel_start_time is None else stop.travel_start_time
        if t < planned_start:
            return ExecutionState("IDLE")
        if t < stop.arrival_time:
            return ExecutionState("EN_ROUTE", stop.work_order_id)
        if t < stop.service_start:
            return ExecutionState("WAITING", stop.work_order_id)
        return ExecutionState("IN_SERVICE", stop.work_order_id)
    return ExecutionState("IDLE")


def simulated_execution_states(
    original: CandidatePlan, teams: list[TechnicianTeam], effective_time: int,
) -> dict[str, ExecutionState]:
    return {team.id: _clock_state(original.routes.get(team.id, []), team, effective_time)
            for team in teams}


def freeze_snapshot(
    source_schedule_id: str,
    original: CandidatePlan,
    teams: list[TechnicianTeam],
    orders: list[WorkOrder],
    travel_sec: dict[tuple[str, str], int],
    effective_time: int,
    execution_states: dict[str, ExecutionState],
) -> FrozenSnapshot:
    """原停靠记录不变；完成和当前承诺前缀冻结，剩余记录直接成为基线。

    本 Spike 接受已经校验、按模型精确递推的执行排程；迟到等执行偏差先回填并
    处理，线上需适配实际执行时间而不能直接使用本函数模拟真实现场。
    """
    if not source_schedule_id or type(effective_time) is not int or effective_time < 0:
        raise ValueError("SNAPSHOT_INVALID: 缺原排程版本或事件时间非法")
    if any(o.status != "PENDING" for o in orders):
        raise ValueError("SNAPSHOT_INVALID: 输入须为完整原排程，不能将上次剩余快照冒充原排程")
    # 校验原排程时事件起点是原始基准，不是新事件时刻。
    ok, violations, _, _ = independent_validate_and_evaluate(original, teams, orders, travel_sec, historical=True)
    if not ok:
        raise ValueError(f"SNAPSHOT_INVALID: 原排程校验失败: {violations}")
    if set(execution_states) != {t.id for t in teams}:
        raise ValueError("SNAPSHOT_INVALID: 执行记录未覆盖全部小组或含未知小组")
    frozen: dict[str, list[RouteStop]] = {}
    baseline: dict[str, RouteStop] = {}
    statuses: dict[str, str] = {}
    new_teams: list[TechnicianTeam] = []
    for team in teams:
        if effective_time > team.available_to:
            raise ValueError("SNAPSHOT_INVALID: 事件超出小组原可用截止时刻")
        stops = original.routes.get(team.id, [])
        state = execution_states[team.id]
        expected = _clock_state(stops, team, effective_time)
        # 在预计出发的同一秒，执行记录可明确表示尚未出发（IDLE）。
        remaining = [s for s in stops if s.departure_time > effective_time]
        completed = [s for s in stops if s.departure_time <= effective_time]
        departure_boundary = ((remaining[0].travel_start_time if remaining[0].travel_start_time is not None
                               else completed[-1].departure_time if completed else team.available_from)
                              if remaining else completed[-1].departure_time if completed else team.available_from)
        not_departed = (state == ExecutionState("IDLE") and expected.phase == "EN_ROUTE"
                        and effective_time == departure_boundary)
        if state != expected and not not_departed:
            raise ValueError(f"SNAPSHOT_INVALID: {team.id} 执行记录与时间不一致: {state} != {expected}")
        prefix = list(completed)
        for stop in completed:
            statuses[stop.work_order_id] = "COMPLETED"
        order_map = {o.id: o for o in orders}
        # 节点不能假定等于工单 ID。
        node = order_map[prefix[-1].work_order_id].node if prefix else team.start_node
        # Future planned departure is not a commitment while IDLE.
        available = max(effective_time, team.available_from, completed[-1].departure_time if completed else 0)
        if state.phase != "IDLE":
            if not remaining or remaining[0].work_order_id != state.current_work_order_id:
                raise ValueError("SNAPSHOT_INVALID: 当前执行单不是下一停靠点")
            committed = remaining.pop(0)
            prefix.append(committed)
            statuses[committed.work_order_id] = "IN_PROGRESS"
            node = order_map[committed.work_order_id].node
            available = committed.departure_time
        frozen[team.id] = prefix
        new_teams.append(replace(team, start_node=node, available_from=available))
        # 保留同一个 frozen RouteStop 值，不重算到达时间或换组。
        for stop in remaining:
            baseline[stop.work_order_id] = stop
    new_orders = [replace(o, status=statuses.get(o.id, "PENDING")) for o in orders]
    return FrozenSnapshot(source_schedule_id, effective_time, new_teams, new_orders,
                          baseline, frozen, tuple(original.unassigned_orders),
                          tuple((tid, tuple(stops)) for tid, stops in sorted(frozen.items())),
                          tuple(new_teams))


def mark_unavailable_after_commitment(snapshot: FrozenSnapshot, team_id: str) -> list[TechnicianTeam]:
    """目录保留该组；当前承诺结束后零剩余窗口，不支持立即中断服务。"""
    if team_id not in {t.id for t in snapshot.teams}:
        raise ValueError("INPUT_INVALID: 不可用人员不存在")
    return [replace(t, available_to=t.available_from) if t.id == team_id else t
            for t in snapshot.teams]


def validate_composed_plan(
    snapshot: FrozenSnapshot,
    candidate: CandidatePlan,
    teams: list[TechnicianTeam],
    travel_sec: dict[tuple[str, str], int],
    additional_orders: list[WorkOrder] | None = None,
) -> tuple[bool, list[str]]:
    """检查当前保存的冻结前缀和候选后缀；采用时还需外部 schedule 版本 CAS。

    前缀与冻结时的不可变引用比较，不允许候选覆盖它；本函数没有写操作。
    只允许事件缩短可用截止窗口，不允许改写起点、技能或延后可用时刻。
    """
    orders = snapshot.orders + (additional_orders or [])
    ok, violations, _, _ = independent_validate_and_evaluate(
        candidate, teams, orders, travel_sec, snapshot.effective_time, snapshot.baseline_stops,
    )
    if tuple((tid, tuple(stops)) for tid, stops in sorted(snapshot.frozen_prefix.items())) != snapshot.prefix_reference:
        violations.append("冻结前缀记录被改写")
    by_id = {o.id: o for o in orders}
    team_map = {t.id: t for t in teams}
    if set(team_map) != {t.id for t in snapshot.start_reference}:
        violations.append("冻结小组目录被改写")
    for anchor in snapshot.start_reference:
        team = team_map.get(anchor.id)
        if team is None or replace(team, available_to=anchor.available_to) != anchor or not (
            anchor.available_from <= team.available_to <= anchor.available_to
        ):
            violations.append(f"冻结起点/可用窗口被改写: {anchor.id}")
    for tid, prefix in snapshot.frozen_prefix.items():
        if not prefix:
            continue
        last = prefix[-1]
        team = team_map.get(tid)
        if team is None or team.start_node != by_id[last.work_order_id].node or team.available_from != max(
            snapshot.effective_time, last.departure_time
        ):
            violations.append(f"冻结前缀拼接不一致: {tid}")
    return ok and not violations, violations
