"""Rebuild self-authored Guangzhou fixtures; NO geocoding or network calls.
Coordinates are illustrative GCJ-02 numbers, not electricity/customer assets.
Synthetic durations below are NOT measured road times or navigation evidence.
Run from repository root: python scenarios/generate.py
"""
import json
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STARTS = [(113.3270, 23.1370), (113.3210, 23.1190), (113.3030, 23.1020), (113.3410, 23.0960)]
POINTS = [
    (113.3340, 23.1400), (113.3230, 23.1260), (113.3070, 23.1050), (113.3430, 23.1010),
    (113.3430, 23.1350), (113.3290, 23.1190), (113.3150, 23.1110), (113.3370, 23.0910),
    (113.3490, 23.1280), (113.3330, 23.1130), (113.3100, 23.0950), (113.3280, 23.0880),
    (113.3520, 23.1430), (113.3190, 23.1160), (113.3010, 23.1100), (113.3480, 23.0890),
]
SKILLS = [["HV", "LV"], ["LV", "METER"], ["HV", "METER"], ["LV"]]
REQUIRED = ["HV", "LV", "METER", "LV", "HV", "METER", "HV", "LV",
            "LV", "LV", "METER", "LV", "HV", "METER", "HV", "LV"]
COLORS = ["#2374e1", "#e58b20", "#8b5ac7", "#148a77"]


def location(point):
    return dict(longitude=point[0], latitude=point[1], coordinate_system="GCJ-02")


def build(size):
    scenario_id = f"gz_power_4x{size}"
    teams = [dict(id=f"T{i+1}", name=f"模拟运维{i+1}组", skills=SKILLS[i],
                  start_node=f"S{i+1}", location=location(STARTS[i]), available_from=0,
                  available_to=32400, current_task_id=None, color=COLORS[i]) for i in range(4)]
    orders = [dict(id=f"W{i+1}", name=f"模拟作业点{i+1:02d}", node=f"N{i+1}",
                   location=location(POINTS[i]), required_skills=[REQUIRED[i]], priority="NORMAL",
                   service_seconds=1500 if i % 2 == 0 else 1200,
                   earliest_start=3600 if i == 4 else 3000 if i == 5 else 0,
                   latest_arrival=9000 if i in (4, 5) else 25200,
                   status="PENDING", locked=i in (4, 5),
                   locked_team_id=f"T{i % 4+1}" if i in (4, 5) else None) for i in range(size)]
    coords = {t['start_node']: STARTS[i] for i, t in enumerate(teams)}
    coords.update({o['node']: POINTS[i] for i, o in enumerate(orders)})
    matrix = {}
    for a, (ax, ay) in coords.items():
        matrix[a] = {}
        for b, (bx, by) in coords.items():
            # Pure synthetic scaling and deterministic direction bias, not a road estimate.
            units = math.hypot((ax-bx)*math.cos(math.radians(23.1)), ay-by)
            matrix[a][b] = 0 if a == b else int(math.ceil((240 + units*30000 + (sum(map(ord, a)) % 3)*30)/60)*60)
    routes = {}
    for i, team in enumerate(teams):
        node, departure = team['start_node'], team['available_from']
        stops = []
        for order in orders[i::4]:
            arrival = departure + matrix[node][order['node']]
            start = max(arrival, order['earliest_start'])
            departure = start + order['service_seconds']
            stops.append(dict(work_order_id=order['id'], assigned_team_id=team['id'],
                              arrival_time=arrival, service_start=start, departure_time=departure))
            node = order['node']
        routes[team['id']] = stops
    return dict(id=scenario_id, name=f"广州模拟运维 · 4组{size}单", description="自建广州天河、珠江新城、海珠模拟点位；非真实电网、非客户地址。所有耗时为合成值，连线为示意，不用于导航。",
                data_mode="SIMULATED", geometry_mode="SCHEMATIC", coordinate_system="GCJ-02",
                timezone="Asia/Shanghai", base_date="2026-12-13", time_origin="08:00:00", simulation_time=0,
                spatial_source="SELF_BUILT_SYNTHETIC_NOT_AMAP", teams=teams, orders=orders,
                simulated_travel_seconds=matrix,
                initial_schedule=dict(id=f"{scenario_id}_original", version=1, scenario_id=scenario_id,
                                      generated_at="2026-12-13T08:00:00+08:00", team_routes=routes,
                                      unassigned_order_ids=[], spatial_snapshot_id=f"{scenario_id}_synthetic_v1",
                                      source="PROVIDED_SIMULATED_ORIGINAL", geometry_mode="SCHEMATIC"))


if __name__ == '__main__':
    for count in (14, 16):
        (ROOT / f"gz_power_4x{count}.json").write_text(json.dumps(build(count), ensure_ascii=False, indent=2) + '\n')
