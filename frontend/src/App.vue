<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import MapPanel from './components/MapPanel.vue'
import DispatchPanel from './components/DispatchPanel.vue'
import type { BoardRender, Change, Segment, SpatialMode } from './dispatch'
import { formatTime, getScenario, listScenarios, safeError } from './api'
import type { Scenario, ScenarioSummary, Selection, WorkOrder } from './types'

const summaries = ref<ScenarioSummary[]>([])
const scenario = ref<Scenario | null>(null)
const scenarioId = ref('gz_power_4x16')
const selection = ref<Selection | null>(null)
const loading = ref(true)
const error = ref('')
const now = ref(new Date())
const sidebarOpen = ref(true)
const activeTab = ref<'schedule' | 'dispatch'>('schedule')
const segments = ref<Segment[] | undefined>()
const spatialMode = ref<SpatialMode>('SIMULATED')
const frozenIds = ref<string[]>([])
const changes = ref<Change[]>([])
const previewFailed = ref(false)

function renderDispatch(view: BoardRender) {
  scenario.value = view.scenario
  segments.value = view.segments
  spatialMode.value = view.mode
  frozenIds.value = view.frozen
  changes.value = view.changes
  previewFailed.value = view.failed
  selection.value = null
}

let clock: ReturnType<typeof setInterval> | undefined
let requestNumber = 0

const orderById = computed(() => {
  const map = new Map<string, WorkOrder>()
  for (const order of scenario.value?.orders ?? []) {
    map.set(order.id, order)
  }
  return map
})

const selectedOrder = computed(() => (
  selection.value?.kind === 'order' ? orderById.value.get(selection.value.id) ?? null : null
))
const selectedTeam = computed(() => (
  selection.value?.kind === 'team'
    ? scenario.value?.teams.find(t => t.id === selection.value?.id) ?? null
    : null
))
const stops = computed(() => Object.values(scenario.value?.initial_schedule.team_routes ?? {}).flat())
const assignedTeam = (orderId: string) => stops.value.find(stop => stop.work_order_id === orderId)?.assigned_team_id ?? '未分配'
const getOrder = (id: string) => orderById.value.get(id)
const clockLabel = computed(() => now.value.toLocaleTimeString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false }))

async function changeScenario() {
  const sequence = ++requestNumber
  loading.value = true
  error.value = ''
  try {
    const loaded = await getScenario(scenarioId.value)
    if (sequence !== requestNumber) return
    scenario.value = loaded
    segments.value = undefined; spatialMode.value = 'SIMULATED'; frozenIds.value = []; changes.value = []; previewFailed.value = false
    selection.value = null
  } catch (err) {
    if (sequence === requestNumber) {
      error.value = safeError(err, '场景加载失败，请确认后端已启动后重试。')
      if (scenario.value) scenarioId.value = scenario.value.id
    }
  } finally {
    if (sequence === requestNumber) loading.value = false
  }
}

async function initialize() {
  loading.value = true
  error.value = ''
  try {
    summaries.value = await listScenarios()
    if (!summaries.value.length) throw new Error('EMPTY_CATALOG')
    if (!summaries.value.some(s => s.id === scenarioId.value)) scenarioId.value = summaries.value[0]!.id
    await changeScenario()
  } catch (err) {
    error.value = safeError(err, '无法加载场景目录。请确认后端监听 127.0.0.1:8000，开发代理 /api 可用。')
    loading.value = false
  }
}

function handleSelect(next: Selection) {
  selection.value = next
}

onMounted(() => {
  void initialize()
  clock = setInterval(() => { now.value = new Date() }, 1000)
})
onBeforeUnmount(() => {
  requestNumber++
  clearInterval(clock)
})
</script>

<template>
  <div class="workbench">
    <!-- 100% Full-Bleed Map Canvas -->
    <div v-if="scenario" class="map-stage">
      <MapPanel :scenario="scenario" :selection="selection" :segments="segments" :spatial-mode="spatialMode" :failed="previewFailed" @select="handleSelect" />
    </div>
    <section v-else-if="!loading" class="empty-screen">
      <div class="empty-card glass-island">
        <strong>等待后端场景数据</strong>
        <p>地图和业务面板将在连接恢复后加载。</p>
      </div>
    </section>

    <!-- Reopen Pill (visible only when left island is collapsed) -->
    <button
      v-if="!sidebarOpen"
      type="button"
      class="reopen-pill glass-pill"
      aria-label="展开工作台面板"
      @click="sidebarOpen = true"
    >
      <svg class="logo-svg-sm" viewBox="0 0 28 28" fill="none" aria-hidden="true">
        <rect width="28" height="28" rx="8" fill="#1A66FF" />
        <circle cx="14" cy="14" r="7.5" stroke="white" stroke-opacity="0.45" stroke-width="1.3" />
        <path d="M14 6.5L17.4 16.8L14 14.8L10.6 16.8L14 6.5Z" fill="white" />
        <circle cx="14" cy="14.6" r="1.4" fill="#1A66FF" />
      </svg>
      <span>域策 GeoPilot</span>
    </button>

    <!-- Unified Left Apple Maps Liquid Glass Island -->
    <aside
      class="sidebar-island glass-island"
      :class="{ collapsed: !sidebarOpen }"
      aria-label="域策空间调度控制台"
    >
      <!-- Brand Header -->
      <header class="sidebar-header">
        <div class="brand">
          <svg class="logo-svg" viewBox="0 0 36 36" fill="none" aria-hidden="true">
            <rect width="36" height="36" rx="10.5" fill="url(#geopilot-mark)" />
            <circle cx="18" cy="18" r="10.2" stroke="white" stroke-opacity="0.32" stroke-width="1.4" />
            <path d="M18 8.2L22.6 21.8L18 19.1L13.4 21.8L18 8.2Z" fill="white" />
            <circle cx="18" cy="18.6" r="1.9" fill="#1657E5" />
            <defs>
              <linearGradient id="geopilot-mark" x1="4" y1="2" x2="32" y2="34" gradientUnits="userSpaceOnUse">
                <stop stop-color="#2D7BFF" />
                <stop offset="1" stop-color="#1450D4" />
              </linearGradient>
            </defs>
          </svg>
          <div class="brand-copy">
            <h1>域策 <em>GeoPilot</em></h1>
            <p>广州城市电力运维 · 空间决策</p>
          </div>
        </div>
        <button
          type="button"
          class="icon-btn"
          title="收起面板以全屏看图"
          aria-label="收起侧栏"
          @click="sidebarOpen = false"
        >
          <svg viewBox="0 0 16 16" fill="none" aria-hidden="true">
            <path d="M10 3.5L5.5 8L10 12.5" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" />
          </svg>
        </button>
      </header>

      <!-- Scenario Selector + Compact Metric Bar -->
      <div class="sidebar-controls">
        <div class="select-wrap">
          <label class="sr-only" for="scenario-select">演示场景</label>
          <select
            id="scenario-select"
            v-model="scenarioId"
            :disabled="loading || !summaries.length"
            aria-label="演示场景"
            @change="changeScenario"
          >
            <option v-for="item in summaries" :key="item.id" :value="item.id">
              {{ item.name }}{{ item.order_count === 16 ? ' · 主示范' : ' · 备用' }}
            </option>
          </select>
          <svg class="select-chevron" viewBox="0 0 16 16" fill="none" aria-hidden="true">
            <path d="M4.5 6.5L8 10L11.5 6.5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" />
          </svg>
        </div>

        <div class="kpi-strip tabular">
          <span class="kpi-main">
            <strong>{{ scenario?.teams.length ?? '—' }}</strong> 班组 <span>/</span><strong>{{ scenario?.orders.length ?? '—' }}</strong> 工单
          </span>
          <span v-if="scenario" class="kpi-meta">
            {{ formatTime(scenario.simulation_time) }} · v{{ scenario.initial_schedule.version }}
          </span>
        </div>
      </div>

      <!-- Apple Segmented Control: Schedule vs Dispatch -->
      <div v-if="scenario" class="segmented-bar" role="tablist" aria-label="视图切换">
        <span
          class="segmented-thumb"
          :class="{ right: activeTab === 'dispatch' }"
          aria-hidden="true"
        ></span>
        <button
          type="button"
          role="tab"
          :aria-selected="activeTab === 'schedule'"
          :class="{ active: activeTab === 'schedule' }"
          @click="activeTab = 'schedule'"
        >
          原排程
        </button>
        <button
          type="button"
          role="tab"
          :aria-selected="activeTab === 'dispatch'"
          :class="{ active: activeTab === 'dispatch' }"
          @click="activeTab = 'dispatch'"
        >
          突发推演
        </button>
      </div>

      <!-- Scrollable Body -->
      <div v-if="scenario" class="sidebar-scroll" :aria-busy="loading">
        <!-- Tab 1: Teams & Original Schedule -->
        <div v-show="activeTab === 'schedule'" class="tab-pane">
          <section v-for="team in scenario.teams" :key="team.id" class="team-group">
            <button
              type="button"
              class="team-row"
              :class="{ selected: selection?.kind === 'team' && selection?.id === team.id }"
              @click="handleSelect({ kind: 'team', id: team.id })"
            >
              <span class="team-badge" :style="{ background: team.color }">{{ team.id }}</span>
              <span class="team-info">
                <strong>{{ team.name }}</strong>
                <small class="tabular">{{ formatTime(team.available_from) }}–{{ formatTime(team.available_to) }}</small>
              </span>
              <span class="skill-dots">
                <span v-for="sk in team.skills" :key="sk" class="skill-pill">{{ sk }}</span>
              </span>
            </button>

            <ol class="order-list" :style="{ '--route-color': team.color }">
              <li v-for="stop in scenario.initial_schedule.team_routes[team.id]" :key="stop.work_order_id">
                <button
                  type="button"
                  class="order-row"
                  :class="{
                    selected: selection?.kind === 'order' && selection?.id === stop.work_order_id,
                    'is-locked': getOrder(stop.work_order_id)?.locked,
                  }"
                  @click="handleSelect({ kind: 'order', id: stop.work_order_id })"
                >
                  <span class="order-top">
                    <b class="order-id tabular">{{ stop.work_order_id }}</b>
                    <span class="order-name">{{ getOrder(stop.work_order_id)?.name ?? stop.work_order_id }}</span>
                    <span v-if="getOrder(stop.work_order_id)?.locked" class="lock-tag">◆ 锁定</span>
                    <span class="order-eta tabular">{{ formatTime(stop.arrival_time) }}</span>
                  </span>
                  <span v-if="getOrder(stop.work_order_id)" class="order-sub tabular">
                    {{ getOrder(stop.work_order_id)!.required_skills.join(' / ') }} · 窗 {{ formatTime(getOrder(stop.work_order_id)!.earliest_start) }}–{{ formatTime(getOrder(stop.work_order_id)!.latest_arrival) }}
                  </span>
                </button>
              </li>
            </ol>
          </section>

          <div class="sidebar-footnote tabular">
            <span>显式未分配：{{ scenario.initial_schedule.unassigned_order_ids.join('、') || '无' }}</span>
            <span>{{ scenario.base_date }} · 模拟业务数据</span>
          </div>
        </div>

        <!-- Business flow stays inside the original single glass island. -->
        <DispatchPanel v-show="activeTab === 'dispatch'" :key="scenario.id" :scenario="scenario" @render="renderDispatch" />
      </div>
    </aside>

    <!-- Top-Right Quiet Floating Telemetry Capsule -->
    <div class="top-right-capsule glass-pill">
      <span class="capsule-clock tabular">{{ clockLabel }}</span>
      <span class="capsule-sep" aria-hidden="true"></span>
      <span class="capsule-tz">Asia/Shanghai</span>
      <span class="capsule-sep" aria-hidden="true"></span>
      <span class="capsule-mode">模拟业务 · {{ spatialMode === 'AMAP_LIVE' ? '真实路网' : '示意连线' }}</span>
    </div>

    <!-- Floating Error / Loading Toast -->
    <div v-if="error" class="api-error glass-card" role="alert">
      <span>{{ error }}</span>
      <button type="button" class="glass-btn" @click="initialize">重试连接</button>
    </div>
    <div v-else-if="loading" class="loading-banner glass-pill" role="status">
      正在加载场景…
    </div>

    <!-- On-Demand Floating Right Inspector Card (ONLY shown when a team/order is selected!) -->
    <section
      v-if="scenario && (selectedOrder || selectedTeam)"
      :key="selectedOrder ? `order-${selectedOrder.id}` : `team-${selectedTeam!.id}`"
      class="inspector-float detail-card glass-island glass-enter"
      aria-live="polite"
    >
      <div class="inspector-head">
        <div>
          <span class="inspector-eyebrow">{{ selectedOrder ? '工单详情 · GCJ-02' : '班组起点 · GCJ-02' }}</span>
          <h3>{{ selectedOrder ? `${selectedOrder.id} · ${selectedOrder.name}` : `${selectedTeam!.name} · ${selectedTeam!.id}` }}</h3>
        </div>
        <button
          type="button"
          class="icon-btn"
          aria-label="关闭详情"
          @click="selection = null"
        >
          <svg viewBox="0 0 16 16" fill="none" aria-hidden="true">
            <path d="M4.5 4.5L11.5 11.5M11.5 4.5L4.5 11.5" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" />
          </svg>
        </button>
      </div>

      <dl v-if="selectedOrder" class="inspector-grid tabular">
        <dt>原排程班组</dt>
        <dd>{{ assignedTeam(selectedOrder.id) }}</dd>
        <dt>技能要求</dt>
        <dd>{{ selectedOrder.required_skills.join(' / ') }}</dd>
        <dt>预约约束</dt>
        <dd :class="{ 'dd-lock': selectedOrder.locked }">
          {{ selectedOrder.locked ? `锁定 ${selectedOrder.locked_team_id} · 硬到达上限` : '普通工单 · 可调整' }}
        </dd>
        <dt>最早开工</dt>
        <dd>{{ formatTime(selectedOrder.earliest_start) }}</dd>
        <dt>最晚到达</dt>
        <dd>{{ formatTime(selectedOrder.latest_arrival) }}</dd>
        <dt>服务时长</dt>
        <dd>{{ selectedOrder.service_seconds / 60 }} 分钟</dd>
        <dt>模拟坐标</dt>
        <dd>{{ selectedOrder.location.longitude }}, {{ selectedOrder.location.latitude }}</dd>
      </dl>

      <dl v-else-if="selectedTeam" class="inspector-grid tabular">
        <dt>班组标识</dt>
        <dd class="dd-team">
          <i class="team-dot-inline" :style="{ background: selectedTeam.color }"></i>{{ selectedTeam.id }}
        </dd>
        <dt>班组技能</dt>
        <dd>{{ selectedTeam.skills.join(' / ') }}</dd>
        <dt>可用时段</dt>
        <dd>{{ formatTime(selectedTeam.available_from) }}–{{ formatTime(selectedTeam.available_to) }}</dd>
        <dt>模拟起点</dt>
        <dd>{{ selectedTeam.location.longitude }}, {{ selectedTeam.location.latitude }}</dd>
      </dl>
    </section>

    <!-- Compact Floating Bottom-Right Evidence Sheet (Never spans full width!) -->
    <details v-if="scenario" class="bottom-drawer glass-island">
      <summary>
        <span class="drawer-title">{{ segments ? '候选 / 采用排程时间轴' : '原排程时间轴' }}</span>
        <span class="drawer-meta tabular">{{ scenario.orders.length }} 单 · 证据</span>
        <svg class="drawer-chevron" viewBox="0 0 16 16" fill="none" aria-hidden="true">
          <path d="M4.5 9.5L8 6L11.5 9.5" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" />
        </svg>
      </summary>
      <div class="drawer-content">
        <p class="drawer-desc">{{ previewFailed ? '当前候选无可行路线，不展示虚构排程。' : scenario.description }}</p>
        <p v-if="frozenIds.length" class="drawer-desc">冻结前缀：{{ frozenIds.join('、') }}</p>
        <ul v-if="changes.length" class="drawer-changes">
          <li v-for="change in changes" :key="change.order_id">{{ change.order_id }}：{{ change.old_team }} → {{ change.new_team ?? '未分配' }} · {{ change.old_arrival }} → {{ change.new_arrival ?? '无' }}（{{ change.delta_min ?? '—' }} 分钟）</li>
        </ul>
        <p class="drawer-provenance tabular">
          {{ scenario.initial_schedule.id }} · 原始场景 {{ scenario.data_mode }} / {{ scenario.geometry_mode }} · {{ scenario.spatial_source }}{{ segments ? '；当前路线逐段来源见下表' : '' }}
        </p>
        <div class="table-scroll">
          <table class="tabular">
            <thead>
              <tr>
                <th>班组</th>
                <th>工单</th>
                <th>到达</th>
                <th>开工</th>
                <th>离开</th>
                <th>来源</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="stop in stops" :key="stop.work_order_id">
                <td>{{ stop.assigned_team_id }}</td>
                <td>{{ stop.work_order_id }}</td>
                <td>{{ formatTime(stop.arrival_time) }}</td>
                <td>{{ formatTime(stop.service_start) }}</td>
                <td>{{ formatTime(stop.departure_time) }}</td>
                <td>{{ frozenIds.includes(stop.work_order_id) ? '冻结承诺 · ' : '' }}{{ stop.spatial_source === 'AMAP_LIVE' ? '真实路网' : '模拟成本' }}{{ stop.travel_start_time !== undefined && stop.travel_start_time !== null ? ` · 出发 ${formatTime(stop.travel_start_time)}` : '' }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </details>
  </div>
</template>
