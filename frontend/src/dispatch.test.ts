import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { createApp, h, nextTick, ref, type App as VueApp, type Component } from 'vue'
import DispatchPanel from './components/DispatchPanel.vue'
import MapPanel from './components/MapPanel.vue'
import App from './App.vue'
import type { Adopted, BoardRender, Bundle, Candidate, Segment } from './dispatch'
import type { Scenario } from './types'
import raw from '../../scenarios/gz_power_4x14.json'

const maps = vi.hoisted(() => {
  class Line { constructor(public options: Record<string, unknown>) {} }
  class Polygon { constructor(public options: Record<string, unknown>) {} }
  class Marker {
    events: Record<string, () => void> = {}
    constructor(public options: Record<string, unknown>) {}
    on(e: string, cb: () => void) { this.events[e] = cb }
  }
  class Map {
    add = vi.fn(); clearMap = vi.fn(); setFitView = vi.fn(); destroy = vi.fn(); panTo = vi.fn()
    events: Record<string, (ev?: unknown) => void> = {}
    on(e: string, cb: (ev?: unknown) => void) {
      this.events[e] = cb
      if (e === 'complete') queueMicrotask(() => cb())
    }
  }
  return { Line, Polygon, Marker, Map, load: vi.fn(), reset: vi.fn(), instances: [] as Map[] }
})
vi.mock('@amap/amap-jsapi-loader', () => ({ default: { load: maps.load, reset: maps.reset } }))
const fixture = raw as Scenario
const segment: Segment = { team_id: 'T1', from_node: 'S1', to_node: 'W1', spatial_mode: 'SIMULATED', frozen: false, points: [[113.3, 23.1], [113.32, 23.12]] }
function candidate(strategy: Candidate['strategy'], status: Candidate['solver_status'] = 'OPTIMAL'): Candidate {
  const feasible = status === 'FEASIBLE' || status === 'OPTIMAL'
  return { candidate_id: `C_${strategy}`, strategy, solver_status: status, feasible, solve_time_ms: 123, total_time_ms: 124,
    validation_passed: feasible ? true : null, composed_validation_passed: feasible,
    metrics: feasible ? { total_travel_min: 36, emergency_response_min: { E: 24 }, disruption_rate: .25,
      team_changed_count: 2, unassigned_count: 0, normal_late_count: 0, full_total_travel_seconds: 3600 } : null,
    changes: feasible ? [{ order_id: 'W8', old_team: 'T1', new_team: 'T2', delta_min: 4 }] : [],
    infeasibility_reasons: feasible ? [] : [status === 'UNKNOWN' ? '未证明无解' : '剩余可用时段不足以容纳服务时长'], violations: [],
    full_routes: feasible ? fixture.initial_schedule.team_routes : {}, unassigned_orders: [],
    segments: feasible ? [{ ...segment, team_id: strategy === 'cost' ? 'T2' : 'T1' }] : [] }
}
function bundle(): Bundle {
  return { event_id: 'event1', base_schedule_version: 1, effective_time: 600, spatial_mode: 'SIMULATED', orders: fixture.orders,
    frozen_prefix: { T1: fixture.initial_schedule.team_routes.T1!.slice(0, 1) },
    candidates: [candidate('response'), candidate('stability', 'FEASIBLE'), candidate('cost')], total_time_ms: 1500 }
}
function adopted(version = 2): Adopted {
  return { schedule_version: version, effective_time: 600, orders: fixture.orders, team_routes: fixture.initial_schedule.team_routes,
    unassigned_order_ids: [], segments: [segment], unavailable_team_ids: [] }
}
let app: VueApp | null
let host: HTMLDivElement
let views: BoardRender[]
function mount(component: Component = DispatchPanel, props: Record<string, unknown> = { scenario: fixture, onRender: (v: BoardRender) => views.push(v) }) {
  host = document.createElement('div'); document.body.appendChild(host)
  app = createApp(component, props); app.mount(host)
}
async function settle() { await new Promise(resolve => setTimeout(resolve, 0)); await nextTick() }
function button(text: string) { return [...host.querySelectorAll('button')].find(b => b.textContent?.trim() === text)! }
function submit() { host.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })) }
function mockAPI(handler?: (action: string, body: Record<string, unknown>) => Response) {
  const calls: { action: string; body: Record<string, unknown> }[] = []
  vi.stubGlobal('fetch', vi.fn(async (url: unknown, init?: RequestInit) => {
    const action = String(url).split('/').at(-1)!
    if (!init?.body) {
      const data = action === 'map' ? { ready: true, js_key: 'public-js-key', security_mode: 'SERVER_PROXY', security_proxy_path: '/_AMapService', api_version: '2.0' }
        : action === 'scenarios' ? [{ id: fixture.id, name: fixture.name, order_count: 14 }] : fixture
      return new Response(JSON.stringify(data))
    }
    const body = JSON.parse(String(init.body)) as Record<string, unknown>
    calls.push({ action, body })
    if (handler) return handler(action, body)
    const data = action === 'simulate' ? { ...bundle(), event_id: body.event_id } : adopted(action === 'reset' ? 3 : 2)
    return new Response(JSON.stringify(data))
  }))
  return calls
}
beforeEach(() => {
  views = []; maps.instances = []
  maps.load.mockResolvedValue({ Map: class extends maps.Map { constructor() { super(); maps.instances.push(this) } }, Marker: maps.Marker, Polyline: maps.Line, Polygon: maps.Polygon, Pixel: class {} })
  mockAPI()
})
afterEach(() => { app?.unmount(); app = null; host?.remove(); vi.unstubAllGlobals() })

it('submits structured simulation, switches real candidate metrics and requires explicit two-step adoption', async () => {
  const calls = mockAPI(); mount()
  submit(); await settle()
  expect(calls[0]!.body.spatial_mode).toBe('SIMULATED')
  expect((calls[0]!.body.event as Record<string, unknown>).sla_seconds).toBe(3600)
  expect(host.querySelectorAll('.candidate-card')).toHaveLength(3)
  expect(host.textContent).toContain('24 分钟')
  expect(host.textContent).toContain('独立校验 / 拼接 PASS')
  host.querySelector<HTMLButtonElement>('[data-testid="strategy-cost"]')!.click(); await settle()
  expect(views.at(-1)!.segments![0]!.team_id).toBe('T2')
  expect(calls).toHaveLength(1)
  button('人工确认采用').click(); await settle()
  expect(calls).toHaveLength(1)
  button('确认采用此方案').click(); await settle()
  expect(calls[1]!.action).toBe('adopt')
  expect(calls[1]!.body).toMatchObject({ confirmed: true, base_schedule_version: 1, candidate_id: 'C_cost' })
  expect(host.textContent).toContain('正式排程 v2')
  expect(views.at(-1)!.scenario.initial_schedule.version).toBe(2)
  submit(); await settle()
  expect(calls[2]!.body.base_schedule_version).toBe(2)
  expect(calls[2]!.body.event_id).not.toBe(calls[0]!.body.event_id)
})

it('exposes three presets, explicit live mode, and monotonic reset version', async () => {
  const calls = mockAPI(); mount()
  button('锁定预约冲突').click(); await settle()
  expect((host.querySelector('[aria-label="不可用班组"]') as HTMLSelectElement).value).toBe('T1')
  button('班组不可用').click(); await settle()
  const mode = host.querySelector<HTMLSelectElement>('[aria-label="空间模式"]')!
  mode.value = 'AMAP_LIVE'; mode.dispatchEvent(new Event('change')); await settle()
  submit(); await settle()
  expect(calls[0]!.body).toMatchObject({ spatial_mode: 'AMAP_LIVE', event: { kind: 'TEAM_UNAVAILABLE', team_id: 'T4' } })
  button('重置场景').click(); await settle()
  expect(calls[1]!.action).toBe('reset')
  expect(host.querySelectorAll('.candidate-card')).toHaveLength(0)
  expect(views.at(-1)!.scenario.initial_schedule.version).toBe(3)
  expect(views.at(-1)!.mode).toBe('SIMULATED')
})

it('keeps INFEASIBLE and UNKNOWN distinct with no fake routes or adoption', async () => {
  mockAPI(() => new Response(JSON.stringify({ ...bundle(), candidates: [candidate('response', 'INFEASIBLE'), candidate('stability', 'UNKNOWN'), candidate('cost', 'INFEASIBLE')] })))
  mount(); submit(); await settle()
  expect(host.textContent).toContain('INFEASIBLE')
  expect(host.textContent).toContain('UNKNOWN')
  expect(host.textContent).toContain('未证明无解')
  expect(views.at(-1)!.segments).toEqual([])
  expect(views.at(-1)!.failed).toBe(true)
  expect(button('人工确认采用').disabled).toBe(true)
  expect(host.querySelectorAll('.candidate-metrics')).toHaveLength(0)
})

it('reuses the idempotency key after failed request and never claims adoption on CAS conflict', async () => {
  let attempts = 0
  const calls = mockAPI((action, body) => {
    if (action === 'simulate' && attempts++ === 0) return new Response('{}', { status: 503 })
    if (action === 'adopt') return new Response(JSON.stringify({ code: 'VERSION_CONFLICT', message: '排程版本已变化' }), { status: 409 })
    return new Response(JSON.stringify({ ...bundle(), event_id: body.event_id }))
  })
  mount(); submit(); await settle()
  expect(host.querySelector('[role="alert"]')).not.toBeNull()
  submit(); await settle()
  expect(calls[0]!.body.event_id).toBe(calls[1]!.body.event_id)
  button('人工确认采用').click(); await settle()
  button('确认采用此方案').click(); await settle()
  expect(host.querySelector('[role="alert"]')!.textContent).toContain('VERSION_CONFLICT')
  expect(host.textContent).not.toContain('已人工采用')
})

it('draws LIVE solid and simulated history dashed, and removes routes for an unsolved candidate', async () => {
  const lines = ref<Segment[]>([{ ...segment, frozen: true }, { ...segment, spatial_mode: 'AMAP_LIVE', from_node: 'W1', to_node: 'W2' }])
  const emergency = { ...fixture.orders[0]!, id: 'E_TEST', node: 'E_NODE', priority: 'EMERGENCY' as const }
  const scenario = { ...fixture, orders: [...fixture.orders, emergency] }
  mount({ render: () => h(MapPanel, { scenario, selection: null, segments: lines.value, spatialMode: 'AMAP_LIVE' }) }, {})
  await settle()
  let overlays = maps.instances[0]!.add.mock.lastCall![0] as unknown[]
  expect(overlays.filter(o => o instanceof maps.Line).map(o => (o as InstanceType<typeof maps.Line>).options.strokeStyle)).toEqual(['dashed', 'solid'])
  expect(overlays.some(o => o instanceof maps.Marker && String(o.options.content).includes('emergency-marker'))).toBe(true)
  expect(host.textContent).toContain('真实实线 · 模拟虚线')
  lines.value = []; await settle()
  overlays = maps.instances[0]!.add.mock.lastCall![0] as unknown[]
  expect(overlays.filter(o => o instanceof maps.Line)).toHaveLength(0)
})

it('keeps the V2 single sidebar and routes dispatch preview into the compact timeline', async () => {
  mount(App, {}); await settle()
  expect(host.querySelectorAll('.sidebar-island')).toHaveLength(1)
  expect(host.querySelectorAll('.map-stage')).toHaveLength(1)
  button('突发推演').click(); await settle()
  submit(); await settle()
  expect(host.querySelectorAll('.candidate-card')).toHaveLength(3)
  expect(host.querySelector('.bottom-drawer')!.textContent).toContain('冻结前缀')
  expect(host.querySelector('.bottom-drawer')!.textContent).toContain('W8')
  expect(host.querySelectorAll('.inspector-float')).toHaveLength(0)
})

it('parses natural language via MCP candidates, supports map picking, and triggers inspector edits', async () => {
  const calls = mockAPI((action, body) => {
    if (action === 'parse-event') {
      return new Response(JSON.stringify({
        status: 'NEEDS_CLARIFICATION',
        event_kind: 'EMERGENCY_INSERT',
        summary: '识别为突发抢修：珠江新城东塔，已阻断模型坐标并由高德 MCP 定位',
        missing_fields: ['required_skills'],
        questions: ['请确认所需技能（HV / LV / METER）。'],
        provenance: {
          llm_model: 'deepseek-chat',
          spatial_tool: 'AMAP_MCP',
          llm_fabricated_coords_blocked: true,
        },
        location_candidates: [
          { name: '周大福金融中心（东塔）', address: '广州市天河区珠江东路6号', longitude: 113.3282, latitude: 23.1191, source: 'AMAP_MCP:maps_text_search' },
          { name: '东塔停车场入口', address: '广州市天河区花城大道东段', longitude: 113.3295, latitude: 23.1185, source: 'AMAP_MCP:maps_text_search' },
        ],
        draft: {
          kind: 'EMERGENCY_INSERT',
          name: '东塔配电室抢修',
          address: '广州市天河区珠江东路6号',
          required_skills: ['HV'],
          sla_minutes: 45,
          service_minutes: 30,
          location: { longitude: 113.3282, latitude: 23.1191, coordinate_system: 'GCJ-02' },
        },
      }))
    }
    return new Response(JSON.stringify(action === 'simulate' ? { ...bundle(), event_id: body.event_id } : adopted(2)))
  })
  mount(App, {}); await settle()

  // 1. Click a team in schedule -> quick action "设为临时不可用并推演"
  host.querySelector<HTMLButtonElement>('.team-row')!.click(); await settle()
  expect(host.querySelector('.inspector-float')?.textContent).toContain('天河一班')
  button('设为临时不可用并推演').click(); await settle()
  expect(calls[0]!.action).toBe('simulate')
  expect(calls[0]!.body.event).toEqual({ kind: 'TEAM_UNAVAILABLE', team_id: 'T1' })

  // 2. Natural language parse -> select 2nd MCP candidate -> verify form backfill
  const ta = host.querySelector<HTMLTextAreaElement>('textarea')!
  ta.value = '珠江新城东塔附近突然跳闸，45分钟内抢修'
  ta.dispatchEvent(new Event('input'))
  await settle()
  button('AI 解析事件').click(); await settle()
  expect(calls[1]!.action).toBe('parse-event')
  expect(host.textContent).toContain('已阻断模型坐标，仅采信高德 MCP 空间定位')
  const candidateBtns = host.querySelectorAll<HTMLButtonElement>('.place-option')
  expect(candidateBtns).toHaveLength(2)
  candidateBtns[1]!.click(); await settle()
  expect((host.querySelector('[aria-label="故障地点说明"]') as HTMLInputElement).value).toBe('广州市天河区花城大道东段')

  // 3. Map click-to-pick mode
  button('地图选点').click(); await settle()
  expect(host.textContent).toContain('地图选点模式')
  maps.instances[0]!.events.click!({ lnglat: { lng: 113.3412, lat: 23.1245 } })
  await settle()
  expect((host.querySelector('[aria-label="紧急点经度"]') as HTMLInputElement).value).toBe('113.3412')
  expect((host.querySelector('[aria-label="紧急点纬度"]') as HTMLInputElement).value).toBe('23.1245')

  // 4. Select pending order W8 -> inline edit -> ORDER_UPDATE simulate
  button('原排程').click(); await settle()
  const w8Btn = [...host.querySelectorAll<HTMLButtonElement>('.order-row')].find(b => b.textContent?.includes('W8'))!
  w8Btn.click(); await settle()
  expect(host.querySelector('.inspector-float')?.textContent).toContain('工单详情')
  const durInput = host.querySelector<HTMLInputElement>('[aria-label="编辑服务时长分钟"]')!
  durInput.value = '35'
  durInput.dispatchEvent(new Event('input'))
  await settle()
  button('按修改重排推演').click(); await settle()
  expect(calls[2]!.action).toBe('simulate')
  expect(calls[2]!.body.event).toMatchObject({ kind: 'ORDER_UPDATE', order_id: 'W8', service_seconds: 2100 })
})

it('queries on-demand Qianyu isochrone, renders map polygon, and clears cleanly', async () => {
  const calls = mockAPI((action, body) => {
    if (action === 'isochrone') {
      return new Response(JSON.stringify({
        task_id: 'iso-task-1',
        task_type: 'ISOCHRONE_TASK',
        cached: false,
        credits_note: '高德千舆本次新算（250 积分/成功任务，状态与结果查询免费）',
        origin_label: '天河一班驻点',
        location: { longitude: 113.32452, latitude: 23.13221, coordinate_system: 'GCJ-02' },
        travel_time_minutes: 15,
        transport_mode_code: 5,
        transport_mode_label: '驾车',
        smooth: true,
        exclude_water: true,
        queried_at: '2026-12-14 10:15:00 CST',
        execution_time_s: 4.7,
        elapsed_ms: 5200,
        polygons: [[[113.30, 23.10], [113.36, 23.10], [113.36, 23.15], [113.30, 23.15]]],
        ring_count: 1,
        vertex_count: 4,
        covered_order_ids: ['W1', 'W5', 'W9'],
        total_order_count: 14,
        target_inside: true,
        disclaimer: '仅展示指定起点与时间预算下的高德千舆静态路网可达范围，不单独作为全局排程有解或无解证明。',
        source: 'AMAP_QIANYU_ISOCHRONE',
      }))
    }
    return new Response(JSON.stringify(action === 'simulate' ? { ...bundle(), event_id: body.event_id } : adopted(2)))
  })
  mount(App, {}); await settle()
  button('突发推演').click(); await settle()
  button('按需查询等时圈（250积分/新查）').click(); await settle()

  expect(calls[0]!.action).toBe('isochrone')
  expect(calls[0]!.body).toMatchObject({ travel_time_minutes: 15, transport_mode_code: 5, exclude_water: true })
  expect(host.textContent).toContain('250 积分新算')
  expect(host.textContent).toContain('覆盖工单 3/14 单')
  expect(host.textContent).toContain('在可达圈内')
  expect(host.textContent).toContain('千舆 15分圈')
  let overlays = maps.instances[0]!.add.mock.lastCall![0] as unknown[]
  expect(overlays.filter(o => o instanceof maps.Polygon)).toHaveLength(1)

  button('清除图层').click(); await settle()
  overlays = maps.instances[0]!.add.mock.lastCall![0] as unknown[]
  expect(overlays.filter(o => o instanceof maps.Polygon)).toHaveLength(0)
})
