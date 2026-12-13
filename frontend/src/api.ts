import type { MapConfig, Scenario, ScenarioSummary } from './types'

export async function getJson<T>(url: string): Promise<T> {
  const response = await fetch(url, { signal: AbortSignal.timeout(12000), cache: 'no-store' })
  if (!response.ok) throw new Error(`服务请求失败（HTTP ${response.status}）`)
  return response.json() as Promise<T>
}
export const listScenarios = () => getJson<ScenarioSummary[]>('/api/scenarios')
export const getScenario = (id: string) => getJson<Scenario>(`/api/scenarios/${encodeURIComponent(id)}`)
export const getMapConfig = () => getJson<MapConfig>('/api/config/map')

export function formatTime(seconds: number): string {
  const total = 8 * 3600 + seconds
  const day = Math.floor(total / 86400)
  return `${day ? `+${day}天 ` : ''}${String(Math.floor(total / 3600) % 24).padStart(2, '0')}:${String(Math.floor(total / 60) % 60).padStart(2, '0')}`
}

export function safeError(error: unknown, fallback: string): string {
  // Do not surface SDK exception strings: some contain URLs and configuration.
  return error instanceof Error && error.message.startsWith('服务请求失败') ? error.message : fallback
}
