import type { Location, Scenario, Skill, Stop, WorkOrder } from './types'

export type SpatialMode = 'SIMULATED' | 'AMAP_LIVE'
export interface Segment { team_id: string; from_node: string; to_node: string; spatial_mode: SpatialMode; frozen: boolean; points: [number, number][] }
export interface Change { order_id: string; old_team: string; new_team?: string | null; old_arrival?: string; new_arrival?: string; delta_min?: number; change?: 'UNASSIGNED' }
export interface Metrics {
  total_travel_min: number; emergency_response_min: Record<string, number>; disruption_rate: number
  team_changed_count: number; unassigned_count: number; normal_late_count: number; full_total_travel_seconds: number
}
export interface Candidate {
  candidate_id: string; strategy: 'response' | 'stability' | 'cost'
  solver_status: 'OPTIMAL' | 'FEASIBLE' | 'INFEASIBLE' | 'UNKNOWN'; feasible: boolean
  solve_time_ms: number; total_time_ms: number; validation_passed: boolean | null; composed_validation_passed: boolean
  metrics: Metrics | null; changes: Change[]; infeasibility_reasons: string[]; violations: string[]
  full_routes: Record<string, Stop[]>; unassigned_orders: string[]; segments: Segment[]
}
export interface Bundle {
  event_id: string; base_schedule_version: number; effective_time: number; spatial_mode: SpatialMode
  orders: WorkOrder[]; frozen_prefix: Record<string, Stop[]>; candidates: Candidate[]; total_time_ms: number
}
export interface Adopted {
  schedule_version: number; effective_time: number; orders: WorkOrder[]; team_routes: Record<string, Stop[]>
  unassigned_order_ids: string[]; segments: Segment[]; unavailable_team_ids: string[]
}
export interface BoardRender {
  scenario: Scenario; segments?: Segment[]; frozen: string[]; changes: Change[]; mode: SpatialMode; failed: boolean
}
export interface LocationCandidate {
  name: string; address: string; longitude: number; latitude: number; coordinate_system: 'GCJ-02'
}
export interface ParseEventResult {
  status: 'READY_TO_CONFIRM' | 'NEEDS_CLARIFICATION'
  event_kind: 'EMERGENCY_INSERT' | 'TEAM_UNAVAILABLE' | 'UNKNOWN'
  summary: string
  draft: {
    kind: 'EMERGENCY_INSERT' | 'TEAM_UNAVAILABLE'
    name?: string
    address?: string
    location?: Location | null
    required_skills?: Skill[]
    sla_minutes?: number | null
    service_minutes?: number | null
    team_id?: string | null
    effective_time?: number
  } | null
  location_candidates: LocationCandidate[]
  missing_fields: string[]
  questions: string[]
  provenance: {
    llm_model: string
    spatial_tool: 'AMAP_MCP' | 'NONE'
    llm_fabricated_coords_blocked: boolean
  }
}
export interface OrderUpdatePayload {
  order_id: string
  locked: boolean
  locked_team_id: string | null
  latest_arrival: number
  service_seconds: number
}
export interface IsochroneResult {
  task_id: string
  task_type: string
  cached: boolean
  credits_note: string
  origin_label: string
  location: Location
  travel_time_minutes: number
  transport_mode_code: number
  transport_mode_label: string
  smooth: boolean
  exclude_water: boolean
  queried_at: string
  execution_time_s: number | null
  elapsed_ms: number
  polygons: [number, number][][]
  ring_count: number
  vertex_count: number
  covered_order_ids: string[]
  total_order_count: number
  target_inside: boolean | null
  disclaimer: string
  source: 'AMAP_QIANYU_ISOCHRONE'
}

export async function command<T>(scenarioId: string, action: string, body: unknown): Promise<T> {
  const controller = new AbortController()
  // Real matrix + three solver budgets + actual-used-edge geometry can take tens of seconds.
  const timeout = setTimeout(() => controller.abort(), 180000)
  try {
    const response = await fetch(`/api/scenarios/${encodeURIComponent(scenarioId)}/${action}`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body), signal: controller.signal,
    })
    if (!response.ok) {
      const error = await response.json().catch(() => null) as { code?: string; message?: string } | null
      // Only known backend codes/messages are user-facing; never render upstream exception URLs.
      const code = error?.code
      const known = ['VERSION_CONFLICT', 'IDEMPOTENCY_CONFLICT', 'AMAP_QUOTA', 'AMAP_NOT_CONFIGURED',
        'AMAP_UNAVAILABLE', 'AMAP_REJECTED', 'AMAP_HTTP', 'AMAP_INVALID_RESPONSE', 'AMAP_MISSING_EDGE',
        'AMAP_GEOMETRY', 'TIME_REWIND', 'TIME_OUTSIDE_SCENARIO', 'CANDIDATE_NOT_FEASIBLE', 'EVENT_ALREADY_ACTIVE',
        'LLM_NOT_CONFIGURED', 'LLM_UNAVAILABLE', 'LLM_INVALID_RESPONSE', 'LLM_QUOTA_PROTECTED',
        'MCP_NOT_CONFIGURED', 'MCP_UNAVAILABLE', 'RATE_LIMITED', 'DEMO_TOKEN_REQUIRED',
        'ORDER_FROZEN', 'ORDER_NOT_FOUND', 'INVALID_ORDER_UPDATE',
        'QIANYU_NOT_CONFIGURED', 'QIANYU_QUOTA', 'QIANYU_TIMEOUT', 'QIANYU_TASK_FAILED', 'QIANYU_UNAVAILABLE', 'QIANYU_INVALID_RESPONSE']
      throw new Error(code && known.includes(code) ? `${code}：${error?.message ?? '操作未完成'}` : `操作失败（HTTP ${response.status}），请检查输入与后端。`)
    }
    return await response.json() as T
  } finally { clearTimeout(timeout) }
}
