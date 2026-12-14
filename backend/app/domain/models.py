"""D1 read-only contracts. Times are integer seconds since local 08:00."""
from datetime import date, datetime
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

Seconds = Annotated[int, Field(strict=True, ge=0, le=604800)]
Identifier = Annotated[str, Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")]
Skill = Literal["HV", "LV", "METER"]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Location(Contract):
    longitude: float = Field(ge=112.8, le=114.0, allow_inf_nan=False)
    latitude: float = Field(ge=22.5, le=24.0, allow_inf_nan=False)
    coordinate_system: Literal["GCJ-02"] = "GCJ-02"


class TechnicianTeam(Contract):
    id: Identifier
    name: str = Field(min_length=1)
    address: str = ""
    skills: frozenset[Skill] = Field(min_length=1)
    start_node: Identifier
    location: Location
    available_from: Seconds
    available_to: Seconds
    current_task_id: Identifier | None = None
    color: str = Field(pattern=r"^#[0-9a-fA-F]{6}$")

    @model_validator(mode="after")
    def valid_window(self) -> Self:
        if self.available_from > self.available_to:
            raise ValueError("available_from must not exceed available_to")
        return self


class WorkOrder(Contract):
    id: Identifier
    name: str = Field(min_length=1)
    address: str = ""
    node: Identifier
    location: Location
    required_skills: frozenset[Skill] = Field(min_length=1)
    priority: Literal["NORMAL", "EMERGENCY"]
    service_seconds: Annotated[int, Field(strict=True, gt=0, le=604800)]
    earliest_start: Seconds
    latest_arrival: Seconds
    status: Literal["PENDING", "COMPLETED", "IN_PROGRESS"]
    locked: bool = Field(strict=True)
    locked_team_id: Identifier | None
    created_at: Seconds | None = None

    @model_validator(mode="after")
    def valid_window_and_owner(self) -> Self:
        if self.earliest_start > self.latest_arrival:
            raise ValueError("earliest_start must not exceed latest_arrival")
        if self.locked != (self.locked_team_id is not None):
            raise ValueError("locked requires owner; unlocked must not have owner")
        return self


class RouteStop(Contract):
    work_order_id: Identifier
    assigned_team_id: Identifier
    arrival_time: Seconds
    service_start: Seconds
    departure_time: Seconds
    travel_start_time: Seconds | None = None
    travel_seconds: Seconds | None = None
    spatial_source: Literal['SIMULATED', 'AMAP_LIVE'] | None = None


class Schedule(Contract):
    id: Identifier
    version: Annotated[int, Field(strict=True, ge=1)]
    scenario_id: Identifier
    generated_at: datetime
    team_routes: dict[str, list[RouteStop]]
    unassigned_order_ids: list[Identifier]
    spatial_snapshot_id: Identifier
    source: Literal["PROVIDED_SIMULATED_ORIGINAL"]
    geometry_mode: Literal["SCHEMATIC"]

    @model_validator(mode="after")
    def aware_time(self) -> Self:
        if self.generated_at.utcoffset() is None:
            raise ValueError("generated_at must include timezone")
        return self


class Scenario(Contract):
    id: Identifier
    name: str
    description: str
    data_mode: Literal["SIMULATED"]
    geometry_mode: Literal["SCHEMATIC"]
    coordinate_system: Literal["GCJ-02"]
    timezone: Literal["Asia/Shanghai"]
    base_date: date
    time_origin: Literal["08:00:00"]
    simulation_time: Seconds
    spatial_source: Literal["SELF_BUILT_SYNTHETIC_NOT_AMAP"]
    teams: list[TechnicianTeam] = Field(min_length=1)
    orders: list[WorkOrder] = Field(min_length=1)
    simulated_travel_seconds: dict[str, dict[str, Seconds]]
    initial_schedule: Schedule

    @model_validator(mode="after")
    def validate_references_and_original_schedule(self) -> Self:
        teams = {t.id: t for t in self.teams}
        orders = {o.id: o for o in self.orders}
        nodes = [t.start_node for t in self.teams] + [o.node for o in self.orders]
        if len(teams) != len(self.teams) or len(orders) != len(self.orders):
            raise ValueError("team/order IDs must be unique")
        if len(set(nodes)) != len(nodes):
            raise ValueError("node IDs must be unique")
        for team in self.teams:
            if team.current_task_id is not None and team.current_task_id not in orders:
                raise ValueError("unknown current_task_id")
        for order in self.orders:
            if order.locked and order.locked_team_id not in teams:
                raise ValueError("unknown locked_team_id")
        matrix = self.simulated_travel_seconds
        if set(matrix) != set(nodes) or any(set(row) != set(nodes) for row in matrix.values()):
            raise ValueError("complete directed simulated matrix required")
        if any(matrix[n][n] != 0 for n in nodes):
            raise ValueError("matrix diagonal must be zero")
        schedule = self.initial_schedule
        if schedule.scenario_id != self.id or set(schedule.team_routes) != set(teams):
            raise ValueError("schedule scenario/team references mismatch")
        seen: set[str] = set()
        for team_id, stops in schedule.team_routes.items():
            team = teams[team_id]
            node, departure = team.start_node, team.available_from
            for stop in stops:
                if stop.work_order_id not in orders or stop.work_order_id in seen:
                    raise ValueError("unknown or duplicate scheduled order")
                seen.add(stop.work_order_id)
                order = orders[stop.work_order_id]
                if stop.assigned_team_id != team_id or not order.required_skills <= team.skills:
                    raise ValueError("route owner or skills mismatch")
                if order.locked and order.locked_team_id != team_id:
                    raise ValueError("locked owner changed")
                planned_departure = departure if stop.travel_start_time is None else stop.travel_start_time
                if planned_departure < departure:
                    raise ValueError('planned departure overlaps previous commitment')
                # Fixture costs remain independently checked against the supplied matrix.
                if stop.travel_seconds is not None and stop.travel_seconds != matrix[node][order.node]:
                    raise ValueError('fixture travel seconds differ from matrix')
                expected_arrival = planned_departure + matrix[node][order.node]
                expected_start = max(expected_arrival, order.earliest_start)
                if (stop.arrival_time, stop.service_start, stop.departure_time) != (
                    expected_arrival, expected_start, expected_start + order.service_seconds
                ):
                    raise ValueError("original schedule time recurrence mismatch")
                if stop.departure_time > team.available_to:
                    raise ValueError("original schedule exceeds team availability")
                if (order.locked or order.priority == "EMERGENCY") and stop.arrival_time > order.latest_arrival:
                    raise ValueError("original schedule violates hard arrival deadline")
                node, departure = order.node, stop.departure_time
        unassigned = schedule.unassigned_order_ids
        if len(set(unassigned)) != len(unassigned) or seen.intersection(unassigned):
            raise ValueError("duplicate/assigned unassigned ID")
        if seen | set(unassigned) != set(orders):
            raise ValueError("original schedule must explicitly cover every order")
        if any(orders[o].locked or orders[o].priority == "EMERGENCY" for o in unassigned):
            raise ValueError("mandatory order must be assigned")
        return self
