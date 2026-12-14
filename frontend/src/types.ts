export type Skill = 'HV' | 'LV' | 'METER'
export interface Location { longitude: number; latitude: number; coordinate_system: 'GCJ-02' }
export interface Team {
  id: string; name: string; address?: string; skills: Skill[]; start_node: string; location: Location
  available_from: number; available_to: number; current_task_id: string | null; color: string
}
export interface WorkOrder {
  id: string; name: string; address?: string; node: string; location: Location; required_skills: Skill[]
  priority: 'NORMAL' | 'EMERGENCY'; service_seconds: number; earliest_start: number
  latest_arrival: number; status: 'PENDING' | 'COMPLETED' | 'IN_PROGRESS'
  locked: boolean; locked_team_id: string | null
}
export interface Stop {
  work_order_id: string; assigned_team_id: string; arrival_time: number; service_start: number; departure_time: number
  travel_start_time?: number | null; travel_seconds?: number | null; spatial_source?: 'SIMULATED' | 'AMAP_LIVE' | null
}
export interface ScenarioSummary {
  id: string; name: string; team_count: number; order_count: number; data_mode: 'SIMULATED'; geometry_mode: 'SCHEMATIC'
}
export interface Scenario {
  id: string; name: string; description: string; data_mode: 'SIMULATED'; geometry_mode: 'SCHEMATIC'
  coordinate_system: 'GCJ-02'; timezone: 'Asia/Shanghai'; base_date: string; time_origin: '08:00:00'
  simulation_time: number; spatial_source: 'SELF_BUILT_SYNTHETIC_NOT_AMAP'; teams: Team[]; orders: WorkOrder[]
  simulated_travel_seconds: Record<string, Record<string, number>>
  initial_schedule: {
    id: string; version: number; scenario_id: string; generated_at: string; team_routes: Record<string, Stop[]>
    unassigned_order_ids: string[]; spatial_snapshot_id: string; source: 'PROVIDED_SIMULATED_ORIGINAL'; geometry_mode: 'SCHEMATIC'
  }
}
export interface MapConfig {
  js_key: string; api_version: '2.0'; ready: boolean; security_mode: 'SERVER_PROXY'
  security_proxy_path: string; message: string
}
export type Selection = { kind: 'team'; id: string } | { kind: 'order'; id: string }
