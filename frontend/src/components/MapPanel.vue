<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import AMapLoader from '@amap/amap-jsapi-loader'
import { getMapConfig } from '../api'
import type { Location, Scenario, Selection } from '../types'
import type { IsochroneResult, Segment, SpatialMode } from '../dispatch'

declare global {
  interface Window { _AMapSecurityConfig?: { serviceHost: string } }
}

const props = defineProps<{
  scenario: Scenario
  selection: Selection | null
  segments?: Segment[]
  spatialMode?: SpatialMode
  failed?: boolean
  pickingMode?: boolean
  pickedPoint?: Location | null
  isochrone?: IsochroneResult | null
}>()
const emit = defineEmits<{ select: [selection: Selection]; pick: [location: Location] }>()

const lineMode = computed(() => {
  const modes = new Set(props.segments?.map(s => s.spatial_mode))
  if (modes.size > 1) return '混合来源：真实实线 · 模拟虚线'
  if (props.segments !== undefined && modes.size === 0) return '当前无可用路线'
  return modes.has('AMAP_LIVE') || (props.spatialMode === 'AMAP_LIVE' && props.segments === undefined) ? '真实道路' : '示意连线'
})
const container = ref<HTMLDivElement | null>(null)
const status = ref('正在读取地图配置…')
const error = ref('')
const ready = ref(false)
let sdk: typeof AMap | null = null
let map: AMap.Map | null = null
let generation = 0
let timer: ReturnType<typeof setTimeout> | undefined
let completeTimer: ReturnType<typeof setTimeout> | undefined
const position = (p: Location): [number, number] => [p.longitude, p.latitude]

function fitPadding(): [number, number, number, number] {
  if (typeof window !== 'undefined' && window.innerWidth >= 1024) {
    return [76, 68, 96, 376]
  }
  return [76, 36, 96, 36]
}

function draw(fit = true) {
  const A = sdk
  if (!A || !map) return
  map.clearMap()
  const overlays: (AMap.Marker | AMap.Polyline | AMap.Polygon)[] = []
  if (props.isochrone?.polygons?.length && typeof A.Polygon === 'function') {
    for (const ring of props.isochrone.polygons) {
      if (ring.length < 3) continue
      overlays.push(new A.Polygon({
        path: ring,
        fillColor: '#1A66FF',
        fillOpacity: 0.14,
        strokeColor: '#1A66FF',
        strokeWeight: 2,
        strokeOpacity: 0.72,
        strokeStyle: 'solid',
        zIndex: 45,
      }))
    }
  }
  const orders = new Map(props.scenario.orders.map(order => [order.id, order]))
  for (const team of props.scenario.teams) {
    const marker = new A.Marker({
      position: position(team.location),
      title: `${team.id} ${team.name}${team.address ? ` · ${team.address}` : ' · 驻点'}`,
      content: `<div class="team-marker" style="--team-color:${team.color}"><span class="team-marker-dot"></span><span>${team.id}</span></div>`,
      offset: new A.Pixel(-24, -14),
      zIndex: 120,
    })
    marker.on('click', () => emit('select', { kind: 'team', id: team.id }))
    overlays.push(marker)
    const path = [
      position(team.location),
      ...props.scenario.initial_schedule.team_routes[team.id]!
        .map(stop => position(orders.get(stop.work_order_id)!.location)),
    ]
    if (props.segments === undefined && path.length > 1) {
      overlays.push(new A.Polyline({
        path,
        strokeColor: team.color,
        strokeWeight: 3,
        strokeOpacity: 0.72,
        strokeStyle: 'dashed',
        strokeDasharray: [7, 6],
        lineCap: 'round',
        lineJoin: 'round',
        zIndex: 60,
      }))
    }
  }
  for (const segment of props.segments ?? []) {
    const team = props.scenario.teams.find(t => t.id === segment.team_id)
    if (!team || segment.points.length < 2) continue
    overlays.push(new A.Polyline({
      path: segment.points,
      strokeColor: team.color,
      strokeWeight: segment.frozen ? 3 : 4,
      strokeOpacity: segment.frozen ? 0.45 : 0.85,
      strokeStyle: segment.spatial_mode === 'AMAP_LIVE' ? 'solid' : 'dashed',
      strokeDasharray: [7, 6],
      lineCap: 'round',
      lineJoin: 'round',
      zIndex: 60,
    }))
  }
  for (const order of props.scenario.orders) {
    const marker = new A.Marker({
      position: position(order.location),
      title: `${order.id} ${order.name}${order.locked ? ' · 锁定' : ''}`,
      content: `<div class="order-marker ${order.locked ? 'locked' : ''} ${order.priority === 'EMERGENCY' ? 'emergency-marker' : ''}">${order.locked ? '<span class="marker-diamond">◆</span>' : ''}${order.priority === 'EMERGENCY' ? '紧急单' : order.id}</div>`,
      offset: new A.Pixel(-19, -11),
      zIndex: order.priority === 'EMERGENCY' ? 125 : order.locked ? 115 : 110,
    })
    marker.on('click', () => emit('select', { kind: 'order', id: order.id }))
    overlays.push(marker)
  }
  if (props.pickedPoint) {
    overlays.push(new A.Marker({
      position: position(props.pickedPoint),
      title: '待确认突发点位',
      content: '<div class="picked-marker"><span class="picked-dot"></span>待确认点</div>',
      offset: new A.Pixel(-32, -14),
      zIndex: 135,
    }))
  }
  map.add(overlays)
  if (fit) map.setFitView(overlays, false, fitPadding())
}

async function start() {
  const token = ++generation
  clearTimeout(timer)
  clearTimeout(completeTimer)
  map?.destroy()
  map = null
  ready.value = false
  error.value = ''
  status.value = '正在读取地图配置…'
  try {
    const config = await getMapConfig()
    if (token !== generation) return
    if (!config.ready || !config.js_key) {
      error.value = config.message
      return
    }
    if (config.security_mode !== 'SERVER_PROXY' || config.security_proxy_path !== '/_AMapService') {
      error.value = '地图安全代理配置无效，请检查后端。'
      return
    }
    window._AMapSecurityConfig = { serviceHost: location.origin + config.security_proxy_path }
    status.value = '正在加载高德 JS API 2.0…'
    AMapLoader.reset()
    const loaded: typeof AMap = await Promise.race([
      AMapLoader.load({ key: config.js_key, version: '2.0', plugins: [] }),
      new Promise<never>((_, reject) => { timer = setTimeout(() => reject(new Error('SDK_TIMEOUT')), 15000) }),
    ])
    clearTimeout(timer)
    if (token !== generation || !container.value) return
    sdk = loaded
    map = new loaded.Map(container.value, {
      zoom: 12,
      center: [113.327, 23.116],
      viewMode: '2D',
      mapStyle: 'amap://styles/whitesmoke',
    })
    status.value = '正在加载地图底图…'
    map.on('complete', () => {
      if (token !== generation) return
      clearTimeout(completeTimer)
      ready.value = true
      error.value = ''
      status.value = '高德在线底图 · GCJ-02'
    })
    map.on('error', () => {
      if (token === generation) error.value = '地图服务加载失败，请检查 Key 域名白名单、安全密钥代理和网络。'
    })
    ;(map as unknown as { on: (e: string, cb: (ev: { lnglat?: { getLng?: () => number; getLat?: () => number; lng?: number; lat?: number } }) => void) => void }).on('click', ev => {
      if (!props.pickingMode || !ev?.lnglat) return
      const lng = typeof ev.lnglat.getLng === 'function' ? ev.lnglat.getLng() : Number(ev.lnglat.lng)
      const lat = typeof ev.lnglat.getLat === 'function' ? ev.lnglat.getLat() : Number(ev.lnglat.lat)
      if (!Number.isFinite(lng) || !Number.isFinite(lat)) return
      if (lng < 112.8 || lng > 114.0 || lat < 22.5 || lat > 24.0) return
      emit('pick', {
        longitude: Number(lng.toFixed(6)),
        latitude: Number(lat.toFixed(6)),
        coordinate_system: 'GCJ-02',
      })
    })
    completeTimer = setTimeout(() => {
      if (token === generation && !ready.value) error.value = '地图底图加载超时，请检查网络、Key 权限和 /_AMapService 代理；可重试。'
    }, 20000)
    draw(true)
  } catch {
    clearTimeout(timer)
    if (token === generation) error.value = '高德地图加载失败。请检查后端连接、JS Key、域名白名单、安全代理与网络后重试。'
  }
}

watch([() => props.scenario, () => props.segments, () => props.isochrone], () => draw(true))
watch(() => props.pickedPoint, (next) => {
  draw(false)
  if (next && map) map.panTo(position(next))
})
watch(() => props.selection, selection => {
  if (!selection || !map) return
  const point = selection.kind === 'team'
    ? props.scenario.teams.find(t => t.id === selection.id)
    : props.scenario.orders.find(o => o.id === selection.id)
  if (point) map.panTo(position(point.location))
})
onMounted(start)
onBeforeUnmount(() => {
  generation++
  clearTimeout(timer)
  clearTimeout(completeTimer)
  map?.destroy()
})
</script>

<template>
  <section class="map-panel" :class="{ 'is-picking': pickingMode }" aria-label="广州运维地图">
    <div ref="container" class="map-canvas" data-testid="map-canvas"></div>

    <div v-if="pickingMode" class="pick-banner glass-pill" role="status">
      <span class="pick-beacon" aria-hidden="true"></span>
      <span>地图选点模式：单击广州地图任意位置选取抢修故障点</span>
    </div>

    <div v-if="error" class="map-error glass-card" role="alert">
      <strong>地图暂不可用</strong>
      <p>{{ error }}</p>
      <button class="glass-btn glass-btn-primary" @click="start">重试加载地图</button>
      <small>业务列表仍可查看；当前没有真实导航路线。</small>
    </div>
    <div v-else-if="!ready" class="map-loading glass-pill" role="status">
      <span class="loading-pulse" aria-hidden="true"></span>
      <span>{{ status }}</span>
    </div>

    <!-- Single persistent compliance legend (bottom-right beside dock) -->
    <div class="map-legend glass-pill">
      <span class="status-dot" :class="{ live: ready, err: Boolean(error) }" aria-hidden="true"></span>
      <span class="legend-status">{{ status }}</span>
      <span class="legend-sep" aria-hidden="true"></span>
      <div class="legend-items">
        <span v-for="team in scenario.teams" :key="team.id" class="legend-chip">
          <i :style="{ background: team.color }"></i>{{ team.id }}
        </span>
        <span class="legend-chip legend-lock">◆ 锁定</span>
        <span v-if="isochrone" class="legend-chip legend-iso">千舆 {{ isochrone.travel_time_minutes }}分圈</span>
      </div>
      <span class="legend-sep" aria-hidden="true"></span>
      <span class="legend-mode">模拟业务数据 · {{ lineMode }}{{ failed ? ' · 无可行路线预览' : '' }}</span>
    </div>
  </section>
</template>

<style>
.map-panel.is-picking .map-canvas {
  cursor: crosshair;
}
.pick-banner {
  position: fixed;
  top: var(--gutter);
  left: 50%;
  transform: translateX(-16%);
  z-index: 28;
  display: inline-flex;
  align-items: center;
  gap: 8px;
  height: 36px;
  padding: 0 16px;
  font-size: 12px;
  font-weight: 600;
  color: var(--brand);
  border-color: var(--brand-ring);
}
.pick-beacon {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--brand);
  box-shadow: 0 0 0 4px var(--brand-soft-strong);
}
.order-marker.emergency-marker {
  border-color: var(--danger-border);
  color: var(--danger-ink);
  background: rgba(255, 245, 245, 0.96);
  box-shadow: 0 4px 14px rgba(220, 38, 38, 0.18);
}
.picked-marker {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 4px 10px;
  border-radius: 999px;
  background: var(--brand);
  color: #ffffff;
  font-size: 11px;
  font-weight: 600;
  border: 1.5px solid #ffffff;
  box-shadow: 0 6px 18px rgba(26, 102, 255, 0.34);
  white-space: nowrap;
}
.picked-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: #ffffff;
}
.legend-iso {
  color: var(--brand);
  font-weight: 600;
}
</style>
