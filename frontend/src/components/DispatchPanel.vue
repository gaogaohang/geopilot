<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'
import { command } from '../dispatch'
import type { Adopted, BoardRender, Bundle, Candidate, SpatialMode } from '../dispatch'
import type { Scenario, Skill } from '../types'

const props = defineProps<{ scenario: Scenario }>()
const emit = defineEmits<{ render: [view: BoardRender] }>()
// One local ephemeral session per mounted scenario; reload starts a fresh demonstration.
const fixture = JSON.parse(JSON.stringify(props.scenario)) as Scenario
const sessionId = `S_${crypto.randomUUID().replaceAll('-', '')}`
const version = ref(fixture.initial_schedule.version)
const effective = ref(Math.max(600, fixture.simulation_time))
const mode = ref<SpatialMode>('SIMULATED')
const preset = ref('emergency')
const longitude = ref(113.327)
const latitude = ref(23.116)
const skill = ref<Skill>('LV')
const sla = ref(60)
const service = ref(20)
const teamId = ref('T4')
const budget = ref(2)
const busy = ref(false)
const error = ref('')
const bundle = ref<Bundle | null>(null)
const selected = ref<Candidate | null>(null)
const adopted = ref(false)
const confirming = ref(false)
const active = ref<Adopted | null>(null)
let disposed = false
let retry: { signature: string; eventId: string } | null = null
onBeforeUnmount(() => { disposed = true })
const labels = { response: '响应优先', stability: '稳定优先', cost: '成本优先' }
const frozen = computed(() => Object.values(bundle.value?.frozen_prefix ?? {}).flat().map(s => s.work_order_id))

function choosePreset(value: string) {
  preset.value = value
  teamId.value = value === 'locked' ? 'T1' : 'T4'
  if (value === 'emergency') { skill.value = 'LV'; sla.value = 60; service.value = 20 }
}
function scenarioView(orders: Scenario['orders'], routes: Scenario['initial_schedule']['team_routes'], unassigned: string[], time: number): Scenario {
  return { ...fixture, orders, simulation_time: time,
    initial_schedule: { ...fixture.initial_schedule, id: `${fixture.id}_v${version.value}`, version: version.value,
      team_routes: routes, unassigned_order_ids: unassigned } }
}
function select(candidate: Candidate) {
  if (!bundle.value) return
  selected.value = candidate
  confirming.value = false
  const routes = candidate.feasible ? candidate.full_routes : Object.fromEntries(fixture.teams.map(t => [t.id, []]))
  emit('render', { scenario: scenarioView(bundle.value.orders, routes, candidate.unassigned_orders, bundle.value.effective_time),
    segments: candidate.segments, frozen: frozen.value, changes: candidate.changes, mode: bundle.value.spatial_mode, failed: !candidate.feasible })
}
function showError(err: unknown) {
  const message = err instanceof Error ? err.message : ''
  error.value = /^(VERSION_CONFLICT|IDEMPOTENCY_CONFLICT|AMAP_|TIME_|CANDIDATE_|EVENT_ALREADY_ACTIVE|操作失败)/.test(message)
    ? message : '服务请求未完成或超时；未改写正式排程，可用相同参数重试。'
}
async function simulate() {
  if (busy.value) return
  busy.value = true; error.value = ''; confirming.value = false
  const event = preset.value === 'emergency'
    ? { kind: 'EMERGENCY_INSERT', location: { longitude: longitude.value, latitude: latitude.value, coordinate_system: 'GCJ-02' },
      required_skills: [skill.value], sla_seconds: Math.round(sla.value * 60), service_seconds: Math.round(service.value * 60) }
    : { kind: 'TEAM_UNAVAILABLE', team_id: teamId.value }
  const body = { session_id: sessionId, effective_time: Math.round(effective.value), spatial_mode: mode.value,
    time_budget_seconds: budget.value, base_schedule_version: version.value, event }
  const signature = JSON.stringify(body)
  if (!retry || retry.signature !== signature || adopted.value) retry = { signature, eventId: `EV_${crypto.randomUUID().replaceAll('-', '')}` }
  try {
    const result = await command<Bundle>(fixture.id, 'simulate', { ...body, event_id: retry.eventId })
    if (disposed) return
    bundle.value = result; adopted.value = false
    select(result.candidates.find(c => c.feasible) ?? result.candidates[0]!)
  } catch (err) { if (!disposed) showError(err) }
  finally { if (!disposed) busy.value = false }
}
async function adopt() {
  if (!bundle.value || !selected.value?.feasible || busy.value || adopted.value) return
  busy.value = true; error.value = ''
  try {
    const result = await command<Adopted>(fixture.id, 'adopt', { session_id: sessionId, event_id: bundle.value.event_id,
      candidate_id: selected.value.candidate_id, base_schedule_version: bundle.value.base_schedule_version, confirmed: true })
    if (disposed) return
    active.value = result; version.value = result.schedule_version; adopted.value = true; confirming.value = false
    effective.value = result.effective_time
    emit('render', { scenario: scenarioView(result.orders, result.team_routes, result.unassigned_order_ids, result.effective_time),
      segments: result.segments, frozen: frozen.value, changes: selected.value.changes, mode: bundle.value.spatial_mode, failed: false })
  } catch (err) { if (!disposed) showError(err) }
  finally { if (!disposed) busy.value = false }
}
async function reset() {
  if (busy.value) return
  busy.value = true; error.value = ''
  try {
    const result = await command<Adopted>(fixture.id, 'reset', { session_id: sessionId })
    if (disposed) return
    active.value = result; version.value = result.schedule_version; effective.value = 600
    bundle.value = null; selected.value = null; adopted.value = false; confirming.value = false; retry = null
    emit('render', { scenario: scenarioView(result.orders, result.team_routes, result.unassigned_order_ids, 0),
      frozen: [], changes: [], mode: 'SIMULATED', failed: false })
  } catch (err) { if (!disposed) showError(err) }
  finally { if (!disposed) busy.value = false }
}
</script>

<template>
  <div class="tab-pane dispatch-pane dispatch-flow" :aria-busy="busy">
    <section class="dispatch-block">
      <div class="block-head"><h3>突发事件推演</h3><span class="glass-pill">正式 v{{ version }}</span></div>
      <div class="dispatch-presets">
        <button v-for="[id, title] in [['emergency', '紧急插单'], ['locked', '锁定预约冲突'], ['unavailable', '班组不可用']]" :key="id"
          class="glass-btn" :class="{ 'glass-btn-primary': preset === id }" :disabled="busy" @click="choosePreset(id!)">{{ title }}</button>
      </div>
      <p v-if="preset === 'locked'">预置 T1 承诺结束后不可用，未来锁定预约不能换组；初始场景应返回无解。</p>
      <form class="dispatch-form" @submit.prevent="simulate">
        <label>事件时刻（08:00 起秒）<input v-model.number="effective" aria-label="事件时刻" type="number" :min="active?.effective_time ?? 0" max="28800" step="1" required :disabled="busy"></label>
        <template v-if="preset === 'emergency'">
          <div class="dispatch-pair">
            <label>GCJ-02 经度<input v-model.number="longitude" aria-label="紧急点经度" type="number" min="112.8" max="114" step="0.000001" required :disabled="busy"></label>
            <label>纬度<input v-model.number="latitude" aria-label="紧急点纬度" type="number" min="22.5" max="24" step="0.000001" required :disabled="busy"></label>
          </div>
          <div class="dispatch-pair">
            <label>技能<select v-model="skill" aria-label="紧急技能" :disabled="busy"><option>HV</option><option>LV</option><option>METER</option></select></label>
            <label>SLA（分钟）<input v-model.number="sla" aria-label="紧急SLA" type="number" min="1" max="240" required :disabled="busy"></label>
          </div>
          <label>服务时长（分钟）<input v-model.number="service" aria-label="服务时长" type="number" min="1" max="240" required :disabled="busy"></label>
        </template>
        <label v-else>不可用班组<select v-model="teamId" aria-label="不可用班组" :disabled="busy"><option v-for="team in fixture.teams" :key="team.id">{{ team.id }}</option></select></label>
        <div class="dispatch-pair">
          <label>空间成本<select v-model="mode" aria-label="空间模式" :disabled="busy"><option value="SIMULATED">模拟路网</option><option value="AMAP_LIVE">高德实时路网</option></select></label>
          <label>每策略预算<select v-model.number="budget" aria-label="求解预算" :disabled="busy"><option :value="1">1 秒</option><option :value="2">2 秒</option><option :value="3">3 秒</option><option :value="5">5 秒</option></select></label>
        </div>
        <p>业务数据始终为自建模拟。{{ mode === 'AMAP_LIVE' ? '真实路网按 Key 串行限速，含几何查询可能需数十秒；失败不自动降级。' : '当前成本为合成值，地图保持示意虚线。' }}</p>
        <button class="glass-btn glass-btn-primary glass-btn-block" type="submit" :disabled="busy">{{ busy ? '处理中，请稍候…' : '确认事件并推演' }}</button>
      </form>
      <p v-if="error" class="dispatch-error" role="alert">{{ error }}</p>
      <textarea disabled aria-label="自然语言事件（D5待接入）" placeholder="DeepSeek 自然语言抽取将在 D5 接入"></textarea>
    </section>
    <section v-if="bundle" class="dispatch-block" aria-label="三策略候选">
      <div class="block-head"><h3>三策略对比</h3><span class="stage-tag">基于 v{{ bundle.base_schedule_version }}</span></div>
      <p>仅预览，不会自动采用。指标为剩余后缀；已执行/当前承诺 {{ frozen.length }} 单保持不变。</p>
      <button v-for="candidate in bundle.candidates" :key="candidate.candidate_id" type="button" class="glass-card candidate-card"
        :class="{ 'candidate-selected': selected?.candidate_id === candidate.candidate_id }" :disabled="busy || adopted"
        :aria-pressed="selected?.candidate_id === candidate.candidate_id" :data-testid="`strategy-${candidate.strategy}`" @click="select(candidate)">
        <div class="block-head"><strong>{{ labels[candidate.strategy] }}</strong><span>{{ candidate.solver_status }}</span></div>
        <small>求解 {{ candidate.solve_time_ms }} ms · {{ candidate.feasible && candidate.validation_passed && candidate.composed_validation_passed ? '独立校验 / 拼接 PASS' : '无可采用方案' }}</small>
        <dl v-if="candidate.metrics" class="candidate-metrics tabular">
          <dt>紧急响应</dt><dd>{{ Object.values(candidate.metrics.emergency_response_min).join(' / ') || '不适用' }}{{ Object.keys(candidate.metrics.emergency_response_min).length ? ' 分钟' : '' }}</dd>
          <dt>剩余行驶</dt><dd>{{ candidate.metrics.total_travel_min }} 分钟</dd>
          <dt>全程（含冻结）</dt><dd>{{ Math.round(candidate.metrics.full_total_travel_seconds / 6) / 10 }} 分钟</dd>
          <dt>扰动 / 换组</dt><dd>{{ Math.round(candidate.metrics.disruption_rate * 100) }}% / {{ candidate.metrics.team_changed_count }} 单</dd>
          <dt>迟到 / 未分配</dt><dd>{{ candidate.metrics.normal_late_count }} / {{ candidate.metrics.unassigned_count }} 单</dd>
        </dl>
        <p v-else>{{ [...candidate.infeasibility_reasons, ...candidate.violations].join('；') }}</p>
      </button>
      <p v-if="adopted" role="status">已人工采用，正式排程 v{{ version }}；可推进事件时刻后继续推演。</p>
      <button v-else class="glass-btn glass-btn-primary glass-btn-block" :disabled="busy || !selected?.feasible" @click="confirming = true">人工确认采用</button>
      <div v-if="confirming" class="glass-card adopt-confirm">
        <p>确认以 {{ selected ? labels[selected.strategy] : '' }}替换 v{{ bundle.base_schedule_version }} 的未来后缀？冻结承诺不变。</p>
        <div class="adopt-actions">
          <button class="glass-btn glass-btn-primary" :disabled="busy" @click="adopt">确认采用此方案</button>
          <button class="glass-btn" :disabled="busy" @click="confirming = false">取消</button>
        </div>
      </div>
    </section>
    <section class="dispatch-block">
      <button class="glass-btn glass-btn-block" :disabled="busy" @click="reset">重置场景</button>
      <p>重置恢复原始模拟排程，版本继续递增；会话仅存于当前服务内存。</p>
      <div class="block-head"><h3>千舆等时圈</h3><span class="stage-tag">D5 待接入</span></div>
      <button class="glass-btn glass-btn-block" disabled>按需查询等时圈 · 待接入</button>
    </section>
  </div>
</template>

<style scoped>
.dispatch-presets {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 5px;
  margin-bottom: 10px;
}
.dispatch-presets .glass-btn {
  height: 30px;
  padding: 0 6px;
  font-size: 11px;
  white-space: nowrap;
}
.dispatch-pair {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 8px;
}
.dispatch-form {
  display: grid;
  gap: 9px;
}
.dispatch-form label {
  display: grid;
  gap: 4px;
  font-size: 11px;
  font-weight: 500;
  color: var(--ink-secondary);
}
.dispatch-form input,
.dispatch-form select {
  min-width: 0;
  width: 100%;
  height: 32px;
  box-sizing: border-box;
  border: 1px solid var(--glass-border-strong);
  border-radius: 9px;
  padding: 0 9px;
  background: rgba(255, 255, 255, 0.78);
  color: var(--ink-primary);
  font: inherit;
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  transition: border-color var(--dur-fast) ease, box-shadow var(--dur-fast) ease, background var(--dur-fast) ease;
}
.dispatch-form input:focus,
.dispatch-form select:focus {
  outline: none;
  background: #ffffff;
  border-color: var(--brand);
  box-shadow: 0 0 0 3px var(--brand-soft);
}
.candidate-card {
  width: 100%;
  display: block;
  padding: 11px 12px;
  margin: 8px 0;
  text-align: left;
  cursor: pointer;
  font: inherit;
  color: var(--ink-primary);
  border-radius: 14px;
  background: rgba(255, 255, 255, 0.72);
  transition:
    transform var(--dur-fast) var(--ease-spring),
    border-color var(--dur-fast) ease,
    box-shadow var(--dur-fast) ease,
    background var(--dur-fast) ease;
}
.candidate-card:hover:not(:disabled) {
  background: rgba(255, 255, 255, 0.94);
  transform: translateY(-1px);
}
.candidate-selected {
  border-color: var(--brand);
  background: rgba(255, 255, 255, 0.96);
  box-shadow: 0 0 0 2px var(--brand-soft-strong), 0 8px 20px rgba(26, 102, 255, 0.10);
}
.candidate-card .block-head span {
  padding: 1.5px 7px;
  border-radius: var(--radius-pill);
  background: var(--glass-recessed);
  font-size: 10px;
  font-weight: 600;
  color: var(--ink-secondary);
}
.candidate-selected .block-head span {
  background: var(--brand-soft);
  color: var(--brand);
}
.candidate-card small {
  display: block;
  font-size: 10.5px;
  color: var(--ink-tertiary);
}
.candidate-metrics {
  display: grid;
  grid-template-columns: 1fr auto;
  font-size: 11px;
  gap: 5px 10px;
  margin: 9px 0 0;
  padding-top: 8px;
  border-top: 1px solid var(--glass-divider);
}
.candidate-metrics dt {
  color: var(--ink-tertiary);
}
.candidate-metrics dd {
  margin: 0;
  font-weight: 600;
  color: var(--ink-primary);
}
.dispatch-error {
  margin-top: 10px;
  padding: 8px 10px;
  border-radius: 10px;
  background: var(--danger-bg);
  border: 1px solid var(--danger-border);
  color: var(--danger-ink);
  font-size: 11px;
  overflow-wrap: anywhere;
}
.adopt-confirm {
  padding: 12px;
  margin-top: 8px;
  border-radius: 14px;
}
.adopt-actions {
  display: grid;
  grid-template-columns: 1fr auto;
  gap: 8px;
}
</style>
