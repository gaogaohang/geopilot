"""纯模拟回归；执行：.venv/bin/python -m unittest discover -s spikes -p 'test_p1_*.py' -v"""
from copy import deepcopy
from dataclasses import replace
import unittest
from unittest.mock import patch

from p0_solver_spike import (
    CandidatePlan, RouteStop, STRATEGIES, TechnicianTeam, WorkOrder,
    diagnose_conflicts, independent_validate_and_evaluate, solve_with_cpsat,
)
from p1_benchmark import EVENT_TIME, build_fixture, make_scenario, objective_from_metrics
from p1_snapshot import (
    ExecutionState, freeze_snapshot, mark_unavailable_after_commitment,
    simulated_execution_states, validate_composed_plan,
)


class SolverTests(unittest.TestCase):
    def setUp(self):
        self.team = TechnicianTeam("T", "模拟组", frozenset({"LV"}), "D", 0, 3600)
        self.order = WorkOrder("O", "模拟单", "N", frozenset({"LV"}), "NORMAL", 60, 90, 100,
                               locked=True, locked_team_id="T")
        self.travel = {(u, v): 0 if u == v else 60 for u in ("D", "N", "X") for v in ("D", "N", "X")}
        self.valid = CandidatePlan("supplied", "FEASIBLE", True, 0,
                                   {"T": [RouteStop("O", "T", 60, 90, 150)]})

    def validate(self, plan=None, teams=None, orders=None):
        return independent_validate_and_evaluate(plan or self.valid, teams or [self.team],
                                                 orders or [self.order], self.travel)

    def assert_blocked(self, plan, text, teams=None, orders=None):
        ok, violations, _, _ = self.validate(plan, teams, orders)
        self.assertFalse(ok)
        self.assertIn(text, "\n".join(violations))

    def test_early_arrival_waiting_is_not_late(self):
        self.assertTrue(self.validate()[0])
        plan = solve_with_cpsat([self.team], [self.order], self.travel, STRATEGIES["cost"])
        self.assertTrue(plan.feasible)
        self.assertEqual(plan.routes["T"][0], self.valid.routes["T"][0])
        self.assertEqual(plan.metrics["hard_violations"], 0)

    def test_locked_late_solver_and_independent_validator(self):
        late_team = replace(self.team, available_from=120)
        late = CandidatePlan("tampered", "FEASIBLE", True, 0,
                              {"T": [RouteStop("O", "T", 180, 180, 240)]})
        self.assert_blocked(late, "锁定预约 O 到达超时", [late_team])
        for weights in STRATEGIES.values():
            result = solve_with_cpsat([late_team], [self.order], self.travel, weights)
            self.assertEqual(result.solver_status, "INFEASIBLE")
            self.assertFalse(result.feasible)
            self.assertIsNone(result.validation_passed)

    def test_tampered_arrival(self):
        p = deepcopy(self.valid)
        p.routes["T"][0] = replace(p.routes["T"][0], arrival_time=59)
        self.assert_blocked(p, "到达时间不一致")

    def test_silent_drop(self):
        p = deepcopy(self.valid)
        p.routes["T"] = []
        self.assert_blocked(p, "静默丢单")

    def test_locked_cannot_be_unassigned(self):
        p = CandidatePlan("bad", "FEASIBLE", True, 0, {"T": []}, ["O"])
        self.assert_blocked(p, "锁定工单 O 被丢弃")

    def test_locked_cannot_change_team(self):
        other = replace(self.team, id="OTHER")
        p = deepcopy(self.valid)
        p.routes = {"OTHER": [replace(p.routes["T"][0], assigned_team_id="OTHER")]}
        self.assert_blocked(p, "被擅自改派", [self.team, other])

    def test_invalid_time_window(self):
        bad = replace(self.order, earliest_start=101)
        with self.assertRaisesRegex(ValueError, "INPUT_INVALID:.*earliest_start > latest_arrival"):
            solve_with_cpsat([self.team], [bad], self.travel, STRATEGIES["cost"])
        self.assert_blocked(self.valid, "INPUT_INVALID", orders=[bad])

    def test_invalid_locked_owner(self):
        for owner in (None, "UNKNOWN"):
            with self.subTest(owner=owner), self.assertRaisesRegex(ValueError, "locked_team_id"):
                solve_with_cpsat([self.team], [replace(self.order, locked_team_id=owner)],
                                 self.travel, STRATEGIES["cost"])

    def test_missing_edge_not_zero_filled(self):
        del self.travel["D", "N"]
        with self.assertRaisesRegex(ValueError, "缺边"):
            solve_with_cpsat([self.team], [self.order], self.travel, STRATEGIES["cost"])

    def test_duplicate_ids_and_bad_units(self):
        with self.assertRaisesRegex(ValueError, "ID 重复"):
            solve_with_cpsat([self.team], [self.order, self.order], self.travel, STRATEGIES["cost"])
        for bad in (replace(self.order, service_seconds=0), replace(self.order, latest_arrival=100.5)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                solve_with_cpsat([self.team], [bad], self.travel, STRATEGIES["cost"])

    def test_unknown_unassigned_id_and_duplicate(self):
        for ids in (["UNKNOWN"], ["O", "O"]):
            p = CandidatePlan("bad", "FEASIBLE", True, 0, {"T": []}, ids)
            self.assertFalse(self.validate(p)[0])

    def test_unknown_team_order_and_duplicate_assignment(self):
        p = deepcopy(self.valid)
        p.routes["UNKNOWN"] = []
        self.assert_blocked(p, "未知小组")
        p = deepcopy(self.valid)
        p.routes["T"].append(p.routes["T"][0])
        self.assert_blocked(p, "重复分配")
        p = deepcopy(self.valid)
        p.routes["T"][0] = replace(p.routes["T"][0], work_order_id="UNKNOWN")
        self.assert_blocked(p, "未知工单")

    def test_emergency_sla_and_skill(self):
        emergency = replace(self.order, priority="EMERGENCY", locked=False, locked_team_id=None)
        self.assert_blocked(CandidatePlan("bad", "FEASIBLE", True, 0, {"T": []}, ["O"]),
                            "紧急工单 O 未被分配", orders=[emergency])
        missing = replace(emergency, required_skills=frozenset({"HV"}))
        p = solve_with_cpsat([self.team], [missing], self.travel, STRATEGIES["response"])
        self.assertEqual(p.solver_status, "INFEASIBLE")
        self.assertIn("技能", " ".join(p.infeasibility_reasons))

    def test_unknown_is_not_infeasible_or_valid_empty_plan(self):
        p = solve_with_cpsat([self.team], [self.order], self.travel, STRATEGIES["cost"],
                            time_limit_seconds=1e-9)
        self.assertEqual(p.solver_status, "UNKNOWN")
        self.assertFalse(p.feasible)
        self.assertIsNone(p.validation_passed)
        self.assertIn("未证明无解", " ".join(p.infeasibility_reasons))
        self.assertFalse(self.validate(p)[0])

    def test_bad_budget_and_weights(self):
        for budget in (0, -1, float("nan"), float("inf"), True):
            with self.subTest(budget=budget), self.assertRaises(ValueError):
                solve_with_cpsat([self.team], [self.order], self.travel, STRATEGIES["cost"], time_limit_seconds=budget)
        with self.assertRaises(ValueError):
            solve_with_cpsat([self.team], [self.order], self.travel, replace(STRATEGIES["cost"], w_travel=-1))

    def test_nonmetric_direct_time_is_not_physical_proof(self):
        # D->N=60，但是 D->X->N=20，故不能以直达 60 > deadline 30 称为物理不可达。
        self.travel["D", "X"] = self.travel["X", "N"] = 10
        target = replace(self.order, earliest_start=0, latest_arrival=30)
        intermediary = WorkOrder("I", "模拟中间单", "X", frozenset({"LV"}), "NORMAL", 1, 0, 100)
        self.assertEqual(diagnose_conflicts([self.team], [target, intermediary], self.travel), [])
        p = solve_with_cpsat([self.team], [target, intermediary], self.travel, STRATEGIES["cost"])
        self.assertTrue(p.feasible)


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.team = TechnicianTeam("T", "模拟", frozenset({"LV"}), "D", 0, 1000)
        self.orders = [WorkOrder("O1", "模拟1", "N1", frozenset({"LV"}), "NORMAL", 60, 120, 200),
                       WorkOrder("O2", "模拟2", "N2", frozenset({"LV"}), "NORMAL", 60, 0, 500)]
        self.travel = {(u, v): 0 if u == v else 60 for u in ("D", "N1", "N2") for v in ("D", "N1", "N2")}
        self.original = CandidatePlan("provided", "FEASIBLE", True, 0,
                                      {"T": [RouteStop("O1", "T", 60, 120, 180),
                                             RouteStop("O2", "T", 240, 240, 300)]})

    def freeze(self, t, state=None, team=None):
        teams = [team or self.team]
        states = {"T": state} if state else simulated_execution_states(self.original, teams, t)
        return freeze_snapshot("original-v1", self.original, teams, self.orders, self.travel, t, states)

    def test_enroute_waiting_and_service_no_teleport(self):
        for t, phase in ((30, "EN_ROUTE"), (60, "WAITING"), (119, "WAITING"), (120, "IN_SERVICE"), (179, "IN_SERVICE")):
            with self.subTest(t=t):
                s = self.freeze(t)
                self.assertEqual(simulated_execution_states(self.original, [self.team], t)["T"].phase, phase)
                self.assertEqual(s.frozen_prefix["T"], [self.original.routes["T"][0]])
                self.assertEqual(s.teams[0].start_node, "N1")
                self.assertEqual(s.teams[0].available_from, 180)
                self.assertEqual(s.orders[0].status, "IN_PROGRESS")
                self.assertIs(s.baseline_stops["O2"], self.original.routes["T"][1])

    def test_completed_and_idle_at_departure_boundary(self):
        s = self.freeze(180, ExecutionState("IDLE"))
        self.assertEqual(s.orders[0].status, "COMPLETED")
        self.assertEqual(s.orders[1].status, "PENDING")
        self.assertEqual(s.teams[0].available_from, 180)
        self.assertEqual(set(s.baseline_stops), {"O2"})
        self.assertEqual(s.frozen_prefix["T"], [self.original.routes["T"][0]])
        s_travel = self.freeze(180, ExecutionState("EN_ROUTE", "O2"))
        self.assertEqual(len(s_travel.frozen_prefix["T"]), 2)
        self.assertEqual(s_travel.teams[0].available_from, 300)

    def test_idle_before_first_departure(self):
        s = self.freeze(0, ExecutionState("IDLE"))
        self.assertEqual(s.frozen_prefix["T"], [])
        self.assertEqual(set(s.baseline_stops), {"O1", "O2"})

    def test_no_resolve_and_no_source_mutation(self):
        before = deepcopy(self.original)
        with patch("p0_solver_spike.solve_with_cpsat", side_effect=AssertionError("must not solve")):
            s = self.freeze(90)
        self.assertEqual(self.original, before)
        self.assertEqual(s.baseline_stops["O2"].arrival_time, 240)

    def test_idle_before_future_available_time(self):
        team = replace(self.team, available_from=30)
        self.original.routes["T"][0] = RouteStop("O1", "T", 90, 120, 180)
        s = self.freeze(0, ExecutionState("IDLE"), team)
        self.assertEqual(s.teams[0].available_from, 30)
        self.assertEqual(s.teams[0].start_node, "D")
        self.assertEqual(len(s.baseline_stops), 2)

    def test_composition_rejects_prefix_tampering(self):
        s = self.freeze(90)
        p = solve_with_cpsat(s.teams, s.orders, self.travel, STRATEGIES["cost"], 90, s.baseline_stops)
        s.frozen_prefix["T"][0] = replace(s.frozen_prefix["T"][0], arrival_time=59)
        ok, violations = validate_composed_plan(s, p, s.teams, self.travel)
        self.assertFalse(ok)
        self.assertIn("冻结前缀记录被改写", " ".join(violations))

    def test_inconsistent_execution_state_rejected(self):
        with self.assertRaisesRegex(ValueError, "执行记录与时间不一致"):
            self.freeze(90, ExecutionState("IDLE"))
        with self.assertRaisesRegex(ValueError, "执行记录未覆盖"):
            freeze_snapshot("v1", self.original, [self.team], self.orders, self.travel, 90, {})

    def test_completed_all_no_orders_reintroduced(self):
        s = self.freeze(300)
        self.assertEqual(s.baseline_stops, {})
        self.assertTrue(all(o.status == "COMPLETED" for o in s.orders))
        p = solve_with_cpsat(s.teams, s.orders, self.travel, STRATEGIES["cost"], 300)
        self.assertTrue(p.feasible)
        self.assertEqual(p.routes, {"T": []})

    def test_invalid_original_rejected(self):
        self.original.routes["T"][0] = replace(self.original.routes["T"][0], arrival_time=59)
        with self.assertRaisesRegex(ValueError, "原排程校验失败"):
            self.freeze(90)

    def test_original_unassigned_is_explicit_and_adjustable(self):
        dropped = self.original.routes["T"].pop()
        self.original.unassigned_orders = [dropped.work_order_id]
        s = self.freeze(90)
        self.assertEqual(s.original_unassigned_ids, ("O2",))
        self.assertNotIn("O2", s.baseline_stops)
        self.assertEqual(s.orders[1].status, "PENDING")

    def test_unavailable_after_current_commitment(self):
        s = self.freeze(90)
        teams = mark_unavailable_after_commitment(s, "T")
        self.assertEqual(teams[0].available_from, 180)
        self.assertEqual(teams[0].available_to, 180)
        p = solve_with_cpsat(teams, s.orders, self.travel, STRATEGIES["cost"], 90, s.baseline_stops)
        self.assertTrue(p.feasible)
        self.assertEqual(p.unassigned_orders, ["O2"])
        self.assertEqual(p.metrics["team_changed_count"], 1)
        self.assertTrue(validate_composed_plan(s, p, teams, self.travel)[0])

    def test_composition_rejects_altered_start(self):
        s = self.freeze(90)
        teams = [replace(s.teams[0], start_node="D")]
        p = solve_with_cpsat(teams, s.orders, self.travel, STRATEGIES["cost"], 90, s.baseline_stops)
        ok, violations = validate_composed_plan(s, p, teams, self.travel)
        self.assertFalse(ok)
        self.assertIn("冻结前缀拼接不一致", " ".join(violations))


class ScaleFixtureTests(unittest.TestCase):
    def test_deterministic_directed_matrix_and_source(self):
        a = build_fixture(15)
        b = build_fixture(15)
        self.assertEqual(a, b)
        self.assertTrue(any(a[2][v, u] != duration for (u, v), duration in a[2].items()))

    def test_four_event_classes_and_three_objectives(self):
        for case in ("emergency_insert", "locked_conflict", "sla_unreachable", "personnel_unavailable"):
            s = make_scenario(case, 16)
            self.assertEqual(len(s.orders), 17 if case in {"emergency_insert", "sla_unreachable"} else 16)
            self.assertEqual(len(s.teams), 4)
            for strategy in STRATEGIES:
                with self.subTest(case=case, strategy=strategy):
                    p = solve_with_cpsat(s.teams, s.orders, s.travel, STRATEGIES[strategy], EVENT_TIME,
                                        s.snapshot.baseline_stops, 1)
                    if case in {"locked_conflict", "sla_unreachable"}:
                        self.assertEqual(p.solver_status, "INFEASIBLE")
                    else:
                        self.assertIn(p.solver_status, {"OPTIMAL", "FEASIBLE"})
                        self.assertTrue(p.feasible)
                        self.assertEqual(p.metrics["hard_violations"], 0)
                        self.assertAlmostEqual(p.objective_value, objective_from_metrics(p.metrics, strategy))


if __name__ == "__main__":
    unittest.main()
