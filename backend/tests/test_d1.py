import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.domain.models import Scenario
from app.main import create_app
from app.services.scenarios import ScenarioCatalog
from app.services.settings import Settings

SCENARIOS = Path(__file__).resolve().parents[2] / "scenarios"


@pytest.fixture
def raw():
    return json.loads((SCENARIOS / "gz_power_4x16.json").read_text())


@pytest.mark.parametrize("count", [14, 16])
def test_scenarios_validate(count):
    s = Scenario.model_validate_json((SCENARIOS / f"gz_power_4x{count}.json").read_text())
    assert len(s.teams) == 4 and len(s.orders) == count
    assert sum(o.locked for o in s.orders) == 2
    assert all(o.priority == "NORMAL" for o in s.orders)
    assert sum(len(route) for route in s.initial_schedule.team_routes.values()) == count
    assert s.initial_schedule.unassigned_order_ids == []
    assert s.data_mode == "SIMULATED" and s.geometry_mode == "SCHEMATIC"
    assert {x for team in s.teams for x in team.skills} == {"HV", "LV", "METER"}
    assert all(s.simulated_travel_seconds[n][n] == 0 for n in s.simulated_travel_seconds)


@pytest.mark.parametrize("mutation", [
    lambda d: d['orders'][0].update(earliest_start=99999),
    lambda d: d['orders'][4].update(locked_team_id='UNKNOWN'),
    lambda d: d['orders'][4].update(locked_team_id=None),
    lambda d: d['orders'][0].update(locked_team_id='T1'),
    lambda d: d['orders'][1].update(id='W1'),
    lambda d: d['teams'][1].update(id='T1'),
    lambda d: d['orders'][1].update(node='N1'),
    lambda d: d['orders'][0].update(service_seconds=0),
    lambda d: d['orders'][0].update(earliest_start=True),
    lambda d: d['orders'][0].update(latest_arrival=1.5),
    lambda d: d['orders'][0].update(locked='false'),
    lambda d: d['orders'][0]['location'].update(longitude=0),
    lambda d: d['teams'][0].update(available_to=-1),
    lambda d: d['teams'][0].update(current_task_id='UNKNOWN'),
    lambda d: d['teams'][0].update(skills=['METER']),
    lambda d: d['simulated_travel_seconds']['S1'].pop('N1'),
    lambda d: d['simulated_travel_seconds']['S1'].update(N1=-1),
    lambda d: d['simulated_travel_seconds']['S1'].update(S1=1),
    lambda d: d['initial_schedule'].update(scenario_id='wrong'),
    lambda d: d['initial_schedule']['team_routes']['T1'][0].update(arrival_time=999),
    lambda d: d['initial_schedule']['team_routes']['T1'][1].update(assigned_team_id='T2'),
    lambda d: d['initial_schedule']['team_routes']['T1'].pop(),
    lambda d: d['initial_schedule']['unassigned_order_ids'].append('W1'),
    lambda d: d['orders'][4].update(latest_arrival=3600, earliest_start=0),
])
def test_invalid_contracts_rejected(raw, mutation):
    mutation(raw)
    with pytest.raises(ValidationError):
        Scenario.model_validate(raw)


def test_silent_drop_cannot_be_hidden(raw):
    dropped = raw['initial_schedule']['team_routes']['T4'].pop()
    raw['initial_schedule']['unassigned_order_ids'].append(dropped['work_order_id'])
    assert Scenario.model_validate(raw).initial_schedule.unassigned_order_ids == ['W16']
    raw['initial_schedule']['unassigned_order_ids'].append('UNKNOWN')
    with pytest.raises(ValidationError):
        Scenario.model_validate(raw)


def test_catalog_rejects_empty_or_wrong_filename(tmp_path, raw):
    with pytest.raises(ValueError, match='no valid scenarios'):
        ScenarioCatalog(tmp_path)
    (tmp_path / 'gz_power_4x99.json').write_text(json.dumps(raw))
    with pytest.raises(ValueError, match='filename mismatch'):
        ScenarioCatalog(tmp_path)


def test_api_and_no_sensitive_config(monkeypatch):
    monkeypatch.setenv('AMAP_WEB_KEY', 'web-secret-sentinel')
    monkeypatch.setenv('LLM_API_KEY', 'llm-secret-sentinel')
    config = Settings(SCENARIOS, 'public-js-key', 'js-secret-sentinel')
    with TestClient(create_app(config)) as client:
        assert client.get('/api/health').json()['status'] == 'ok'
        items = client.get('/api/scenarios').json()
        assert [x['order_count'] for x in items] == [14, 16]
        for item in items:
            response = client.get('/api/scenarios/' + item['id'])
            assert response.status_code == 200
            assert Scenario.model_validate(response.json()).id == item['id']
        assert client.get('/api/scenarios/unknown').status_code == 404
        response = client.get('/api/config/map')
        assert response.headers['cache-control'] == 'no-store'
        assert response.json()['ready'] is True
        assert response.json()['js_key'] == 'public-js-key'
        assert response.json()['security_proxy_path'] == '/_AMapService'
        assert not any(secret in response.text for secret in
                       ('web-secret-sentinel', 'llm-secret-sentinel', 'js-secret-sentinel'))
        assert 'js-secret-sentinel' not in repr(config)


@pytest.mark.parametrize('key,secret', [('', ''), ('public-js', ''), ('', 'secret')])
def test_missing_map_config_is_explicit(key, secret):
    with TestClient(create_app(Settings(SCENARIOS, key, secret))) as client:
        data = client.get('/api/config/map').json()
        assert not data['ready'] and '地图未配置' in data['message']
        assert client.get('/_AMapService/v3/log/init').status_code == 503


def test_env_only_settings(monkeypatch):
    monkeypatch.setenv('AMAP_JS_KEY', 'env-public')
    monkeypatch.setenv('AMAP_JS_SECRET', 'env-secret')
    settings = Settings.from_env()
    assert settings.amap_js_key == 'env-public' and settings.scenario_dir == SCENARIOS


def test_proxy_fixed_hosts_injects_server_secret_and_redacts(caplog):
    caplog.set_level('INFO', logger='httpx')
    requests = []
    def upstream(request):
        requests.append(request)
        return httpx.Response(200, text='{"ok":true,"echo":"server-secret"}',
                              headers={'content-type': 'application/json'})
    transport = httpx.MockTransport(upstream)
    with TestClient(create_app(Settings(SCENARIOS, 'public-js', 'server-secret'), transport)) as client:
        for path, host in [('v3/log/init', 'restapi.amap.com'), ('v4/map/styles', 'webapi.amap.com')]:
            response = client.get('/_AMapService/' + path + '?key=attacker&jscode=attacker',
                                  headers={'referer': 'http://testserver/'})
            assert response.status_code == 200
            assert requests[-1].url.host == host
            assert requests[-1].url.params['key'] == 'public-js'
            assert requests[-1].url.params['jscode'] == 'server-secret'
            assert 'server-secret' not in response.text
            assert response.headers['cache-control'] == 'no-store'
        assert client.get('/_AMapService/v3/log/init').status_code == 403
        assert client.get('/_AMapService/v3/log/init', headers={'origin': 'https://evil.example'}).status_code == 403
        assert client.get('/_AMapService/https://evil.example').status_code == 404
        assert client.get('/_AMapService/v4/unknown').status_code == 404
    assert 'server-secret' not in caplog.text


@pytest.mark.parametrize('failure', ['status', 'timeout', 'html'])
def test_proxy_errors_do_not_leak_credential(failure):
    def upstream(request):
        if failure == 'timeout':
            raise httpx.ReadTimeout('server-secret ' + str(request.url), request=request)
        return httpx.Response(500 if failure == 'status' else 200, text='server-secret',
                              headers={'content-type': 'text/html' if failure == 'html' else 'text/plain'})
    with TestClient(create_app(Settings(SCENARIOS, 'public-js', 'server-secret'), httpx.MockTransport(upstream))) as client:
        response = client.get('/_AMapService/v3/log/init', headers={'referer': 'http://testserver/'})
        assert response.status_code == 502 and 'server-secret' not in response.text
