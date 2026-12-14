from fastapi import APIRouter, Request
from app.domain.events import AdoptionRequest, ResetRequest, SimulationRequest

router = APIRouter(prefix='/api/scenarios')


@router.post('/{scenario_id}/simulate')
async def simulate(scenario_id: str, command: SimulationRequest, request: Request):
    return await request.app.state.dispatch.simulate(scenario_id, command)


@router.post('/{scenario_id}/adopt')
async def adopt(scenario_id: str, command: AdoptionRequest, request: Request):
    return await request.app.state.dispatch.adopt(scenario_id, command)


@router.post('/{scenario_id}/reset')
async def reset(scenario_id: str, command: ResetRequest, request: Request):
    return await request.app.state.dispatch.reset(scenario_id, command.session_id)
