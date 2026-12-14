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
  class Marker { constructor(public options: Record<string, unknown>) {} on = vi.fn() }
  class Map { add = vi.fn(); clearMap = vi.fn(); setFitView = vi.fn(); destroy = vi.fn(); panTo = vi.fn(); on(e: string, cb: () => void) { if (e === 'complete') queueMicrotask(cb) } }
  return { Line, Marker, Map, load: vi.fn(), reset: vi.fn(), instances: [] as Map[] }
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
  maps.load.mockResolvedValue({ Map: class extends maps.Map { constructor() { super(); maps.instances.push(this) } }, Marker: maps.Marker, Polyline: maps.Line, Pixel: class {} })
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
