<template>
  <section v-if="projectDevices.length" class="devices" :aria-label="t('devices')">
    <header>
      <strong>{{ t('devices') }} · {{ projectDevices.length }}</strong>
      <small v-if="!live">{{ t('stale') }}</small>
    </header>
    <details v-for="item in projectDevices" :key="item.id">
      <summary>
        <span>{{ item.device }} / {{ item.channel }} · {{ t(item.action) }}</span>
        <b :class="!live ? '' : item.ready ? 'ready' : 'warn'">{{ t(!live ? 'stale' : item.state) }}</b>
      </summary>
      <small>{{ item.id }} · {{ item.provider }}</small>
      <p v-if="item.sample">{{ t('sequence') }} {{ item.sample }}</p>
      <small v-if="item.identity">{{ item.identity }}</small>
    </details>
  </section>
  <section v-if="devices.length" class="devices" aria-label="设备状态">
    <header>
      <strong>设备状态 · {{ devices.length }}</strong>
      <small>{{ current ? '最近心跳快照' : '历史快照，当前状态未确认' }}</small>
    </header>
    <article v-for="device in devices" :key="device.key">
      <header>
        <strong>{{ device.serial }}</strong>
        <b :class="device.tone">{{ device.status }}</b>
      </header>
      <small>{{ device.identity }}</small>
      <p v-if="current && device.hint" class="warn">{{ device.hint }}</p>
      <dl>
        <div>
          <dt>检测方式</dt>
          <dd>{{ device.detection }}</dd>
        </div>
        <div>
          <dt>最近探测</dt>
          <dd>{{ device.lastProbe }}</dd>
        </div>
        <div>
          <dt>最近成功帧</dt>
          <dd>{{ device.lastFrame }}</dd>
        </div>
        <div>
          <dt>重连统计</dt>
          <dd>成功 {{ device.reconnected }} / 尝试 {{ device.attempts }} · 连续失败 {{ device.failures }}</dd>
        </div>
        <div v-if="device.retry">
          <dt>下次尝试</dt>
          <dd>{{ device.retry }}</dd>
        </div>
        <div v-if="device.error">
          <dt>最近故障</dt>
          <dd>{{ device.error }}</dd>
        </div>
      </dl>
      <WorkflowRuntimeDeviceActions
        :device-key="device.key"
        :runtime-id="runtime.workflow_runtime_id"
        :target="device.target"
        :actions="device.actions"
        :expires-at="expiresAt"
        @completed="token => completed.set(device.key, token)"
        @refresh="emit('refresh')"
      />
    </article>
  </section>
</template>

<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import { formatSystemDateTime } from '@/shared/formatters/date-time'
import { maintenanceByProvider } from '../parameters/trusted-device-actions'
import { deviceMessages } from '../project/messages'
import type { WorkflowAppRuntime } from '../types'
import WorkflowRuntimeDeviceActions from './WorkflowRuntimeDeviceActions.vue'

const props = defineProps<{
  runtime: WorkflowAppRuntime
  canWrite: boolean
}>()
const emit = defineEmits<{ refresh: [] }>()

const stateNames = {
  connecting: '连接中',
  checking: '检查中',
  idle: '空闲',
  leased: '使用中',
  backoff: '离线 · 等待重连',
  blocked: '待人工复位',
  released: '已释放',
  stopping: '停止中',
  closed: '已关闭',
}

function record(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

function text(value: unknown) {
  return typeof value === 'string' ? value : ''
}

function time(value: unknown) {
  return typeof value === 'string' && Number.isFinite(Date.parse(value)) ? formatSystemDateTime(value) : '—'
}

function count(value: unknown) {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 ? value : '—'
}

// 页面离线后也使过期的就绪标记失效。新心跳替换旧定时器，关闭抽屉时自动清理。
const fresh = ref(false)
const resources = computed(() => props.runtime.health_summary.worker_resources)
const expiresAt = computed(() =>
  Date.parse(props.runtime.heartbeat_at ?? '') + props.runtime.heartbeat_timeout_seconds * 1000,
)
watch(
  [expiresAt, () => props.runtime.heartbeat_timeout_seconds],
  ([deadline, timeout], _, onCleanup) => {
    const remainingMs = deadline - Date.now()
    fresh.value = Number.isFinite(remainingMs) && remainingMs > 0 && remainingMs <= timeout * 1000 + 1000
    if (!fresh.value) return
    const timer = window.setTimeout(() => { fresh.value = false }, remainingMs)
    onCleanup(() => window.clearTimeout(timer))
  },
  { immediate: true },
)
const { t } = useI18n({ useScope: 'local', messages: deviceMessages })
const live = computed(() =>
  fresh.value && props.runtime.observed_state === 'running' && props.runtime.desired_state === 'running'
  && !(record(resources.value) && resources.value.expired_operation),
)
const current = computed(() => live.value && record(resources.value))
const projectDevices = computed(() => {
  const rows = props.runtime.health_summary.project_devices
  if (!record(rows)) return []
  return Object.entries(rows).flatMap(([id, item]) => {
    if (!record(item)) return []
    const action = text(item.action)
    if (!['read', 'write', 'latest', 'capture'].includes(action)) return []
    const [sequence, timestamp] = Array.isArray(item.sample) ? item.sample : []
    const date = new Date(timestamp * 1000)
    return [{
      id, action, device: text(item.device_id) || text(item.resource_id), channel: text(item.channel),
      provider: [text(item.driver), text(item.pack_version)].filter(Boolean).join(' · '),
      identity: text(item.connection_id), ready: item.available === true && !item.busy,
      state: item.available !== true ? 'offline' : item.busy ? 'busy' : 'online',
      sample: Number.isFinite(date.getTime()) ? count(sequence) + ' · ' + time(date.toISOString()) : '',
    }]
  })
})
// 生效目录统一按当前账号、项目和启用代次撤销。此处不解析草稿或旧节点包源码。
// 操作回执先于下一次心跳时，旧令牌既不可再次使用，也不能继续显示为可借用。
const completed = reactive(new Map<string, string>())
const devices = computed(() => {
  if (!record(resources.value) || !Array.isArray(resources.value.devices)) return []
  const { workflow_runtime_id, active_revision_id, revision_generation, worker_instance_id } = props.runtime
  return resources.value.devices.flatMap((item: unknown) => {
    if (!record(item) || item.format_id !== 'amvar.runtime-device-status.v1') return []
    const serial = text(item.serial_number)
    const provider = text(item.provider)
    const state = text(item.state)
    const maintenance = maintenanceByProvider.value.get(provider)
    const extension = maintenance && Object.hasOwn(maintenance.states, state) ? maintenance.states[state] : null
    if (!serial || !provider || (!extension && !Object.hasOwn(stateNames, state))) return []

    const key = JSON.stringify([workflow_runtime_id, active_revision_id, revision_generation, worker_instance_id, provider, serial])
    const token = text(item.state_token)
    const refreshing = completed.get(key) === token
    const ready = !refreshing && current.value && state === 'idle' && item.available === true
    const waiting = state === 'leased' && item.waiting_external === true
    const label = waiting ? '等待外部事件' : extension?.label ?? stateNames[state as keyof typeof stateNames]
    const tone = state === 'blocked' ? 'bad' : state === 'backoff' || extension ? 'warn' : ready ? 'ready' : ''
    const allowed = Array.isArray(item.actions) ? item.actions : []
    const actions = maintenance?.actions.filter(action =>
      action.states.includes(state) && allowed.includes(action.id),
    ) ?? []
    const target = props.canWrite && current.value && !refreshing && token.trim() && active_revision_id && worker_instance_id
      && Number.isSafeInteger(revision_generation) && revision_generation > 0
      && maintenance
      ? {
          node_pack_id: maintenance.node_pack_id,
          activation: maintenance.activation,
          ui_digest: maintenance.ui_digest,
          provider,
          serial_number: serial,
          state_token: token,
          workflow_runtime_revision_id: active_revision_id,
          runtime_generation: revision_generation,
          worker_instance_id,
        }
      : null
    return [{
      key,
      target,
      actions,
      hint: !refreshing && extension?.hint,
      serial,
      identity: [provider, text(item.model), text(item.transport)].filter(Boolean).join(' · '),
      status: refreshing ? '等待新心跳' : ready ? '空闲 · 可借用' : label,
      tone: current.value && !refreshing ? tone : '',
      detection: item.detection === 'callback+poll' ? '异常回调与轮询' : item.detection === 'poll' ? '轮询' : '—',
      lastProbe: time(item.last_probe_at),
      lastFrame: time(item.last_frame_at),
      reconnected: count(item.reconnect_count),
      attempts: count(item.reconnect_attempts),
      failures: count(item.consecutive_failures),
      retry: current.value && !refreshing && state === 'backoff' && item.next_retry_at ? time(item.next_retry_at) : '',
      error: [text(item.last_stage), text(item.last_error), text(item.sdk_code)].filter(Boolean).join(' · '),
    }]
  })
})
</script>

<style scoped>
.devices {
  display: grid;
  gap: 8px;
  font-size: 13px;
  color: var(--am-text-strong);
  overflow-wrap: anywhere;
}

header {
  display: flex;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 4px 8px;
  align-items: center;
}

details { border-top: 1px solid var(--am-border); padding-top: 6px; }
summary { cursor: pointer; }
summary b { float: right; margin-left: 6px; }
article {
  border: 1px solid var(--am-border);
  border-radius: 8px;
  padding: 10px 12px;
}

dl {
  display: grid;
  gap: 5px;
  border-top: 1px solid var(--am-border);
  padding-top: 8px;
  margin: 8px 0 0;
}

dl > div {
  display: grid;
  grid-template-columns: 82px minmax(0, 1fr);
}

dd { margin: 0; }
p { margin: 6px 0 0; }
small, dt { color: var(--am-text-muted); font-size: 12px; }
b { font-weight: 500; }
.ready { color: var(--am-action-primary); }
.warn { color: #d97706; }
.bad { color: #dc2626; }
</style>
