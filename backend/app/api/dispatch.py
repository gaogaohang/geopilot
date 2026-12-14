from fastapi import APIRouter, HTTPException, Request
from app.domain.events import (
    AdoptionRequest,
    IsochroneRequest,
    ParseEventRequest,
    ResetRequest,
    SimulationRequest,
)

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


@router.post('/{scenario_id}/parse-event')
async def parse_event(scenario_id: str, payload: ParseEventRequest, request: Request):
    scenario = request.app.state.catalog.get(scenario_id)
    if scenario is None:
        raise HTTPException(404, 'SCENARIO_NOT_FOUND')
    return await request.app.state.parser.parse(scenario, payload)


@router.post('/{scenario_id}/isochrone')
async def query_isochrone(scenario_id: str, payload: IsochroneRequest, request: Request):
    scenario = request.app.state.catalog.get(scenario_id)
    if scenario is None:
        raise HTTPException(404, 'SCENARIO_NOT_FOUND')
    return await request.app.state.qianyu.query(scenario, payload)
