<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'
import { command } from '../dispatch'
import type {
  Adopted, BoardRender, Bundle, Candidate, IsochroneResult, LocationCandidate,
  OrderUpdatePayload, ParseEventResult, SpatialMode,
} from '../dispatch'
import type { Location, Scenario, Skill } from '../types'

const props = defineProps<{ scenario: Scenario; pickingMode?: boolean }>()
const emit = defineEmits<{
  render: [view: BoardRender]
  'toggle-pick': []
  'preview-point': [point: Location | null]
  isochrone: [result: IsochroneResult | null]
}>()

// One local ephemeral session per mounted scenario; reload starts a fresh demonstration.
const fixture = JSON.parse(JSON.stringify(props.scenario)) as Scenario
const sessionId = `S_${crypto.randomUUID().replaceAll('-', '')}`
const version = ref(fixture.initial_schedule.version)
const effective = ref(Math.max(600, fixture.simulation_time))
const mode = ref<SpatialMode>('SIMULATED')
const preset = ref('emergency')
const taskName = ref('珠江新城突发配电抢修')
const address = ref('天河区 · 珠江新城花城大道附近')
const longitude = ref(113.327)
const latitude = ref(23.116)
const skill = ref<Skill>('LV')
const sla = ref(60)
const service = ref(20)
const teamId = ref('T4')
const budget = ref(2)

// D5 Natural Language + AMap MCP parsing state
const nlText = ref('')
const parsing = ref(false)
const parseResult = ref<ParseEventResult | null>(null)
const parseError = ref('')

// D6 Amap Qianyu Isochrone state (non-blocking, independent of solver)
const isoOrigin = ref<string>(fixture.teams[0]?.id ?? 'T1')
const isoMinutes = ref<number>(15)
const isoBusy = ref(false)
const isoResult = ref<IsochroneResult | null>(null)
const isoError = ref('')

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
  if (value === 'emergency') {
    skill.value = 'LV'
    sla.value = 60
    service.value = 20
  }
}

function scenarioView(
  orders: Scenario['orders'],
  routes: Scenario['initial_schedule']['team_routes'],
  unassigned: string[],
  time: number,
): Scenario {
  return {
    ...fixture,
    orders,
    simulation_time: time,
    initial_schedule: {
      ...fixture.initial_schedule,
      id: `${fixture.id}_v${version.value}`,
      version: version.value,
      team_routes: routes,
      unassigned_order_ids: unassigned,
    },
  }
}

function select(candidate: Candidate) {
  if (!bundle.value) return
  selected.value = candidate
  confirming.value = false
  const routes = candidate.feasible ? candidate.full_routes : Object.fromEntries(fixture.teams.map(t => [t.id, []]))
  emit('render', {
    scenario: scenarioView(bundle.value.orders, routes, candidate.unassigned_orders, bundle.value.effective_time),
    segments: candidate.segments,
    frozen: frozen.value,
    changes: candidate.changes,
    mode: bundle.value.spatial_mode,
    failed: !candidate.feasible,
  })
}

function showError(err: unknown) {
  const message = err instanceof Error ? err.message : ''
  error.value = /^(VERSION_CONFLICT|IDEMPOTENCY_CONFLICT|AMAP_|TIME_|CANDIDATE_|EVENT_ALREADY_ACTIVE|ORDER_|INVALID_ORDER_UPDATE|操作失败)/.test(message)
    ? message : '服务请求未完成或超时；未改写正式排程，可用相同参数重试。'
}

async function runSimulation(event: Record<string, unknown>) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  confirming.value = false
  const body = {
    session_id: sessionId,
    effective_time: Math.round(effective.value),
    spatial_mode: mode.value,
    time_budget_seconds: budget.value,
    base_schedule_version: version.value,
    event,
  }
  const signature = JSON.stringify(body)
  if (!retry || retry.signature !== signature || adopted.value) {
    retry = { signature, eventId: `EV_${crypto.randomUUID().replaceAll('-', '')}` }
  }
  try {
    const result = await command<Bundle>(fixture.id, 'simulate', { ...body, event_id: retry.eventId })
    if (disposed) return
    bundle.value = result
    adopted.value = false
    emit('preview-point', null)
    select(result.candidates.find(c => c.feasible) ?? result.candidates[0]!)
  } catch (err) {
    if (!disposed) showError(err)
  } finally {
    if (!disposed) busy.value = false
  }
}

async function simulate() {
  const event = preset.value === 'emergency'
    ? {
      kind: 'EMERGENCY_INSERT',
      location: { longitude: longitude.value, latitude: latitude.value, coordinate_system: 'GCJ-02' },
      required_skills: [skill.value],
      sla_seconds: Math.round(sla.value * 60),
      service_seconds: Math.round(service.value * 60),
      name: taskName.value.trim() || '突发抢修工单',
      address: address.value.trim() || '广州突发抢修现场',
    }
    : { kind: 'TEAM_UNAVAILABLE', team_id: teamId.value }
  await runSimulation(event)
}

async function parseNaturalEvent() {
  if (parsing.value || busy.value || !nlText.value.trim()) return
  parsing.value = true
  parseError.value = ''
  parseResult.value = null
  try {
    const res = await command<ParseEventResult>(fixture.id, 'parse-event', {
      text: nlText.value.trim(),
      effective_time: Math.round(effective.value),
    })
    if (disposed) return
    parseResult.value = res
    if (res.draft?.kind === 'TEAM_UNAVAILABLE') {
      preset.value = 'unavailable'
      if (res.draft.team_id) teamId.value = res.draft.team_id
      emit('preview-point', null)
    } else if (res.draft?.kind === 'EMERGENCY_INSERT') {
      preset.value = 'emergency'
      if (res.draft.name) taskName.value = res.draft.name
      if (res.draft.address) address.value = res.draft.address
      if (res.draft.required_skills?.length) skill.value = res.draft.required_skills[0]!
      if (res.draft.sla_minutes) sla.value = res.draft.sla_minutes
      if (res.draft.service_minutes) service.value = res.draft.service_minutes
      if (res.draft.location) {
        longitude.value = res.draft.location.longitude
        latitude.value = res.draft.location.latitude
        emit('preview-point', res.draft.location)
      }
    }
  } catch (err) {
    if (!disposed) {
      const msg = err instanceof Error ? err.message : ''
      parseError.value = /^(LLM_|MCP_|RATE_LIMITED|DEMO_TOKEN_|操作失败)/.test(msg)
        ? msg
        : '自然语言解析暂不可用，请直接使用下方结构化表单或地图选点。'
    }
  } finally {
    if (!disposed) parsing.value = false
  }
}

function chooseLocationCandidate(candidate: LocationCandidate) {
  longitude.value = candidate.longitude
  latitude.value = candidate.latitude
  address.value = candidate.address
  taskName.value = `${candidate.name}紧急抢修`
  emit('preview-point', {
    longitude: candidate.longitude,
    latitude: candidate.latitude,
    coordinate_system: 'GCJ-02',
  })
}

function setPickedLocation(loc: Location) {
  preset.value = 'emergency'
  longitude.value = loc.longitude
  latitude.value = loc.latitude
  address.value = `地图拾取位置 (${loc.longitude.toFixed(4)}, ${loc.latitude.toFixed(4)})`
  emit('preview-point', loc)
}

async function triggerTeamUnavailable(tid: string) {
  preset.value = 'unavailable'
  teamId.value = tid
  emit('preview-point', null)
  await runSimulation({ kind: 'TEAM_UNAVAILABLE', team_id: tid })
}

async function triggerOrderUpdate(payload: OrderUpdatePayload) {
  emit('preview-point', null)
  await runSimulation({
    kind: 'ORDER_UPDATE',
    order_id: payload.order_id,
    locked: payload.locked,
    locked_team_id: payload.locked ? payload.locked_team_id : null,
    latest_arrival: payload.latest_arrival,
    service_seconds: payload.service_seconds,
  })
}

async function adopt() {
  if (!bundle.value || !selected.value?.feasible || busy.value || adopted.value) return
  busy.value = true
  error.value = ''
  try {
    const result = await command<Adopted>(fixture.id, 'adopt', {
      session_id: sessionId,
      event_id: bundle.value.event_id,
      candidate_id: selected.value.candidate_id,
      base_schedule_version: bundle.value.base_schedule_version,
      confirmed: true,
    })
    if (disposed) return
    active.value = result
    version.value = result.schedule_version
    adopted.value = true
    confirming.value = false
    effective.value = result.effective_time
    emit('render', {
      scenario: scenarioView(result.orders, result.team_routes, result.unassigned_order_ids, result.effective_time),
      segments: result.segments,
      frozen: frozen.value,
      changes: selected.value.changes,
      mode: bundle.value.spatial_mode,
      failed: false,
    })
  } catch (err) {
    if (!disposed) showError(err)
  } finally {
    if (!disposed) busy.value = false
  }
}

async function reset() {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    const result = await command<Adopted>(fixture.id, 'reset', { session_id: sessionId })
    if (disposed) return
    active.value = result
    version.value = result.schedule_version
    effective.value = 600
    bundle.value = null
    selected.value = null
    adopted.value = false
    confirming.value = false
    parseResult.value = null
    parseError.value = ''
    retry = null
    emit('preview-point', null)
    isoResult.value = null
    isoError.value = ''
    emit('isochrone', null)
    emit('render', {
      scenario: scenarioView(result.orders, result.team_routes, result.unassigned_order_ids, 0),
      frozen: [],
      changes: [],
      mode: 'SIMULATED',
      failed: false,
    })
  } catch (err) {
    if (!disposed) showError(err)
  } finally {
    if (!disposed) busy.value = false
  }
}

async function queryIsochrone() {
  if (isoBusy.value) return
  isoBusy.value = true
  isoError.value = ''
  try {
    let originLabel = '突发抢修现场'
    let loc: Location = { longitude: longitude.value, latitude: latitude.value, coordinate_system: 'GCJ-02' }
    if (isoOrigin.value !== 'EMERGENCY') {
      const team = fixture.teams.find(t => t.id === isoOrigin.value)
      if (team) {
        originLabel = `${team.name}驻点`
        loc = team.location
      }
    } else if (address.value.trim()) {
      originLabel = address.value.trim().slice(0, 60)
    }
    const targetPoint: Location = { longitude: longitude.value, latitude: latitude.value, coordinate_system: 'GCJ-02' }
    const res = await command<IsochroneResult>(fixture.id, 'isochrone', {
      session_id: sessionId,
      origin_label: originLabel,
      location: loc,
      travel_time_minutes: isoMinutes.value,
      transport_mode_code: 5,
      smooth: true,
      exclude_water: true,
      target_point: isoOrigin.value === 'EMERGENCY' ? null : targetPoint,
    })
    if (disposed) return
    isoResult.value = res
    emit('isochrone', res)
  } catch (err) {
    if (!disposed) {
      const msg = err instanceof Error ? err.message : ''
      isoError.value = /^(QIANYU_|操作失败)/.test(msg)
        ? msg
        : '高德千舆等时圈查询暂不可用，不影响上方主排程推演。'
    }
  } finally {
    if (!disposed) isoBusy.value = false
  }
}

function clearIsochrone() {
  isoResult.value = null
  isoError.value = ''
  emit('isochrone', null)
}

defineExpose({ setPickedLocation, triggerTeamUnavailable, triggerOrderUpdate })
</script>

<template>
  <div class="tab-pane dispatch-pane dispatch-flow" :aria-busy="busy || parsing">
    <!-- D5 Natural Language + AMap Official MCP Grounding -->
    <section class="dispatch-block ai-block">
      <div class="block-head">
        <h3>自然语言事件</h3>
        <span class="stage-tag">LLM · 高德 MCP</span>
      </div>
      <textarea
        v-model="nlText"
        aria-label="自然语言突发事件"
        :disabled="parsing || busy"
        placeholder="例如：珠江新城花城汇南区配电房跳闸，35 分钟内需高压组抢修…"
      ></textarea>
      <div class="nl-samples">
        <button
          type="button"
          class="sample-chip"
          :disabled="parsing || busy"
          @click="nlText = '珠江新城花城汇南区配电房突发跳闸，35分钟内必须到达，需要高压技能，预计抢修20分钟'"
        >
          花城汇高压跳闸
        </button>
        <button
          type="button"
          class="sample-chip"
          :disabled="parsing || busy"
          @click="nlText = '天河一班抢修车辆突发故障，当前任务完成后暂时不可用'"
        >
          天河一班故障
        </button>
      </div>
      <button
        type="button"
        class="glass-btn glass-btn-block"
        :disabled="parsing || busy || !nlText.trim()"
        @click="parseNaturalEvent"
      >
        {{ parsing ? '正在调用 AI 与高德 MCP 解析…' : 'AI 解析事件' }}
      </button>
      <p v-if="parseError" class="dispatch-error" role="alert">{{ parseError }}</p>
      <div v-if="parseResult" class="parse-result" aria-live="polite">
        <div class="parse-summary">
          <strong>{{ parseResult.status === 'READY_TO_CONFIRM' ? '已解析待确认' : '需补充确认' }}</strong>
          <span>{{ parseResult.summary }}</span>
        </div>
        <p v-if="parseResult.provenance?.llm_fabricated_coords_blocked" class="parse-guard">
          已阻断模型坐标，仅采信高德 MCP 空间定位
        </p>
        <ul v-if="parseResult.questions.length" class="parse-questions">
          <li v-for="(q, i) in parseResult.questions" :key="i">{{ q }}</li>
        </ul>
        <div v-if="parseResult.location_candidates.length > 1" class="candidate-places">
          <button
            v-for="place in parseResult.location_candidates"
            :key="`${place.longitude},${place.latitude}`"
            type="button"
            class="place-option"
            :class="{ active: longitude === place.longitude && latitude === place.latitude }"
            @click="chooseLocationCandidate(place)"
          >
            <strong>{{ place.name }}</strong>
            <small>{{ place.address }}</small>
          </button>
        </div>
      </div>
    </section>

    <!-- Structured Dispatch Form + Map Picking -->
    <section class="dispatch-block">
      <div class="block-head">
        <h3>突发事件推演</h3>
        <span class="glass-pill version-chip">正式 v{{ version }}</span>
      </div>
      <div class="dispatch-presets">
        <button
          v-for="[id, title] in [['emergency', '紧急插单'], ['locked', '锁定预约冲突'], ['unavailable', '班组不可用']]"
          :key="id"
          type="button"
          class="glass-btn"
          :class="{ 'glass-btn-primary': preset === id }"
          :disabled="busy"
          @click="choosePreset(id!)"
        >
          {{ title }}
        </button>
      </div>
      <p v-if="preset === 'locked'">预置天河一班承诺结束后不可用，锁定预约不可换组；初始场景应返回无解。</p>
      <form class="dispatch-form" @submit.prevent="simulate">
        <label>事件时刻（08:00 起秒）
          <input v-model.number="effective" aria-label="事件时刻" type="number" :min="active?.effective_time ?? 0" max="28800" step="1" required :disabled="busy">
        </label>
        <template v-if="preset === 'emergency'">
          <div class="pick-row">
            <label class="pick-addr">故障地点说明
              <input v-model="address" aria-label="故障地点说明" type="text" placeholder="可点右侧按钮直接在地图选点" :disabled="busy">
            </label>
            <button
              type="button"
              class="glass-btn pick-btn"
              :class="{ 'glass-btn-primary': pickingMode }"
              :disabled="busy"
              @click="emit('toggle-pick')"
            >
              {{ pickingMode ? '退出选点' : '地图选点' }}
            </button>
          </div>
          <div class="dispatch-pair">
            <label>GCJ-02 经度
              <input v-model.number="longitude" aria-label="紧急点经度" type="number" min="112.8" max="114" step="0.000001" required :disabled="busy">
            </label>
            <label>纬度
              <input v-model.number="latitude" aria-label="紧急点纬度" type="number" min="22.5" max="24" step="0.000001" required :disabled="busy">
            </label>
          </div>
          <div class="dispatch-pair">
            <label>技能
              <select v-model="skill" aria-label="紧急技能" :disabled="busy">
                <option value="HV">HV 高压</option>
                <option value="LV">LV 低压</option>
                <option value="METER">METER 表计</option>
              </select>
            </label>
            <label>SLA（分钟）
              <input v-model.number="sla" aria-label="紧急SLA" type="number" min="1" max="240" required :disabled="busy">
            </label>
          </div>
          <label>服务时长（分钟）
            <input v-model.number="service" aria-label="服务时长" type="number" min="1" max="240" required :disabled="busy">
          </label>
        </template>
        <label v-else>不可用班组
          <select v-model="teamId" aria-label="不可用班组" :disabled="busy">
            <option v-for="team in fixture.teams" :key="team.id" :value="team.id">{{ team.id }} · {{ team.name }}</option>
          </select>
        </label>
        <div class="dispatch-pair">
          <label>空间成本
            <select v-model="mode" aria-label="空间模式" :disabled="busy">
              <option value="SIMULATED">合成路网</option>
              <option value="AMAP_LIVE">高德实时路网</option>
            </select>
          </label>
          <label>每策略预算
            <select v-model.number="budget" aria-label="求解预算" :disabled="busy">
              <option :value="1">1 秒</option>
              <option :value="2">2 秒</option>
              <option :value="3">3 秒</option>
              <option :value="5">5 秒</option>
            </select>
          </label>
        </div>
        <p>{{ mode === 'AMAP_LIVE' ? '实时路网按 Key 串行限速，含路径几何约需数秒；失败不自动降级。' : '当前使用合成耗时，地图以示意虚线预览。' }}</p>
        <button class="glass-btn glass-btn-primary glass-btn-block" type="submit" :disabled="busy">
          {{ busy ? '正在求解三策略…' : '确认事件并推演' }}
        </button>
      </form>
      <p v-if="error" class="dispatch-error" role="alert">{{ error }}</p>
    </section>

    <!-- Three-Strategy Comparison Cards -->
    <section v-if="bundle" class="dispatch-block" aria-label="三策略候选">
      <div class="block-head">
        <h3>三策略对比</h3>
        <span class="stage-tag">基于 v{{ bundle.base_schedule_version }}</span>
      </div>
      <p>仅预览，不自动采用。已执行/当前承诺 {{ frozen.length }} 单保持冻结。</p>
      <button
        v-for="candidate in bundle.candidates"
        :key="candidate.candidate_id"
        type="button"
        class="glass-card candidate-card"
        :class="{ 'candidate-selected': selected?.candidate_id === candidate.candidate_id }"
        :disabled="busy || adopted"
        :aria-pressed="selected?.candidate_id === candidate.candidate_id"
        :data-testid="`strategy-${candidate.strategy}`"
        @click="select(candidate)"
      >
        <div class="block-head">
          <strong>{{ labels[candidate.strategy] }}</strong>
          <span>{{ candidate.solver_status }}</span>
        </div>
        <small>求解 {{ candidate.solve_time_ms }} ms · {{ candidate.feasible && candidate.validation_passed && candidate.composed_validation_passed ? '独立校验 / 拼接 PASS' : '无可采用方案' }}</small>
        <dl v-if="candidate.metrics" class="candidate-metrics tabular">
          <dt>紧急响应</dt>
          <dd>{{ Object.values(candidate.metrics.emergency_response_min).join(' / ') || '不适用' }}{{ Object.keys(candidate.metrics.emergency_response_min).length ? ' 分钟' : '' }}</dd>
          <dt>剩余行驶</dt>
          <dd>{{ candidate.metrics.total_travel_min }} 分钟</dd>
          <dt>全程（含冻结）</dt>
          <dd>{{ Math.round(candidate.metrics.full_total_travel_seconds / 6) / 10 }} 分钟</dd>
          <dt>扰动 / 换组</dt>
          <dd>{{ Math.round(candidate.metrics.disruption_rate * 100) }}% / {{ candidate.metrics.team_changed_count }} 单</dd>
          <dt>迟到 / 未分配</dt>
          <dd>{{ candidate.metrics.normal_late_count }} / {{ candidate.metrics.unassigned_count }} 单</dd>
        </dl>
        <p v-else>{{ [...candidate.infeasibility_reasons, ...candidate.violations].join('；') }}</p>
      </button>
      <p v-if="adopted" role="status">已人工采用，正式排程 v{{ version }}；可推进事件时刻继续推演。</p>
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
      <div class="block-head" style="margin-top: 12px;">
        <h3>千舆等时圈</h3>
        <span class="stage-tag">按需 · 非阻塞</span>
      </div>
      <div class="dispatch-pair iso-controls">
        <label>分析起点
          <select v-model="isoOrigin" aria-label="等时圈起点" :disabled="isoBusy">
            <option v-for="team in fixture.teams" :key="team.id" :value="team.id">
              {{ team.id }} {{ team.name }}
            </option>
            <option value="EMERGENCY">当前突发点位</option>
          </select>
        </label>
        <label>驾车时长
          <select v-model.number="isoMinutes" aria-label="等时圈时长" :disabled="isoBusy">
            <option :value="10">10 分钟</option>
            <option :value="15">15 分钟</option>
            <option :value="20">20 分钟</option>
            <option :value="30">30 分钟</option>
          </select>
        </label>
      </div>
      <div class="iso-actions">
        <button
          type="button"
          class="glass-btn glass-btn-block"
          :disabled="isoBusy"
          @click="queryIsochrone"
        >
          {{ isoBusy ? '正在向高德千舆轮询可达范围…' : '按需查询等时圈（250积分/新查）' }}
        </button>
        <button
          v-if="isoResult"
          type="button"
          class="glass-btn iso-clear-btn"
          :disabled="isoBusy"
          @click="clearIsochrone"
        >
          清除图层
        </button>
      </div>
      <p v-if="isoError" class="dispatch-error" role="alert">{{ isoError }}</p>
      <div v-if="isoResult" class="parse-result iso-result" aria-live="polite">
        <div class="iso-head">
          <strong>{{ isoResult.origin_label }} · {{ isoResult.travel_time_minutes }} 分钟{{ isoResult.transport_mode_label }}</strong>
          <span class="iso-badge" :class="{ cached: isoResult.cached }">
            {{ isoResult.cached ? '0 积分复用' : '250 积分新算' }}
          </span>
        </div>
        <p class="iso-stats tabular">
          覆盖工单 {{ isoResult.covered_order_ids.length }}/{{ isoResult.total_order_count }} 单
          <template v-if="isoResult.target_inside !== null">
            · 突发点<strong :class="isoResult.target_inside ? 'iso-in' : 'iso-out'">{{ isoResult.target_inside ? '在可达圈内' : '在可达圈外' }}</strong>
          </template>
        </p>
        <p class="iso-meta tabular">
          {{ isoResult.vertex_count }} 顶点 · 剔除水域 · {{ isoResult.queried_at }}
        </p>
        <p class="iso-disclaimer">{{ isoResult.disclaimer }}</p>
      </div>
    </section>
  </div>
</template>

<style scoped>
.version-chip {
  padding: 2px 9px;
  font-size: 10.5px;
  font-weight: 600;
  color: var(--brand);
}
.nl-samples {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 8px;
}
.sample-chip {
  border: 1px solid var(--glass-border-strong);
  background: rgba(255, 255, 255, 0.72);
  color: var(--ink-secondary);
  border-radius: 999px;
  padding: 3px 9px;
  font-size: 10.5px;
  transition: background var(--dur-fast) ease, color var(--dur-fast) ease, border-color var(--dur-fast) ease;
}
.sample-chip:hover:not(:disabled) {
  background: #ffffff;
  color: var(--brand);
  border-color: var(--brand-ring);
}
.parse-result {
  margin-top: 10px;
  padding: 9px 10px;
  border-radius: 12px;
  background: rgba(255, 255, 255, 0.72);
  border: 1px solid var(--glass-border);
  font-size: 11px;
}
.parse-summary {
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.parse-summary strong {
  color: var(--brand);
  font-size: 11px;
}
.parse-questions {
  margin: 6px 0 0;
  padding-left: 16px;
  color: var(--lock-ink);
  line-height: 1.5;
}
.candidate-places {
  display: grid;
  gap: 5px;
  margin-top: 8px;
}
.place-option {
  text-align: left;
  padding: 7px 9px;
  border-radius: 9px;
  border: 1px solid var(--glass-border);
  background: rgba(255, 255, 255, 0.8);
  display: flex;
  flex-direction: column;
  gap: 1px;
}
.place-option.active,
.place-option:hover {
  border-color: var(--brand);
  background: var(--brand-soft);
}
.place-option strong {
  font-size: 11.5px;
  color: var(--ink-primary);
}
.place-option small {
  font-size: 10px;
  color: var(--ink-tertiary);
}
.parse-guard {
  margin: 0;
  font-size: 10.5px;
  color: var(--brand);
  font-weight: 500;
}
.pick-row {
  display: grid;
  grid-template-columns: 1fr auto;
  gap: 6px;
  align-items: end;
}
.pick-btn {
  height: 32px;
  padding: 0 10px;
  font-size: 11.5px;
  white-space: nowrap;
}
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
.iso-controls {
  margin-bottom: 8px;
}
.iso-controls label {
  display: grid;
  gap: 4px;
  font-size: 11px;
  font-weight: 500;
  color: var(--ink-secondary);
}
.iso-controls select {
  min-width: 0;
  width: 100%;
  height: 30px;
  box-sizing: border-box;
  border: 1px solid var(--glass-border-strong);
  border-radius: 9px;
  padding: 0 8px;
  background: rgba(255, 255, 255, 0.78);
  color: var(--ink-primary);
  font: inherit;
  font-size: 11.5px;
}
.iso-actions {
  display: flex;
  gap: 6px;
}
.iso-clear-btn {
  white-space: nowrap;
  padding: 0 10px;
}
.iso-result {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.iso-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}
.iso-head strong {
  color: var(--ink-primary);
  font-size: 11.5px;
}
.iso-badge {
  font-size: 10px;
  font-weight: 600;
  padding: 1px 7px;
  border-radius: 999px;
  color: var(--brand);
  background: var(--brand-soft);
  white-space: nowrap;
}
.iso-badge.cached {
  color: #15803d;
  background: rgba(22, 163, 74, 0.12);
}
.iso-stats {
  margin: 0;
  font-size: 11px;
  color: var(--ink-primary);
}
.iso-in {
  color: #15803d;
  margin-left: 2px;
}
.iso-out {
  color: #dc2626;
  margin-left: 2px;
}
.iso-meta {
  margin: 0;
  font-size: 10px;
  color: var(--ink-tertiary);
}
.iso-disclaimer {
  margin: 2px 0 0;
  font-size: 10px;
  line-height: 1.45;
  color: var(--ink-tertiary);
}
</style>
