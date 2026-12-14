"""Formal engine negative regressions independent of spikes/ imports."""
from copy import deepcopy
from dataclasses import replace

import pytest

from app.optimizer.engine import (CandidatePlan, RouteStop, STRATEGIES, TechnicianTeam, WorkOrder,
                                  diagnose_conflicts, independent_validate_and_evaluate, solve_with_cpsat)
from app.optimizer.snapshot import (freeze_snapshot, simulated_execution_states, validate_composed_plan)


def fixture():
    teams = [TechnicianTeam('T', 'test', frozenset({'LV'}), 'S', 0, 3600)]
    orders = [WorkOrder('W', 'locked', 'W', frozenset({'LV'}), 'NORMAL', 60, 90, 100, locked=True, locked_team_id='T')]
    matrix = {(a, b): 0 if a == b else 60 for a in ['S', 'W'] for b in ['S', 'W']}
    plan = CandidatePlan('provided', 'FEASIBLE', True, 0, {'T': [RouteStop('W', 'T', 60, 90, 150)]}, [])
    return teams, orders, matrix, plan


@pytest.mark.parametrize('mutation', ['arrival', 'service', 'departure', 'silent_drop', 'owner', 'duplicate', 'unknown_unassigned', 'locked_unassigned', 'float_time', 'cost_metadata'])
def test_validator_blocks_tampering(mutation):
    teams, orders, matrix, plan = fixture()
    stop = plan.routes['T'][0]
    if mutation == 'arrival': plan.routes['T'][0] = replace(stop, arrival_time=59)
    elif mutation == 'service': plan.routes['T'][0] = replace(stop, service_start=91)
    elif mutation == 'departure': plan.routes['T'][0] = replace(stop, departure_time=151)
    elif mutation == 'owner': plan.routes['T'][0] = replace(stop, assigned_team_id='OTHER')
    elif mutation == 'duplicate': plan.routes['T'].append(stop)
    elif mutation == 'unknown_unassigned': plan.unassigned_orders = ['UNKNOWN']
    elif mutation == 'cost_metadata': plan.routes['T'][0] = replace(stop, travel_seconds=0)
    elif mutation == 'float_time': plan.routes['T'][0] = replace(stop, arrival_time=60.0)
    else:
        plan.routes['T'] = []
        if mutation == 'locked_unassigned': plan.unassigned_orders = ['W']
    assert not independent_validate_and_evaluate(plan, teams, orders, matrix)[0]


def test_waiting_arrival_semantics_and_locked_deadline():
    teams, orders, matrix, _ = fixture()
    plan = solve_with_cpsat(teams, orders, matrix, STRATEGIES['cost'], workers=1)
    assert plan.feasible and plan.validation_passed
    stop = plan.routes['T'][0]
    assert (stop.arrival_time, stop.service_start, stop.departure_time) == (60, 90, 150)
    teams = [replace(teams[0], available_from=120)]
    assert solve_with_cpsat(teams, orders, matrix, STRATEGIES['cost']).solver_status == 'INFEASIBLE'


def test_real_unknown_is_not_infeasibility_proof():
    teams, orders, matrix, _ = fixture()
    plan = solve_with_cpsat(teams, orders, matrix, STRATEGIES['cost'], time_limit_seconds=1e-9, workers=1)
    assert plan.solver_status == 'UNKNOWN' and not plan.feasible and plan.validation_passed is None
    assert not plan.routes and plan.objective_value is None
    assert '未证明无解' in ' '.join(plan.infeasibility_reasons)


def test_nonmetric_arc_pruning_keeps_valid_indirect_path():
    teams, orders, _, _ = fixture()
    orders = [replace(orders[0], earliest_start=0), WorkOrder('X', 'via', 'X', frozenset({'LV'}), 'NORMAL', 1, 0, 1000)]
    matrix = {(a, b): 0 if a == b else 1000 for a in ['S', 'W', 'X'] for b in ['S', 'W', 'X']}
    matrix['S', 'X'] = matrix['X', 'W'] = 1
    assert not any('物理不可达' in x for x in diagnose_conflicts(teams, orders, matrix))
    plan = solve_with_cpsat(teams, orders, matrix, STRATEGIES['cost'], workers=1)
    assert plan.feasible and [s.work_order_id for s in plan.routes['T']] == ['X', 'W']
    assert plan.routes['T'][-1].arrival_time == 3


def test_explicit_unassigned_and_immutable_prefix_anchor():
    teams, orders, matrix, original = fixture()
    original_copy = deepcopy(original)
    snap = freeze_snapshot('v1', original, teams, orders, matrix, 100, simulated_execution_states(original, teams, 100))
    assert original == original_copy and snap.frozen_prefix['T'] == original.routes['T']
    candidate = solve_with_cpsat(snap.teams, snap.orders, matrix, STRATEGIES['cost'], 100)
    assert validate_composed_plan(snap, candidate, snap.teams, matrix)[0]
    snap.frozen_prefix['T'][0] = replace(snap.frozen_prefix['T'][0], arrival_time=59)
    assert not validate_composed_plan(snap, candidate, snap.teams, matrix)[0]
    ordinary = [replace(orders[0], locked=False, locked_team_id=None, required_skills=frozenset({'HV'}))]
    plan = solve_with_cpsat(teams, ordinary, matrix, STRATEGIES['cost'])
    assert plan.feasible and plan.unassigned_orders == ['W'] and plan.metrics['unassigned_count'] == 1


@pytest.mark.parametrize('bad', ['window', 'owner', 'missing_edge', 'duplicate', 'seconds'])
def test_input_rejections(bad):
    teams, orders, matrix, _ = fixture()
    if bad == 'window': orders = [replace(orders[0], earliest_start=101)]
    elif bad == 'owner': orders = [replace(orders[0], locked_team_id='UNKNOWN')]
    elif bad == 'missing_edge': del matrix['S', 'W']
    elif bad == 'duplicate': orders *= 2
    elif bad == 'seconds': matrix['S', 'W'] = 1.5
    with pytest.raises(ValueError, match='INPUT_INVALID'):
        solve_with_cpsat(teams, orders, matrix, STRATEGIES['cost'])
