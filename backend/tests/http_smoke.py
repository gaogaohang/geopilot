"""Run against an already started Vite+FastAPI pair; synthetic business only.
Usage: python backend/tests/http_smoke.py [http://127.0.0.1:5173]
No keys or upstream map requests are used. Output contains aggregate evidence only.
"""
import sys
import uuid

import httpx


def main(base_url: str = 'http://127.0.0.1:5173') -> None:
    path = '/api/scenarios/gz_power_4x16'
    with httpx.Client(base_url=base_url, timeout=90, trust_env=False) as client:
        def request(method, route, body=None, expected=200):
            response = client.request(method, route, json=body)
            assert response.status_code == expected, f'{method} {route}: {response.status_code}'
            print(f'{method} {route} -> {response.status_code}')
            return response.json() if route != '/' else None

        request('GET', '/')
        request('GET', '/api/health')
        request('GET', '/api/scenarios')
        original = request('GET', path)
        assert len(original['orders']) == 16
        session = 'SMOKE_' + uuid.uuid4().hex
        body = {'session_id': session, 'event_id': 'first', 'effective_time': 600,
                'spatial_mode': 'SIMULATED', 'time_budget_seconds': 1, 'workers': 1,
                'base_schedule_version': 1,
                'event': {'kind': 'EMERGENCY_INSERT',
                          'location': {'longitude': 113.327, 'latitude': 23.116, 'coordinate_system': 'GCJ-02'},
                          'required_skills': ['LV'], 'sla_seconds': 3600, 'service_seconds': 1200}}
        first = request('POST', path + '/simulate', body)
        assert first == request('POST', path + '/simulate', body)
        choices = [c for c in first['candidates'] if c['feasible']]
        assert len(choices) == 3 and all(c['validation_passed'] and c['composed_validation_passed'] for c in choices)
        confirmation = {'session_id': session, 'event_id': 'first', 'candidate_id': choices[0]['candidate_id'],
                        'base_schedule_version': 1, 'confirmed': True}
        adopted = request('POST', path + '/adopt', confirmation)
        assert adopted['schedule_version'] == 2
        assert adopted == request('POST', path + '/adopt', confirmation)
        conflict = request('POST', path + '/adopt', {**confirmation, 'candidate_id': choices[1]['candidate_id']}, 409)
        assert conflict['code'] == 'VERSION_CONFLICT'
        second = request('POST', path + '/simulate', {**body, 'event_id': 'second', 'effective_time': 900,
                         'base_schedule_version': 2, 'event': {'kind': 'TEAM_UNAVAILABLE', 'team_id': 'T4'}})
        candidate = next(c for c in second['candidates'] if c['feasible'])
        adopted = request('POST', path + '/adopt', {**confirmation, 'event_id': 'second',
                          'candidate_id': candidate['candidate_id'], 'base_schedule_version': 2})
        assert adopted['schedule_version'] == 3
        third = request('POST', path + '/simulate', {**body, 'event_id': 'third', 'effective_time': 1000,
                        'base_schedule_version': 3, 'event': {'kind': 'TEAM_UNAVAILABLE', 'team_id': 'T1'}})
        assert all(c['solver_status'] == 'INFEASIBLE' and not c['full_routes'] for c in third['candidates'])
        reset = request('POST', path + '/reset', {'session_id': session})
        assert reset['schedule_version'] == 4 and len(reset['orders']) == 16
        assert request('GET', path) == original
        print('PASS: three strategies validated; simulate/adopt retries idempotent; stale CAS blocked; '
              'two adoptions + third direct freeze; locked conflict truthful; reset v4; fixture unchanged.')


if __name__ == '__main__':
    main(sys.argv[1] if len(sys.argv) > 1 else 'http://127.0.0.1:5173')
