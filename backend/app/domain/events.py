"""Structured D2-D4 commands. Natural-language extraction is deferred to D5."""
from typing import Annotated, Literal
from pydantic import Field
from .models import Contract, Identifier, Location, Seconds, Skill


class EmergencyInsert(Contract):
    kind: Literal['EMERGENCY_INSERT']
    location: Location
    required_skills: frozenset[Skill] = Field(min_length=1)
    sla_seconds: Annotated[int, Field(strict=True, ge=1, le=14400)]
    service_seconds: Annotated[int, Field(strict=True, ge=1, le=14400)]


class TeamUnavailable(Contract):
    kind: Literal['TEAM_UNAVAILABLE']
    team_id: Identifier


class SimulationRequest(Contract):
    session_id: Identifier
    event_id: Identifier
    event: Annotated[EmergencyInsert | TeamUnavailable, Field(discriminator='kind')]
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
