"""Structured D2-D5 commands: dispatch simulation, order edits, and NL parsing."""
from typing import Annotated, Literal
from pydantic import Field
from .models import Contract, Identifier, Location, Seconds, Skill


class EmergencyInsert(Contract):
    kind: Literal['EMERGENCY_INSERT']
    location: Location
    required_skills: frozenset[Skill] = Field(min_length=1)
    sla_seconds: Annotated[int, Field(strict=True, ge=1, le=14400)]
    service_seconds: Annotated[int, Field(strict=True, ge=1, le=14400)]
    name: str = ""
    address: str = ""


class TeamUnavailable(Contract):
    kind: Literal['TEAM_UNAVAILABLE']
    team_id: Identifier


class OrderUpdate(Contract):
    kind: Literal['ORDER_UPDATE']
    order_id: Identifier
    locked: bool = Field(strict=True)
    locked_team_id: Identifier | None = None
    latest_arrival: Seconds
    service_seconds: Annotated[int, Field(strict=True, gt=0, le=14400)]


class SimulationRequest(Contract):
    session_id: Identifier
    event_id: Identifier
    event: Annotated[EmergencyInsert | TeamUnavailable | OrderUpdate, Field(discriminator='kind')]
    effective_time: Seconds
    spatial_mode: Literal['SIMULATED', 'AMAP_LIVE'] = 'SIMULATED'
    time_budget_seconds: float = Field(default=2, ge=0.01, le=5, allow_inf_nan=False)
    workers: Annotated[int, Field(strict=True, ge=1, le=32)] | None = None
    base_schedule_version: Annotated[int, Field(strict=True, ge=1)] | None = None


class AdoptionRequest(Contract):
    session_id: Identifier
    event_id: Identifier
    candidate_id: Identifier
    base_schedule_version: Annotated[int, Field(strict=True, ge=1)]
    confirmed: Literal[True]


class ResetRequest(Contract):
    session_id: Identifier


class ParseEventRequest(Contract):
    text: str = Field(min_length=2, max_length=600)
    effective_time: Seconds = 600


class IsochroneRequest(Contract):
    session_id: Identifier
    origin_label: str = Field(default="查询起点", min_length=1, max_length=120)
    location: Location
    travel_time_minutes: Annotated[int, Field(strict=True, ge=1, le=60)] = 15
    transport_mode_code: Annotated[int, Field(strict=True, ge=1, le=6)] = 5
    smooth: bool = Field(default=True, strict=True)
    exclude_water: bool = Field(default=True, strict=True)
    target_point: Location | None = None
