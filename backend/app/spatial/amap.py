"""Server-only AMap Web adapter. No raw response persistence or credential logging."""
from __future__ import annotations

import asyncio
import hashlib
import logging
import time
import weakref
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable

import httpx


class SpatialError(Exception):
    def __init__(self, code: str, message: str):
        self.code, self.message = code, message
        super().__init__(message)


class CredentialFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage().lower()
        return 'key=' not in message and 'jscode=' not in message


logging.getLogger('httpx').addFilter(CredentialFilter())
logging.getLogger('httpcore').addFilter(CredentialFilter())


class KeyLimiter:
    """One in-flight request per Key; starts at least 0.5 seconds apart."""
    def __init__(self, clock: Callable = time.monotonic, sleep: Callable = asyncio.sleep):
        self.lock = asyncio.Lock()
        self.clock, self.sleep = clock, sleep
        self.last_start: float | None = None

    @asynccontextmanager
    async def slot(self):
        async with self.lock:
            while self.last_start is not None and self.clock() - self.last_start < 0.5:
                await self.sleep(0.5 - (self.clock() - self.last_start))
            self.last_start = self.clock()
            yield


# Single worker process: every adapter sharing a Key uses this same lock.
# Loop scoping supports separate TestClient loops without reusing bound asyncio locks.
_registry: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


def shared_limiter(key: str) -> KeyLimiter:
    loop = asyncio.get_running_loop()
    by_key = _registry.setdefault(loop, {})
    fingerprint = hashlib.sha256(key.encode()).digest()
    return by_key.setdefault(fingerprint, KeyLimiter())


@dataclass
class SpatialSnapshot:
    mode: str
    nodes: dict[str, tuple[float, float]]
    durations: dict[tuple[str, str], int] = field(default_factory=dict)
    distances: dict[tuple[str, str], int] = field(default_factory=dict)
    queried_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    geometries: dict[tuple[str, str], list[list[float]]] = field(default_factory=dict)
    cache_started_at: float = field(default_factory=time.monotonic)
    last_queried_at: str | None = None


class AmapAdapter:
    def __init__(self, key: str, client: httpx.AsyncClient, *, limiter: KeyLimiter | None = None,
                 retries: int = 2):
        self._key, self.client = key, client
        self.limiter = limiter or shared_limiter(key)
        self.retries = retries

    def ensure_configured(self) -> None:
        if not self._key:
            raise SpatialError('AMAP_NOT_CONFIGURED', '服务端未配置 AMAP_WEB_KEY；请选择模拟路网或由负责人配置。')

    async def _get(self, path: str, params: dict) -> dict:
        self.ensure_configured()
        for attempt in range(self.retries + 1):
            retry = False
            try:
                async with self.limiter.slot():
                    response = await self.client.get('https://restapi.amap.com' + path,
                                                     params={**params, 'key': self._key}, timeout=10)
                if response.status_code == 429:
                    raise SpatialError('AMAP_QUOTA', '高德请求频率或配额受限；未切换为模拟成本。')
                if response.status_code >= 500:
                    retry = True
                elif response.status_code != 200:
                    raise SpatialError('AMAP_HTTP', '高德空间接口返回 HTTP 错误。')
                else:
                    body = response.json()
                    if not isinstance(body, dict):
                        raise ValueError('invalid envelope')
                    if str(body.get('status')) == '1':
                        return body
                    code = str(body.get('infocode', ''))
                    if code in {'10003', '10004', '10010', '10014', '10019', '10020', '10021', '10029', '10044'}:
                        raise SpatialError('AMAP_QUOTA', '高德配额/频率限制；请核对控制台，不自动降级。')
                    if code in {'10016', '10017'}:
                        retry = True
                    else:
                        raise SpatialError('AMAP_REJECTED', '高德拒绝空间请求，请核对服务权限与参数。')
            except (httpx.TimeoutException, httpx.TransportError):
                retry = True
            except (ValueError, TypeError):
                raise SpatialError('AMAP_INVALID_RESPONSE', '高德返回不可解析的数据。') from None
            if retry and attempt < self.retries:
                await asyncio.sleep(0.25 * (2 ** attempt))
                continue
            raise SpatialError('AMAP_UNAVAILABLE', '高德空间服务超时或暂不可用；有界重试已结束。')
        raise AssertionError('unreachable')

    @staticmethod
    def _coord(point: tuple[float, float]) -> str:
        return f'{point[0]:.6f},{point[1]:.6f}'

    async def fill_matrix(self, snapshot: SpatialSnapshot, origins: list[str], destinations: list[str]) -> None:
        if snapshot.mode != 'AMAP_LIVE':
            raise SpatialError('SPATIAL_MODE', '实时接口不能写入模拟空间快照。')
        for destination in destinations:
            snapshot.durations[destination, destination] = 0
            snapshot.distances[destination, destination] = 0
            missing = [o for o in dict.fromkeys(origins) if o != destination and (o, destination) not in snapshot.durations]
            for offset in range(0, len(missing), 100):
                batch = missing[offset:offset + 100]
                body = await self._get('/v3/distance', {
                    'origins': '|'.join(self._coord(snapshot.nodes[o]) for o in batch),
                    'destination': self._coord(snapshot.nodes[destination]), 'type': '1', 'output': 'JSON',
                })
                snapshot.last_queried_at = datetime.now(timezone.utc).isoformat()
                try:
                    rows = body['results']
                    if len(rows) != len(batch):
                        raise ValueError('missing edge')
                    parsed = {}
                    for row in rows:
                        index = int(row['origin_id']) - 1
                        if (index not in range(len(batch)) or index in parsed or str(row.get('info', 'OK')) != 'OK'
                                or str(row.get('dest_id', '1')) != '1'):
                            raise ValueError('bad origin')
                        duration, distance = int(row['duration']), int(row['distance'])
                        if not 0 <= duration <= 604800 or distance < 0:
                            raise ValueError('invalid cost')
                        parsed[index] = (duration, distance)
                    for index, (duration, distance) in parsed.items():
                        edge = batch[index], destination
                        snapshot.durations[edge], snapshot.distances[edge] = duration, distance
                except (KeyError, TypeError, ValueError, OverflowError):
                    raise SpatialError('AMAP_MISSING_EDGE', '高德矩阵存在失败或缺失边，已停止真实求解，绝不填零。') from None

    async def augment(self, snapshot: SpatialSnapshot, new_id: str, point: tuple[float, float],
                      old_nodes: list[str], pending_nodes: list[str]) -> None:
        snapshot.nodes[new_id] = point
        # Reverse: old -> new, one batch. Forward: new -> pending, N destinations.
        await self.fill_matrix(snapshot, old_nodes, [new_id])
        await self.fill_matrix(snapshot, [new_id], pending_nodes)

    async def geometry(self, snapshot: SpatialSnapshot, origin: str, destination: str) -> list[list[float]]:
        if snapshot.mode != 'AMAP_LIVE':
            raise SpatialError('SPATIAL_MODE', '模拟快照不能调用真实道路几何。')
        edge = origin, destination
        if edge in snapshot.geometries:
            return snapshot.geometries[edge]
        body = await self._get('/v5/direction/driving', {
            'origin': self._coord(snapshot.nodes[origin]),
            'destination': self._coord(snapshot.nodes[destination]), 'show_fields': 'polyline',
        })
        try:
            points = []
            for step in body['route']['paths'][0]['steps']:
                for value in step['polyline'].split(';'):
                    x, y = map(float, value.split(','))
                    if not 112 <= x <= 115 or not 22 <= y <= 25:
                        raise ValueError('invalid GCJ-02 path')
                    if not points or points[-1] != [x, y]:
                        points.append([x, y])
            if len(points) < 2:
                raise ValueError('empty path')
        except (KeyError, IndexError, ValueError, TypeError):
            raise SpatialError('AMAP_GEOMETRY', '高德路线几何缺失；未以直线替代真实道路。') from None
        snapshot.last_queried_at = datetime.now(timezone.utc).isoformat()
        snapshot.geometries[edge] = points
        return points
