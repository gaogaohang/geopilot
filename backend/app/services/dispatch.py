"""In-memory session workflow. Simulation never mutates the adopted schedule."""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import math
import time
from dataclasses import asdict, dataclass, field, replace
from uuid import uuid4

from app.domain.events import AdoptionRequest, EmergencyInsert, OrderUpdate, SimulationRequest
from app.optimizer.engine import (CandidatePlan, RouteStop, STRATEGIES, TechnicianTeam, WorkOrder,
                                  independent_validate_and_evaluate, solve_with_cpsat)
from app.optimizer.snapshot import (freeze_snapshot, simulated_execution_states, validate_composed_plan)
from app.spatial.amap import AmapAdapter, SpatialSnapshot


class DispatchError(Exception):
    def __init__(self, status: int, code: str, message: str):
        self.status, self.code, self.message = status, code, message
        super().__init__(message)


def digest(value) -> str:
    def canonical(v):
        if isinstance(v, dict): return {k: canonical(x) for k, x in v.items()}
        if isinstance(v, (set, frozenset)): return sorted(v)
        if isinstance(v, (list, tuple)): return [canonical(x) for x in v]
        return v
    return hashlib.sha256(json.dumps(canonical(value), sort_keys=True, ensure_ascii=True).encode()).hexdigest()


def simulated_leg(a, b) -> int:
    if a == b: return 0
    meters = math.hypot((a[0] - b[0]) * 102000, (a[1] - b[1]) * 111000)
    return max(60, round(meters / 7 + 90 + (25 if a[0] > b[0] else 0)))


@dataclass
class Session:
    scenario: object
    teams: list
    orders: list
    nodes: dict
    simulated: dict
    plan: CandidatePlan
    version: int = 1
    effective_time: int = 0
    unavailable: set = field(default_factory=set)
    events: dict = field(default_factory=dict)
    adoptions: dict = field(default_factory=dict)
    decisions: list = field(default_factory=list)
    live: SpatialSnapshot | None = None
    geometry: dict = field(default_factory=dict)


class DispatchService:
    def __init__(self, catalog, adapter: AmapAdapter, workers: int = 4, cache_ttl_seconds: int = 300):
        self.catalog, self.adapter, self.workers = catalog, adapter, workers
        self.cache_ttl_seconds = cache_ttl_seconds
        self.sessions: dict[tuple[str, str], Session] = {}
        self.lock = asyncio.Lock()
        self.tasks: set[asyncio.Task] = set()

    def _fresh(self, scenario_id) -> Session:
        scenario = self.catalog.get(scenario_id)
        if scenario is None:
            raise DispatchError(404, 'SCENARIO_NOT_FOUND', '场景不存在。')
        teams = [TechnicianTeam(t.id, t.name, t.skills, t.start_node, t.available_from, t.available_to, t.address) for t in scenario.teams]
        orders = [WorkOrder(o.id, o.name, o.node, o.required_skills, o.priority, o.service_seconds,
                            o.earliest_start, o.latest_arrival, o.status, o.locked, o.locked_team_id, o.created_at, o.address) for o in scenario.orders]
        nodes = {t.start_node: (t.location.longitude, t.location.latitude) for t in scenario.teams}
        nodes.update({o.node: (o.location.longitude, o.location.latitude) for o in scenario.orders})
        costs = {(a, b): sec for a, row in scenario.simulated_travel_seconds.items() for b, sec in row.items()}
        routes = {}
        by_id = {o.id: o for o in orders}
        for team in teams:
            prior, departure = team.start_node, team.available_from
            routes[team.id] = []
            for stop in scenario.initial_schedule.team_routes[team.id]:
                order = by_id[stop.work_order_id]
                routes[team.id].append(RouteStop(stop.work_order_id, team.id, stop.arrival_time, stop.service_start,
                    stop.departure_time, stop.travel_start_time if stop.travel_start_time is not None else departure,
                    costs[prior, order.node], 'SIMULATED'))
                prior, departure = order.node, stop.departure_time
        plan = CandidatePlan('provided_original', 'FEASIBLE', True, 0, routes,
                             list(scenario.initial_schedule.unassigned_order_ids), validation_passed=True)
        return Session(scenario, teams, orders, nodes, costs, plan)

    def _session(self, scenario_id, session_id):
        key = scenario_id, session_id
        if key not in self.sessions:
            if len(self.sessions) >= 64:
                raise DispatchError(429, 'SESSION_LIMIT', '本机内存会话已满，请重启服务清理。')
            self.sessions[key] = self._fresh(scenario_id)
        return self.sessions[key]

    async def simulate(self, scenario_id: str, command: SimulationRequest) -> dict:
        fingerprint = digest(command.model_dump())
        async with self.lock:
            state = self._session(scenario_id, command.session_id)
            if command.event_id in state.events:
                record = state.events[command.event_id]
                if record['fingerprint'] != fingerprint:
                    raise DispatchError(409, 'IDEMPOTENCY_CONFLICT', '同一 event_id 已用于不同参数。')
                task = record['task']
                # Failed spatial acquisition had no adoption side effect. An identical
                # retry may acquire again; different payloads still conflict above.
                if task.done() and not task.cancelled() and task.exception() is not None:
                    task = None
            else:
                task = None
            if task is None:
                if command.event_id not in state.events and len(state.events) >= 128:
                    raise DispatchError(429, 'EVENT_LIMIT', '会话事件已达内存上限，请使用新会话复演。')
                if command.base_schedule_version is not None and command.base_schedule_version != state.version:
                    raise DispatchError(409, 'VERSION_CONFLICT', '排程版本已变化，请刷新后重新推演。')
                if command.effective_time < state.effective_time:
                    raise DispatchError(422, 'TIME_REWIND', '连续事件时刻不得早于上次采用时刻。')
                if command.effective_time > min(t.available_to for t in state.teams):
                    raise DispatchError(422, 'TIME_OUTSIDE_SCENARIO', '事件时刻超出场景可用窗口。')
                if command.event.kind == 'TEAM_UNAVAILABLE' and command.event.team_id not in {t.id for t in state.teams}:
                    raise DispatchError(422, 'UNKNOWN_TEAM', '班组 ID 不存在。')
                frozen_state = copy.deepcopy(replace(state, events={}, adoptions={}))
                task = asyncio.create_task(self._run(frozen_state, command))
                self.tasks.add(task)
                task.add_done_callback(self.tasks.discard)
                # Retrieve background exceptions even when a disconnected caller leaves.
                task.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)
                state.events[command.event_id] = {'fingerprint': fingerprint, 'task': task}
        result = await asyncio.shield(task)
        async with self.lock:
            current = self.sessions.get((scenario_id, command.session_id))
            if (current is state and current.version == result['response']['base_schedule_version']
                    and result['spatial'].mode == 'AMAP_LIVE'):
                # Cache is not an adopted schedule. Repeated previews may reuse it.
                current.live = copy.deepcopy(result['spatial'])
        return copy.deepcopy(result['response'])

    async def _run(self, state: Session, command: SimulationRequest) -> dict:
        started = time.perf_counter()
        snapshot = freeze_snapshot(f'{state.scenario.id}_v{state.version}', state.plan, state.teams, state.orders,
            state.simulated, command.effective_time, simulated_execution_states(state.plan, state.teams, command.effective_time))
        teams = snapshot.teams
        unavailable = set(state.unavailable)
        if command.event.kind == 'TEAM_UNAVAILABLE': unavailable.add(command.event.team_id)
        teams = [replace(t, available_to=t.available_from) if t.id in unavailable else t for t in teams]
        additional, nodes, order_view = [], dict(state.nodes), state.scenario.model_dump(mode='json')['orders']
        order_view = copy.deepcopy(order_view)
        # Include previously adopted emergency orders, not only the base fixture.
        for o in state.orders:
            if o.id not in {x['id'] for x in order_view}:
                order_view.append(self._order_view(o, nodes[o.node]))
        snapshot_orders = list(snapshot.orders)
        full_orders = list(state.orders)
        if isinstance(command.event, EmergencyInsert):
            event = command.event
            oid = 'E_' + hashlib.sha256(command.event_id.encode()).hexdigest()[:16]
            node = oid + '_NODE'
            if oid in {o.id for o in state.orders}:
                raise DispatchError(409, 'EVENT_ALREADY_ACTIVE', '事件已在当前排程中，请使用新事件 ID。')
            order = WorkOrder(
                oid,
                event.name.strip() or '突发抢修工单',
                node,
                event.required_skills,
                'EMERGENCY',
                event.service_seconds,
                command.effective_time,
                command.effective_time + event.sla_seconds,
                created_at=command.effective_time,
                address=event.address.strip() or '广州突发抢修现场',
            )
            if order.latest_arrival > 604800:
                raise DispatchError(422, 'TIME_RANGE', 'SLA 超出支持的时间范围。')
            additional = [order]
            nodes[node] = event.location.longitude, event.location.latitude
            order_view.append(self._order_view(order, nodes[node]))
        elif isinstance(command.event, OrderUpdate):
            event = command.event
            idx = next((i for i, o in enumerate(snapshot_orders) if o.id == event.order_id), None)
            if idx is None:
                raise DispatchError(404, 'ORDER_NOT_FOUND', '目标工单不存在。')
            target = snapshot_orders[idx]
            if target.status != 'PENDING':
                raise DispatchError(422, 'ORDER_FROZEN', '已完成或执行中的冻结工单不可修改。')
            if event.latest_arrival < target.earliest_start:
                raise DispatchError(422, 'INVALID_ORDER_UPDATE', '最晚到达时刻不得早于最早开工时刻。')
            team_ids = {t.id for t in state.teams}
            if event.locked != (event.locked_team_id is not None) or (event.locked and event.locked_team_id not in team_ids):
                raise DispatchError(422, 'INVALID_ORDER_UPDATE', '锁定预约必须指定有效班组，解锁时不得绑定班组。')
            updated_pending = replace(
                target,
                locked=event.locked,
                locked_team_id=event.locked_team_id,
                latest_arrival=event.latest_arrival,
                service_seconds=event.service_seconds,
            )
            snapshot_orders[idx] = updated_pending
            snapshot = replace(snapshot, orders=snapshot_orders)
            full_orders = [
                replace(
                    o,
                    locked=event.locked,
                    locked_team_id=event.locked_team_id,
                    latest_arrival=event.latest_arrival,
                    service_seconds=event.service_seconds,
                ) if o.id == event.order_id else o
                for o in full_orders
            ]
            for ov in order_view:
                if ov['id'] == event.order_id:
                    ov['locked'] = event.locked
                    ov['locked_team_id'] = event.locked_team_id
                    ov['latest_arrival'] = event.latest_arrival
                    ov['service_seconds'] = event.service_seconds
        pending = [o.node for o in snapshot.orders if o.status == 'PENDING']
        old_nodes = list(dict.fromkeys([t.start_node for t in teams] + pending))
        if command.spatial_mode == 'SIMULATED':
            costs = dict(state.simulated)
            for a in nodes:
                for b in nodes:
                    if (a, b) not in costs: costs[a, b] = simulated_leg(nodes[a], nodes[b])
            spatial = SpatialSnapshot('SIMULATED', nodes, costs)
        else:
            self.adapter.ensure_configured()
            cached = state.live if state.live and time.monotonic() - state.live.cache_started_at < self.cache_ttl_seconds else None
            spatial = copy.deepcopy(cached) if cached else SpatialSnapshot('AMAP_LIVE', dict(nodes))
            spatial.nodes.update(nodes)
            await self.adapter.fill_matrix(spatial, old_nodes, pending)
            if additional:
                await self.adapter.augment(spatial, additional[0].node, nodes[additional[0].node], old_nodes, pending)
        orders = snapshot.orders + additional
        def optimize():
            return [solve_with_cpsat(teams, orders, spatial.durations, weights, command.effective_time,
                snapshot.baseline_stops, command.time_budget_seconds,
                workers=command.workers or self.workers) for weights in STRATEGIES.values()]
        plans = await asyncio.to_thread(optimize)
        candidates, internals = [], {}
        for plan in plans:
            candidate_id = f'{command.event_id}_{plan.strategy}'
            # Keep IDs bounded even when the caller uses a long event identifier.
            candidate_id = 'C_' + hashlib.sha256(candidate_id.encode()).hexdigest()[:24]
            composed_ok = False
            if plan.feasible:
                plan.routes = {tid: [replace(s, spatial_source=command.spatial_mode) for s in stops]
                               for tid, stops in plan.routes.items()}
                composed_ok, errors = validate_composed_plan(snapshot, plan, teams, spatial.durations, additional)
                if not composed_ok:
                    plan.feasible = plan.validation_passed = False
                    plan.violations.extend(errors)
            full = {tid: snapshot.frozen_prefix[tid] + plan.routes.get(tid, []) for tid in snapshot.frozen_prefix} if plan.feasible else {}
            segments = []
            if plan.feasible:
                for team in state.teams:
                    node = team.start_node
                    for stop in full[team.id]:
                        target = next(o.node for o in state.orders + additional if o.id == stop.work_order_id)
                        prefix = stop in snapshot.frozen_prefix[team.id]
                        mode = stop.spatial_source or 'SIMULATED'
                        if prefix:
                            points = state.geometry.get((node, target, mode))
                            if mode == 'AMAP_LIVE' and points is None:
                                # Stored adopted geometry must be present, never invent a live line.
                                raise DispatchError(500, 'GEOMETRY_INTEGRITY', '已采用的真实道路几何缺失。')
                        elif mode == 'AMAP_LIVE':
                            points = await self.adapter.geometry(spatial, node, target)
                        else: points = None
                        points = points if points is not None else [list(nodes[node]), list(nodes[target])]
                        segments.append({'team_id': team.id, 'from_node': node, 'to_node': target,
                                         'spatial_mode': mode, 'frozen': prefix, 'points': points})
                        node = target
            payload = asdict(plan)
            # No solution means no fake metrics or route geometry.
            if not plan.feasible: payload.update(metrics=None, changes=[], routes={})
            if plan.feasible:
                prefix_seconds = sum(s.travel_seconds or 0 for stops in snapshot.frozen_prefix.values() for s in stops)
                payload['metrics']['full_total_travel_seconds'] = prefix_seconds + plan.metrics['total_travel_seconds']
            payload.update(candidate_id=candidate_id, composed_validation_passed=composed_ok,
                           full_routes={tid: [asdict(s) for s in stops] for tid, stops in full.items()}, segments=segments)
            candidates.append(payload)
            internals[candidate_id] = {'plan': plan, 'full': full, 'segments': segments}
        response = {'scenario_id': state.scenario.id, 'session_id': command.session_id, 'event_id': command.event_id,
                    'base_schedule_version': state.version, 'effective_time': command.effective_time,
                    'spatial_mode': command.spatial_mode, 'data_mode': 'SIMULATED',
                    'geometry_mode': 'ROAD' if command.spatial_mode == 'AMAP_LIVE' else 'SCHEMATIC',
                    'spatial_snapshot': {'id': uuid4().hex, 'queried_at': spatial.queried_at,
                        'mode': spatial.mode, 'cache_policy': 'SESSION_MEMORY_ONLY',
                        'ttl_seconds': self.cache_ttl_seconds, 'last_queried_at': spatial.last_queried_at,
                        'historical_prefix_modes': sorted({s.spatial_source or 'SIMULATED' for stops in snapshot.frozen_prefix.values() for s in stops})},
                    'orders': order_view,
                    'frozen_prefix': {tid: [asdict(s) for s in stops] for tid, stops in snapshot.frozen_prefix.items()},
                    'candidates': candidates, 'total_time_ms': round((time.perf_counter() - started) * 1000, 2),
                    'metrics_scope': 'REMAINING_SUFFIX; full_total_travel_seconds additionally includes immutable history',
                    'baseline': {'source': 'DIRECT_FROZEN_ORIGINAL_NOT_RESOLVED',
                                 'routes': {tid: [asdict(s) for s in state.plan.routes[tid] if s.work_order_id in snapshot.baseline_stops] for tid in state.plan.routes}}}
        return {'response': response, 'candidates': internals, 'snapshot': snapshot, 'teams': teams,
                'additional': additional, 'orders': full_orders + additional, 'order_view': order_view,
                'nodes': nodes, 'spatial': spatial, 'unavailable': unavailable, 'command': command}

    @staticmethod
    def _order_view(o, point):
        return {**asdict(o), 'required_skills': sorted(o.required_skills),
                'location': {'longitude': point[0], 'latitude': point[1], 'coordinate_system': 'GCJ-02'}}

    async def adopt(self, scenario_id: str, command: AdoptionRequest) -> dict:
        async with self.lock:
            state = self._session(scenario_id, command.session_id)
            if command.event_id in state.adoptions:
                fingerprint, response = state.adoptions[command.event_id]
                if fingerprint != digest(command.model_dump()):
                    if command.base_schedule_version != state.version:
                        raise DispatchError(409, 'VERSION_CONFLICT', '旧排程版本不能覆盖新版本。')
                    raise DispatchError(409, 'IDEMPOTENCY_CONFLICT', '该事件已采用另一候选。')
                return copy.deepcopy(response)
            if command.base_schedule_version != state.version:
                raise DispatchError(409, 'VERSION_CONFLICT', '旧排程版本不能覆盖新版本。')
            record = state.events.get(command.event_id)
            if not record or not record['task'].done():
                raise DispatchError(409, 'CANDIDATE_NOT_READY', '候选方案未完成或不存在。')
            if record['task'].exception():
                raise DispatchError(409, 'CANDIDATE_FAILED', '本次空间获取或推演失败，不能采用。')
            result = record['task'].result()
            if result['response']['base_schedule_version'] != state.version:
                raise DispatchError(409, 'VERSION_CONFLICT', '候选基于旧排程，请重新推演。')
            selected = result['candidates'].get(command.candidate_id)
            if not selected or not selected['plan'].feasible:
                raise DispatchError(422, 'CANDIDATE_NOT_FEASIBLE', '只能人工采用通过独立校验的可行候选。')
            ok, violations = validate_composed_plan(result['snapshot'], selected['plan'], result['teams'],
                                                     result['spatial'].durations, result['additional'])
            if not ok:
                raise DispatchError(422, 'VALIDATION_FAILED', '采用前独立复核失败。')
            # Revalidate full historic schedule, including planned idle intervals and new coverage.
            full_plan = replace(selected['plan'], routes=selected['full'])
            ok, violations, _, _ = independent_validate_and_evaluate(full_plan, state.teams, result['orders'],
                state.simulated, historical=True)
            if not ok:
                raise DispatchError(422, 'COMPOSITION_FAILED', '全排程拼接/历史复核失败。')
            state.plan, state.orders, state.nodes = full_plan, result['orders'], result['nodes']
            state.version += 1
            state.effective_time = result['command'].effective_time
            state.unavailable = result['unavailable']
            if result['spatial'].mode == 'SIMULATED': state.simulated = result['spatial'].durations
            else: state.live = result['spatial']
            for segment in selected['segments']:
                state.geometry[segment['from_node'], segment['to_node'], segment['spatial_mode']] = segment['points']
            state.decisions.append({'event_id': command.event_id, 'candidate_id': command.candidate_id,
                                    'base_schedule_version': command.base_schedule_version, 'new_version': state.version,
                                    'effective_time': state.effective_time, 'spatial_mode': result['spatial'].mode,
                                    'strategy': selected['plan'].strategy})
            response = self._view(state, command.session_id, result['order_view'], selected['segments'])
            state.adoptions[command.event_id] = digest(command.model_dump()), copy.deepcopy(response)
            return response

    def _view(self, state, session_id, orders=None, segments=None):
        return {'scenario_id': state.scenario.id, 'session_id': session_id, 'schedule_version': state.version,
                'effective_time': state.effective_time, 'orders': orders or [self._order_view(o, state.nodes[o.node]) for o in state.orders],
                'team_routes': {tid: [asdict(s) for s in stops] for tid, stops in state.plan.routes.items()},
                'unassigned_order_ids': state.plan.unassigned_orders,
                'unavailable_team_ids': sorted(state.unavailable), 'segments': segments or [],
                'decision_log': copy.deepcopy(state.decisions)}

    async def reset(self, scenario_id, session_id):
        async with self.lock:
            old = self._session(scenario_id, session_id)
            fresh = self._fresh(scenario_id)
            fresh.version = old.version + 1  # Monotonic CAS prevents pre-reset candidate adoption.
            fresh.events, fresh.adoptions = old.events, old.adoptions
            fresh.decisions = old.decisions + [{'action': 'RESET', 'new_version': fresh.version}]
            self.sessions[scenario_id, session_id] = fresh
            return self._view(fresh, session_id)

    async def close(self):
        if self.tasks: await asyncio.gather(*self.tasks, return_exceptions=True)
