"""D2-D4 regression: no real Key, network, or road response is used."""
import asyncio
import copy
import time
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.domain.events import AdoptionRequest, SimulationRequest
from app.services.dispatch import DispatchError
from app.services.settings import Settings
from app.spatial.amap import AmapAdapter, KeyLimiter, SpatialError, SpatialSnapshot, shared_limiter
from app.optimizer.engine import (CandidatePlan, RouteStop, STRATEGIES, TechnicianTeam, WorkOrder,
                                  diagnose_conflicts, independent_validate_and_evaluate, solve_with_cpsat)
from app.optimizer.greedy import solve_greedy
from app.optimizer.snapshot import freeze_snapshot, simulated_execution_states, validate_composed_plan

ROOT = Path(__file__).resolve().parents[2]


class FakeClock:
    def __init__(self): self.now = 0
    def clock(self): return self.now
    async def sleep(self, delay): self.now += delay
    def limiter(self): return KeyLimiter(self.clock, self.sleep)


def test_key_shared_concurrent_retry_spacing_and_safe_logs(caplog):
    async def run():
        starts = []
        def upstream(request):
            starts.append(time.monotonic())
            return httpx.Response(503 if len(starts) == 1 else 200, json={'status': '1'})
        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client:
            a, b = AmapAdapter('private-test-key', client), AmapAdapter('private-test-key', client)
            assert a.limiter is b.limiter is shared_limiter('private-test-key')
            assert a.limiter is not shared_limiter('another-key')
            await asyncio.gather(a._get('/v3/distance', {}), b._get('/v3/distance', {}))
        assert len(starts) == 3
        assert all(y - x >= 0.5 for x, y in zip(starts, starts[1:]))
    caplog.set_level('INFO')
    asyncio.run(run())
    assert 'private-test-key' not in caplog.text


@pytest.mark.parametrize('code', ['10003', '10004', '10010', '10014', '10019', '10020', '10021', '10029', '10044'])
def test_quota_is_explicit_and_not_retried(code):
    async def run():
        requests = []
        def upstream(r):
            requests.append(r)
            return httpx.Response(200, json={'status': '0', 'infocode': code, 'info': 'private-test-key'})
        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client:
            with pytest.raises(SpatialError, match='配额') as error:
                await AmapAdapter('private-test-key', client, limiter=FakeClock().limiter())._get('/v3/distance', {})
            assert error.value.code == 'AMAP_QUOTA' and 'private-test-key' not in str(error.value)
        assert len(requests) == 1
    asyncio.run(run())


def test_timeout_bounded_retry_and_missing_edge_never_zero():
    async def run():
        attempts = []
        def timeout(r):
            attempts.append(r)
            raise httpx.ReadTimeout('secret URL', request=r)
        async with httpx.AsyncClient(transport=httpx.MockTransport(timeout)) as client:
            with pytest.raises(SpatialError) as error:
                await AmapAdapter('private-test-key', client, limiter=FakeClock().limiter())._get('/v3/distance', {})
            assert error.value.code == 'AMAP_UNAVAILABLE'
        assert len(attempts) == 3
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={'status': '1', 'results': []}))) as client:
            s = SpatialSnapshot('AMAP_LIVE', {'A': (113.3, 23.1), 'B': (113.4, 23.2)})
            with pytest.raises(SpatialError) as error:
                await AmapAdapter('private-test-key', client, limiter=FakeClock().limiter()).fill_matrix(s, ['A'], ['B'])
            assert error.value.code == 'AMAP_MISSING_EDGE'
            assert ('A', 'B') not in s.durations
    asyncio.run(run())


def amap_response(request):
    if request.url.path == '/v3/distance':
        origins = request.url.params['origins'].split('|')
        return httpx.Response(200, json={'status': '1', 'results': [
            {'origin_id': str(i + 1), 'dest_id': '1', 'duration': '120', 'distance': '650'} for i in range(len(origins))]})
    if request.url.path == '/v5/direction/driving':
        a, b = request.url.params['origin'], request.url.params['destination']
        return httpx.Response(200, json={'status': '1', 'route': {'paths': [{'steps': [{'polyline': f'{a};113.325,23.12;{b}'}]}]}})
    raise AssertionError('Unexpected host/path')


def test_incremental_reverse_batch_forward_n_and_used_edge_geometry_cache():
    async def run():
        requests = []
        def handler(r): requests.append(r); return amap_response(r)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            a = AmapAdapter('private-test-key', client, limiter=FakeClock().limiter())
            s = SpatialSnapshot('AMAP_LIVE', {x: (113.3 + i / 1000, 23.1) for i, x in enumerate(['S', 'A', 'B', 'C'])})
            await a.augment(s, 'E', (113.4, 23.12), ['S', 'A', 'B', 'C'], ['A', 'B', 'C'])
            assert len(requests) == 4
            assert len(requests[0].url.params['origins'].split('|')) == 4
            assert all(s.durations[x, 'E'] == 120 for x in ['S', 'A', 'B', 'C'])
            assert all(s.durations['E', x] == 120 for x in ['A', 'B', 'C'])
            assert ('E', 'S') not in s.durations
            points = await a.geometry(s, 'E', 'A')
            assert len(points) == 3
            assert await a.geometry(s, 'E', 'A') == points
            assert len(requests) == 5
    asyncio.run(run())


def tiny():
    teams = [TechnicianTeam('T1', 'A', frozenset({'LV'}), 'S', 0, 5000),
             TechnicianTeam('T2', 'B', frozenset({'HV'}), 'R', 0, 5000)]
    orders = [WorkOrder('W', 'locked', 'W', frozenset({'LV'}), 'NORMAL', 100, 0, 4000, locked=True, locked_team_id='T1')]
    matrix = {(a, b): 0 if a == b else 10 for a in ['S', 'R', 'W'] for b in ['S', 'R', 'W']}
    return teams, orders, matrix


def test_unavailable_locked_team_diagnosis_and_arc_pruning_workers():
    teams, orders, matrix = tiny()
    unavailable = [replace(teams[0], available_to=0), teams[1]]
    p = solve_with_cpsat(unavailable, orders, matrix, STRATEGIES['response'], workers=1)
    assert p.solver_status == 'INFEASIBLE'
    assert any('剩余可用时段不足' in r for r in p.infeasibility_reasons)
    assert any('剩余可用时段不足' in r for r in diagnose_conflicts(unavailable, orders, matrix))
    for workers in (1, 4):
        p = solve_with_cpsat(teams, orders, matrix, STRATEGIES['response'], workers=workers)
        assert p.feasible and p.validation_passed and not p.routes['T2']
    with pytest.raises(ValueError): solve_with_cpsat(teams, orders, matrix, STRATEGIES['cost'], workers=0)


def test_idle_departure_anchor_and_second_event_direct_freeze():
    teams, orders, matrix = tiny()
    # A real adopted suffix may not start until event boundary 1000.
    stop = RouteStop('W', 'T1', 1010, 1010, 1110, 1000, 10, 'SIMULATED')
    plan = CandidatePlan('adopted', 'FEASIBLE', True, 0, {'T1': [stop], 'T2': []}, [])
    assert independent_validate_and_evaluate(plan, teams, orders, matrix)[0]
    for event_time, phase in [(500, 'IDLE'), (1005, 'EN_ROUTE'), (1050, 'IN_SERVICE'), (1200, 'IDLE')]:
        states = simulated_execution_states(plan, teams, event_time)
        assert states['T1'].phase == phase
        snap = freeze_snapshot('adopted_v2', plan, teams, orders, matrix, event_time, states)
        assert snap.frozen_prefix['T1'] == ([] if event_time == 500 else [stop])
        if event_time == 500: assert snap.teams[0].available_from == 500
    bad = replace(stop, travel_start_time=-1)
    assert not independent_validate_and_evaluate(replace(plan, routes={'T1': [bad]}), teams, orders, matrix)[0]


def test_greedy_independently_validated_and_no_false_infeasibility():
    teams, orders, matrix = tiny()
    p = solve_greedy(teams, orders, matrix)
    assert p.feasible and p.validation_passed and p.routes['T1'][0].work_order_id == 'W'
    p = solve_greedy([replace(teams[0], available_to=0), teams[1]], orders, matrix)
    assert not p.feasible and p.solver_status == 'UNKNOWN'


def payload(event_id='e1', **updates):
    body = {'session_id': 'session', 'event_id': event_id, 'effective_time': 600, 'spatial_mode': 'SIMULATED',
            'workers': 1, 'time_budget_seconds': .2, 'base_schedule_version': 1,
            'event': {'kind': 'EMERGENCY_INSERT', 'location': {'longitude': 113.327, 'latitude': 23.116},
                      'required_skills': ['LV'], 'sla_seconds': 3600, 'service_seconds': 1200}}
    body.update(updates)
    return body


@pytest.fixture
def api():
    with TestClient(create_app(Settings(ROOT / 'scenarios', amap_web_key='private-test-key'),
                               transport=httpx.MockTransport(amap_response))) as client:
        client.app.state.dispatch.adapter.limiter = FakeClock().limiter()
        yield client


PATH = '/api/scenarios/gz_power_4x14'


def simulate(api, body):
    response = api.post(PATH + '/simulate', json=body)
    assert response.status_code == 200, response.text
    return response.json()


def adopt(api, bundle, *, version=None, candidate=None):
    c = candidate or next(c for c in bundle['candidates'] if c['feasible'])
    return api.post(PATH + '/adopt', json={'session_id': 'session', 'event_id': bundle['event_id'],
        'candidate_id': c['candidate_id'], 'base_schedule_version': version or bundle['base_schedule_version'], 'confirmed': True})


def test_simulate_idempotency_adopt_cas_second_event_reset(api):
    original = api.get(PATH).json()
    first = simulate(api, payload())
    assert api.get(PATH).json() == original  # Never mutate shared fixture/current active version.
    assert simulate(api, payload()) == first
    assert api.post(PATH + '/simulate', json=payload(effective_time=601)).status_code == 409
    parallel_candidate = simulate(api, payload('other'))
    adopted = adopt(api, first)
    assert adopted.status_code == 200, adopted.text
    assert adopted.json()['schedule_version'] == 2
    assert adopt(api, first).json() == adopted.json()  # adopt retry is exactly idempotent.
    conflict = adopt(api, parallel_candidate)
    assert conflict.status_code == 409 and conflict.json()['code'] == 'VERSION_CONFLICT'
    second = simulate(api, payload('e2', base_schedule_version=2, effective_time=900,
        event={'kind': 'TEAM_UNAVAILABLE', 'team_id': 'T4'}))
    assert second['base_schedule_version'] == 2
    assert all(c['composed_validation_passed'] for c in second['candidates'] if c['feasible'])
    second_adopted = adopt(api, second)
    assert second_adopted.status_code == 200, second_adopted.text
    assert second_adopted.json()['schedule_version'] == 3
    third = simulate(api, payload('e3', base_schedule_version=3, effective_time=1000))
    assert any(c['feasible'] for c in third['candidates'])
    reset = api.post(PATH + '/reset', json={'session_id': 'session'})
    assert reset.json()['schedule_version'] == 4 and len(reset.json()['orders']) == 14
    assert adopt(api, third).status_code == 409
    assert api.post(PATH + '/simulate', json=payload('rewind', base_schedule_version=3)).status_code == 409
    assert api.post(PATH + '/simulate', json=payload('unknown', base_schedule_version=4,
        event={'kind': 'TEAM_UNAVAILABLE', 'team_id': 'MISSING'})).status_code == 422


def test_locked_conflict_and_unknown_cannot_adopt(api):
    b = simulate(api, payload(event={'kind': 'TEAM_UNAVAILABLE', 'team_id': 'T1'}))
    assert all(c['solver_status'] == 'INFEASIBLE' and c['metrics'] is None and c['segments'] == [] for c in b['candidates'])
    assert any('剩余可用时段不足' in r for c in b['candidates'] for r in c['infeasibility_reasons'])
    assert adopt(api, b, candidate=b['candidates'][0]).status_code == 422


def test_live_preview_cache_incremental_only_and_ttl_expiry():
    requests = []
    def handler(r):
        requests.append(r)
        return amap_response(r)
    with TestClient(create_app(Settings(ROOT / 'scenarios', amap_web_key='private-test-key'), transport=httpx.MockTransport(handler))) as client:
        client.app.state.dispatch.adapter.limiter = FakeClock().limiter()
        first = simulate(client, payload('cache1', spatial_mode='AMAP_LIVE'))
        initial_queries = sum(r.url.path == '/v3/distance' for r in requests)
        pending = 14 - sum(len(route) for route in first['frozen_prefix'].values())
        assert initial_queries == 2 * pending + 1
        simulate(client, payload('cache2', spatial_mode='AMAP_LIVE'))
        second_queries = sum(r.url.path == '/v3/distance' for r in requests)
        assert second_queries - initial_queries == pending + 1
        state = client.app.state.dispatch.sessions['gz_power_4x14', 'session']
        assert state.version == 1 and len(state.orders) == 14  # Cache is not adoption.
        state.live.cache_started_at -= 301
        third = simulate(client, payload('cache3', spatial_mode='AMAP_LIVE'))
        third_queries = sum(r.url.path == '/v3/distance' for r in requests)
        assert third_queries - second_queries == initial_queries
        assert third['spatial_snapshot']['ttl_seconds'] == 300


def test_live_used_geometry_mode_history_and_no_secrets(api):
    b = simulate(api, payload(spatial_mode='AMAP_LIVE'))
    assert any(c['feasible'] for c in b['candidates'])
    for c in b['candidates']:
        if c['feasible']:
            assert c['validation_passed'] and c['composed_validation_passed']
            assert any(s['spatial_mode'] == 'AMAP_LIVE' and len(s['points']) == 3 for s in c['segments'])
            assert all(s['spatial_mode'] == 'SIMULATED' for s in c['segments'] if s['frozen'])
    assert 'private-test-key' not in str(b)
    result = adopt(api, b)
    assert result.status_code == 200, result.text
    b2 = simulate(api, payload('live-again', base_schedule_version=2, effective_time=3500, spatial_mode='AMAP_LIVE'))
    assert any(c['feasible'] for c in b2['candidates'])
    assert adopt(api, b2).status_code == 200
    mixed = simulate(api, payload('sim-again', base_schedule_version=3, effective_time=3600))
    assert any(c['feasible'] for c in mixed['candidates'])
    assert adopt(api, mixed).status_code == 200


def test_concurrent_duplicate_simulation_and_adoption_cas(api, monkeypatch):
    import app.services.dispatch as module
    original = module.solve_with_cpsat
    calls = []
    def counted(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)
    monkeypatch.setattr(module, 'solve_with_cpsat', counted)
    async def run():
        service = api.app.state.dispatch
        command = SimulationRequest.model_validate(payload())
        bundles = await asyncio.gather(*(service.simulate('gz_power_4x14', command) for _ in range(3)))
        assert bundles[0] == bundles[1] == bundles[2] and len(calls) == 3
        feasible = [c for c in bundles[0]['candidates'] if c['feasible']]
        requests = [AdoptionRequest(session_id='session', event_id='e1', candidate_id=c['candidate_id'],
                                    base_schedule_version=1, confirmed=True) for c in feasible[:2]]
        results = await asyncio.gather(*(service.adopt('gz_power_4x14', r) for r in requests), return_exceptions=True)
        assert len([r for r in results if isinstance(r, dict)]) == 1
        errors = [r for r in results if isinstance(r, DispatchError)]
        assert len(errors) == 1 and errors[0].code == 'VERSION_CONFLICT'
    api.portal.call(run)


def test_failed_spatial_request_can_retry_same_key_without_payload_reuse():
    quota = True
    def handler(r):
        if quota: return httpx.Response(200, json={'status': '0', 'infocode': '10003'})
        return amap_response(r)
    with TestClient(create_app(Settings(ROOT / 'scenarios', amap_web_key='private-test-key'), transport=httpx.MockTransport(handler))) as client:
        client.app.state.dispatch.adapter.limiter = FakeClock().limiter()
        body = payload(spatial_mode='AMAP_LIVE')
        response = client.post(PATH + '/simulate', json=body)
        assert response.status_code == 429 and response.json()['code'] == 'AMAP_QUOTA'
        quota = False
        assert client.post(PATH + '/simulate', json=body).status_code == 200
        assert client.post(PATH + '/simulate', json={**body, 'effective_time': 601}).status_code == 409


@pytest.mark.parametrize('size', [14, 16])
@pytest.mark.parametrize('event', ['insert', 'locked', 'unavailable'])
def test_target_scenarios_all_three_strategies_objective_and_coverage(api, size, event):
    body = payload(time_budget_seconds=1)
    if event != 'insert': body['event'] = {'kind': 'TEAM_UNAVAILABLE', 'team_id': 'T1' if event == 'locked' else 'T4'}
    response = api.post(f'/api/scenarios/gz_power_4x{size}/simulate', json=body)
    assert response.status_code == 200, response.text
    b = response.json()
    assert len(b['candidates']) == 3
    frozen_ids = {s['work_order_id'] for route in b['frozen_prefix'].values() for s in route}
    for c in b['candidates']:
        if event == 'locked':
            assert c['solver_status'] == 'INFEASIBLE' and c['metrics'] is None and not c['full_routes']
        else:
            assert c['feasible'] and c['validation_passed'] and c['composed_validation_passed']
            covered = [s['work_order_id'] for route in c['full_routes'].values() for s in route]
            assert len(covered) == len(set(covered))
            assert set(covered) | set(c['unassigned_orders']) == {o['id'] for o in b['orders']}
            assert frozen_ids <= set(covered)
            m, w = c['metrics'], STRATEGIES[c['strategy']]
            objective = (w.w_travel * m['total_travel_seconds'] + w.w_lateness * m['normal_lateness_seconds']
                + w.w_unassigned * m['unassigned_count'] + w.w_team_change * m['team_changed_count']
                + w.w_time_shift * m['total_abs_shift_seconds'] + w.w_emergency * sum(m['emergency_response_seconds'].values()))
            assert objective == c['objective_value']
            assert all(s['spatial_mode'] == 'SIMULATED' for s in c['segments'])


def test_no_live_key_or_upstream_geometry_never_silently_simulates():
    with TestClient(create_app(Settings(ROOT / 'scenarios'))) as api:
        r = api.post(PATH + '/simulate', json=payload(spatial_mode='AMAP_LIVE'))
        assert r.status_code == 503 and r.json()['code'] == 'AMAP_NOT_CONFIGURED'
    def broken(r):
        if r.url.path.endswith('driving'): return httpx.Response(200, json={'status': '1', 'route': {'paths': []}})
        return amap_response(r)
    with TestClient(create_app(Settings(ROOT / 'scenarios', amap_web_key='private-test-key'), transport=httpx.MockTransport(broken))) as api:
        api.app.state.dispatch.adapter.limiter = FakeClock().limiter()
        r = api.post(PATH + '/simulate', json=payload(spatial_mode='AMAP_LIVE'))
        assert r.status_code == 502 and r.json()['code'] == 'AMAP_GEOMETRY'
