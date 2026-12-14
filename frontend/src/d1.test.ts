import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, h, nextTick, ref, type App as VueApp, type Component } from 'vue'
import App from './App.vue'
import MapPanel from './components/MapPanel.vue'
import { formatTime } from './api'
import rawMain from '../../scenarios/gz_power_4x16.json'
import rawBackup from '../../scenarios/gz_power_4x14.json'
import type { Scenario } from './types'

const maps = vi.hoisted(() => {
  class FakeMap {
    add = vi.fn()
    clearMap = vi.fn()
    setFitView = vi.fn()
    panTo = vi.fn()
    destroy = vi.fn()
    on(event: string, cb: () => void) { if (event === 'complete') queueMicrotask(cb) }
  }
  class FakeMarker {
    events: Record<string, () => void> = {}
    constructor(public options: Record<string, unknown>) {}
    on(event: string, cb: () => void) { this.events[event] = cb }
  }
  class FakeLine { constructor(public options: Record<string, unknown>) {} }
  return { load: vi.fn(), reset: vi.fn(), FakeMap, FakeMarker, FakeLine,
    instances: [] as FakeMap[] }
})
vi.mock('@amap/amap-jsapi-loader', () => ({ default: { load: maps.load, reset: maps.reset } }))

const primary = rawMain as Scenario
const backup = rawBackup as Scenario
const goodConfig = { ready: true, js_key: 'public-js-key', security_mode: 'SERVER_PROXY',
  security_proxy_path: '/_AMapService', api_version: '2.0', message: 'ok' }
let app: VueApp | null = null
let host: HTMLDivElement
function mount(component: Component, props = {}) {
  host = document.createElement('div')
  document.body.appendChild(host)
  app = createApp(component, props)
  app.mount(host)
}
async function settle() {
  await new Promise(resolve => setTimeout(resolve, 0))
  await nextTick()
}
function mockApi(config = goodConfig) {
  vi.stubGlobal('fetch', vi.fn(async (url: unknown) => {
    const path = String(url)
    let value: unknown
    if (path === '/api/config/map') value = config
    else if (path === '/api/scenarios') value = [primary, backup].map(s => ({ id: s.id, name: s.name,
      team_count: 4, order_count: s.orders.length, data_mode: s.data_mode, geometry_mode: s.geometry_mode }))
    else value = path.endsWith('14') ? backup : primary
    return new Response(JSON.stringify(value), { status: 200, headers: { 'content-type': 'application/json' } })
  }))
}
beforeEach(() => {
  maps.instances.length = 0
  maps.load.mockResolvedValue({ Map: class extends maps.FakeMap {
    constructor() { super(); maps.instances.push(this) }
  }, Marker: maps.FakeMarker, Polyline: maps.FakeLine, Pixel: class {} })
  mockApi()
})
afterEach(() => { app?.unmount(); app = null; host?.remove(); vi.unstubAllGlobals() })

describe('D1 map and workbench', () => {
  it('formats integer second offsets and cross-day labels', () => {
    expect(formatTime(0)).toBe('08:00')
    expect(formatTime(3660)).toBe('09:01')
    expect(formatTime(86400)).toBe('+1天 08:00')
  })
  it('sets serviceHost before SDK load and renders all points plus four schematic routes', async () => {
    mount(MapPanel, { scenario: primary, selection: null })
    await settle()
    expect(window._AMapSecurityConfig?.serviceHost).toBe(location.origin + '/_AMapService')
    expect(maps.load).toHaveBeenCalledWith({ key: 'public-js-key', version: '2.0', plugins: [] })
    const overlays = maps.instances[0]!.add.mock.calls[0]![0] as unknown[]
    expect(overlays.filter(o => o instanceof maps.FakeMarker)).toHaveLength(20)
    expect(overlays.filter(o => o instanceof maps.FakeLine)).toHaveLength(4)
    expect(overlays.filter(o => o instanceof maps.FakeMarker && String(o.options.content).includes('order-marker locked'))).toHaveLength(2)
    expect(host.textContent).toContain('模拟业务数据 · 示意连线')
    expect(host.textContent).toContain('高德在线底图')
    expect(host.querySelector('[role="alert"]')).toBeNull()
    const map = maps.instances[0]!
    app!.unmount(); app = null
    expect(map.destroy).toHaveBeenCalledOnce()
  })
  it('reports missing key without loading SDK', async () => {
    mockApi({ ...goodConfig, ready: false, js_key: '', message: '地图未配置 AMAP_JS_KEY' })
    mount(MapPanel, { scenario: primary, selection: null })
    await settle()
    expect(maps.load).not.toHaveBeenCalled()
    expect(host.querySelector('[role="alert"]')?.textContent).toContain('地图未配置')
  })
  it('SDK rejection shows a safe message and supports retry', async () => {
    maps.load.mockRejectedValueOnce(new Error('secret-sensitive-sdk-url'))
    mount(MapPanel, { scenario: primary, selection: null })
    await settle()
    expect(host.textContent).toContain('地图加载失败')
    expect(host.textContent).not.toContain('secret-sensitive-sdk-url')
    host.querySelector('button')!.click()
    await settle()
    expect(host.querySelector('[role="alert"]')).toBeNull()
  })
  it('redraws on scenario change, clears old overlays and fits viewport', async () => {
    const current = ref(primary)
    mount({ render: () => h(MapPanel, { scenario: current.value, selection: null }) })
    await settle()
    current.value = backup
    await settle()
    const map = maps.instances[0]!
    expect(map.clearMap).toHaveBeenCalledTimes(2)
    expect((map.add.mock.lastCall![0] as unknown[])).toHaveLength(22) // 4 starts + 14 orders + 4 lines
    expect(map.setFitView).toHaveBeenCalledTimes(2)
  })
  it('opens marker details, switches 16/14 scenarios, and keeps placeholders disabled', async () => {
    mount(App)
    await settle()
    expect(host.textContent).toContain('4 班组 /16 工单')
    const overlays = maps.instances[0]!.add.mock.calls[0]![0] as unknown[]
    const locked = overlays.find(o => o instanceof maps.FakeMarker && o.options.title === 'W5 天河北高压箱变检修 · 锁定') as InstanceType<typeof maps.FakeMarker>
    locked.events.click!()
    await settle()
    expect(host.querySelector('.detail-card')?.textContent).toContain('锁定 T1')
    expect(host.querySelector('.detail-card')?.textContent).toContain('天河区')
    expect(host.querySelector('textarea')?.disabled).toBe(false)
    expect([...host.querySelectorAll('button')].find(b => b.textContent?.includes('按需查询等时圈'))?.disabled).toBe(false)
    const select = host.querySelector('select')!
    select.value = backup.id
    select.dispatchEvent(new Event('change'))
    await settle()
    expect(host.querySelectorAll('.order-list li')).toHaveLength(14)
    expect(host.textContent).toContain('SELF_BUILT_SYNTHETIC_NOT_AMAP')
    expect(host.querySelector('.detail-card')).toBeNull()
  })
  it('failed scene switch retains the displayed scenario and reports HTTP status', async () => {
    mount(App)
    await settle()
    const previousFetch = globalThis.fetch
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) =>
      String(input).endsWith('14') ? new Response('{}', { status: 503 }) : previousFetch(input, init)))
    const select = host.querySelector('select')!
    select.value = backup.id
    select.dispatchEvent(new Event('change'))
    await settle()
    expect(select.value).toBe(primary.id)
    expect(host.querySelectorAll('.order-list li')).toHaveLength(16)
    expect(host.querySelector('[role="alert"]')?.textContent).toContain('HTTP 503')
  })
  it('SDK timeout is visible without surfacing exception URLs', async () => {
    vi.useFakeTimers()
    try {
      maps.load.mockReturnValueOnce(new Promise(() => {}))
      mount(MapPanel, { scenario: primary, selection: null })
      await vi.advanceTimersByTimeAsync(15001)
      await nextTick()
      expect(host.querySelector('[role="alert"]')?.textContent).toContain('地图加载失败')
    } finally { vi.useRealTimers() }
  })
  it('backend failure does not blank the application', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('network-error')))
    mount(App)
    await settle()
    expect(host.querySelector('[role="alert"]')?.textContent).toContain('无法加载场景目录')
    expect(host.querySelector('h1')?.textContent).toContain('GeoPilot')
    expect(host.textContent).toContain('重试连接')
  })
})
