<template>
  <section class="paged-workbench__region node-pack-services">
    <div class="service-tools">
      <strong>{{ projectId || t('customNodes.managed.noProject') }}</strong>
      <span v-if="!canManage" class="muted-note">{{ t('customNodes.ui.readOnly') }}</span>
      <Button v-else data-testid="service-create" variant="primary" :disabled="!projectId || !available.length || stale || !!problem || busy"
        @click="edit('create')">{{ t('customNodes.managed.create') }}</Button>
    </div>
    <InlineError :message="problem" />
    <p v-if="receipt" role="status">{{ t('customNodes.managed.accepted') }} {{ receipt.name }} · {{ t('customNodes.managed.operation') }} {{ receipt.id }}</p>
    <PageLoading v-if="loading && !instances.length" />
    <EmptyState v-else-if="projectId && !instances.length && !problem" :title="t('customNodes.managed.noInstances')" />
    <div v-else-if="instances.length" class="resource-table paginated-table">
      <table>
        <thead><tr>
          <th>{{ t('customNodes.managed.instance') }}</th>
          <th>{{ t('customNodes.managed.service') }}</th>
          <th>{{ t('customNodes.columns.status') }}</th>
          <th>{{ t('customNodes.managed.generation') }}</th>
          <th>{{ t('customNodes.managed.failures') }}</th>
          <th v-if="canManage">{{ t('customNodes.ui.actions') }}</th>
        </tr></thead>
        <tbody>
          <tr v-for="row in instances" :key="row.instance_id" :data-instance-id="row.instance_id">
            <td><strong>{{ row.name }}</strong><small>{{ row.instance_id }}</small></td>
            <td>{{ row.service_id }}<small>{{ row.pack_id }}</small></td>
            <td>
              <StatusBadge :tone="row.state === 'running' ? 'success' : row.state === 'stopped' ? 'neutral' : ['unconfirmed','blocked'].includes(row.state) ? 'danger' : 'warning'">
                {{ t('customNodes.managed.' + row.state) }}
              </StatusBadge>
              <small v-if="row.reason">{{ row.reason }}</small>
              <small v-if="row.released_at">{{ t('customNodes.managed.released') }} · {{ timestamp(row.released_at) }}</small>
            </td>
            <td>{{ row.generation }}<small>{{ t('customNodes.fields.version') }} {{ row.version }} · {{ t('customNodes.managed.config') }} {{ row.config_revision }}</small></td>
            <td>{{ row.failures }}<small v-if="row.retry_at">{{ t('customNodes.managed.retryAt') }} · {{ timestamp(row.retry_at) }}</small></td>
            <td v-if="canManage">
              <div v-if="!row.desired && ['stopped', 'blocked'].includes(row.state)" class="actions">
                <Button v-for="operation in stoppedActions" :key="operation" size="sm" :data-testid="'service-' + operation"
                  :disabled="!!problem || stale || busy || !declaration(row)" @click="edit(operation, row)">{{ t('customNodes.managed.' + operation) }}</Button>
              </div>
              <Button v-else size="sm" data-testid="service-stop" :disabled="busy || row.state === 'stopping'"
                @click="edit('stop', row)">{{ t('customNodes.managed.stop') }}</Button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <SideDrawer plain :open="!!action" :busy="busy" :title="action ? t('customNodes.managed.' + action) : ''" :close-label="t('common.close')"
      panel-class="node-management-drawer" @close="close">
      <div v-if="action" class="form">
        <strong>{{ projectId }} / {{ selected?.name || t('customNodes.managed.create') }}</strong>
        <InlineError :message="error || problem" />
        <p v-if="retryCommand">{{ t('customNodes.managed.operation') }} · {{ retryCommand.operation_id }}</p>
        <template v-if="action === 'create'">
          <label class="field">{{ t('customNodes.managed.service') }}
            <SelectField :options="available" :model-value="choice" :disabled="locked" @update:model-value="choice = String($event)" />
          </label>
          <label class="field">{{ t('customNodes.ui.name') }}<input v-model.trim="name" data-testid="service-name" maxlength="128" :disabled="locked" /></label>
        </template>
        <p v-else>{{ selected?.pack_id }} / {{ selected?.service_id }} · {{ t('customNodes.fields.version') }} {{ selected?.version }}
          · {{ t('customNodes.managed.config') }} {{ selected?.config_revision }}</p>
        <template v-if="spec && action !== 'stop'">
          <p>{{ t('customNodes.managed.resources') }} · {{ spec.resources.join(', ') || '—' }} · {{ t('customNodes.ui.timeout') }} {{ spec.timeoutSeconds }} s</p>
          <template v-if="action === 'start'">
            <h3 v-if="spec.capabilities.length">{{ t('customNodes.managed.approve') }}</h3>
            <label v-for="item in spec.capabilities" :key="item">
              <input v-model="approved" :disabled="locked" type="checkbox" :value="item" /> {{ item }}
            </label>
          </template>
          <template v-else>
            <details><summary>{{ t('customNodes.ui.parameters') }} · v{{ spec.schemaVersion }}</summary>
              <pre>{{ JSON.stringify(spec.configSchema, null, 2) }}</pre>
            </details>
            <label class="field">{{ t('customNodes.managed.configHint') }}
              <textarea v-model="config" data-testid="service-config" :disabled="locked" spellcheck="false" rows="8" />
            </label>
          </template>
        </template>
        <p v-if="conflict" role="alert">{{ t('customNodes.ui.staleConfirmation') }}</p>
      </div>
      <template #footer>
        <Button :disabled="busy" @click="close">{{ t('common.close') }}</Button>
        <Button data-testid="service-confirm" variant="primary" :loading="busy" :disabled="!canSubmit" @click="submit">
          {{ t(retryCommand ? 'customNodes.managed.sameId' : 'customNodes.ui.confirmChange') }}
        </Button>
      </template>
    </SideDrawer>
  </section>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useProjectStore } from '@/app/stores/project.store'
import { ApiError } from '@/shared/api/error'
import { formatSystemDateTime } from '@/shared/formatters/date-time'
import Button from '@/shared/ui/components/Button.vue'
import SelectField from '@/shared/ui/components/Select.vue'
import SideDrawer from '@/shared/ui/components/SideDrawer.vue'
import StatusBadge from '@/shared/ui/data-display/StatusBadge.vue'
import EmptyState from '@/shared/ui/feedback/EmptyState.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import PageLoading from '@/shared/ui/feedback/PageLoading.vue'
import { operationId } from '../services/node-pack-change'
import { listInstances, submitServiceCommand, type Instance, type ServiceDeclaration, type ServiceCommand } from '../services/node-pack-status.service'

const props = defineProps<{
  declarations: Record<string, ServiceDeclaration[]>
  packages: Record<string, { activation: number }>
  canManage: boolean
  stale: boolean
}>()
const emit = defineEmits<{ refresh: [] }>()
const { t } = useI18n()
const project = useProjectStore()
const projectId = computed(() => project.selectedProjectId)
type Action = 'create' | 'start' | 'configure' | 'stop'
const stoppedActions = ['start', 'configure'] as const
const available = computed(() => Object.entries(props.declarations).flatMap(([pack, services]) =>
  services.map(spec => ({ label: pack + ' / ' + spec.serviceId, value: pack + '/' + spec.serviceId, pack, spec }))))
const instances = shallowRef<Instance[]>([])
const selected = shallowRef<Instance>()
const action = ref<Action>()
const choice = ref('')
const name = ref('')
const config = ref('{}')
const approved = ref<string[]>([])
const error = ref('')
const problem = ref('')
const loading = ref(false)
const busy = ref(false)
const receipt = ref<{ id: string; name: string }>()
const retryCommand = shallowRef<ServiceCommand>()
const locked = computed(() => busy.value || !!retryCommand.value)
const target = computed(() => available.value.find(item => item.value === choice.value))
const spec = computed(() => selected.value ? declaration(selected.value) : target.value?.spec)
// 确认期间仅比较选中包的启用代次，避免其他包的更新打断当前编辑。
const approvals = shallowRef(new Map<string, number>())
const packId = computed(() => selected.value?.pack_id ?? target.value?.pack ?? '')
const generation = computed(() => approvals.value.get(packId.value))
const conflict = computed(() => {
  const row = selected.value
  return (action.value !== 'stop' && (generation.value == null || generation.value !== props.packages[packId.value]?.activation))
    || !!row && !instances.value.some(item => item.instance_id === row.instance_id && item.version === row.version && item.config_revision === row.config_revision)
})
const canSubmit = computed(() => props.canManage && !!action.value && !!projectId.value && !busy.value
  && (!!retryCommand.value || (!conflict.value && (action.value === 'stop' || (!problem.value && !props.stale && !!spec.value))
    && (action.value !== 'create' || !!name.value))))
let poll: ReturnType<typeof setTimeout> | undefined
let read = 0
let scope = 0
let failures = 0
let reader: AbortController | undefined

function timestamp(seconds: number) {
  return formatSystemDateTime(new Date(seconds * 1000).toISOString())
}
function declaration(row: Instance) {
  return props.declarations[row.pack_id]?.find(item => item.serviceId === row.service_id)
}
async function reload() {
  const request = ++read
  clearTimeout(poll)
  reader?.abort()
  if (!projectId.value) return
  const controller = new AbortController()
  reader = controller
  loading.value = true
  try {
    const values = await listInstances(projectId.value, controller.signal)
    if (request !== read) return
    instances.value = values
    problem.value = ''
    failures = 0
  } catch (cause) {
    if (request !== read) return
    if (cause instanceof ApiError && [401, 403, 404].includes(cause.status)) {
      // 身份或项目失效时丢弃旧实例和确认。其他读失败保留最后一次已知的状态和停机入口。
      reset()
    } else {
      failures = Math.min(failures + 1, 5)
    }
    problem.value = cause instanceof Error ? cause.message : t('customNodes.ui.loadFailed')
  } finally {
    if (request === read) {
      loading.value = false
      reader = undefined
      const running = instances.value.some(item =>
        item.desired || ['starting', 'stopping', 'unconfirmed'].includes(item.state))
      // 初始列表为空也要发现其他工作台启动的实例。断线只重试查询，不重发命令。
      const interval = failures ? Math.min(30_000, 2000 * 2 ** (failures - 1))
        : running && !document.hidden ? 3000 : 30_000
      poll = setTimeout(reload, interval)
    }
  }
}
defineExpose({ reload })
function reset() {
  scope++
  read++
  reader?.abort()
  reader = undefined
  failures = 0
  clearTimeout(poll)
  action.value = undefined
  selected.value = undefined
  receipt.value = undefined
  retryCommand.value = undefined
  busy.value = loading.value = false
  name.value = config.value = error.value = ''
  approved.value = []
  approvals.value = new Map()
  problem.value = ''
  instances.value = []
}
watch(projectId, () => { reset(); void reload() }, { immediate: true, flush: 'sync' })
onBeforeUnmount(reset)
watch(choice, () => { if (action.value === 'create') config.value = '{}' })
function edit(mode: Action, row?: Instance) {
  if (!props.canManage || busy.value) return
  approvals.value = new Map(Object.entries(props.packages).map(([id, pack]) => [id, pack.activation]))
  selected.value = row
  action.value = mode
  choice.value = available.value[0]?.value || ''
  name.value = error.value = ''
  config.value = mode === 'configure' ? '' : '{}'
  approved.value = []
  retryCommand.value = undefined
}
function close() {
  if (busy.value) return
  action.value = undefined
  retryCommand.value = undefined
  config.value = ''
}
function command(): ServiceCommand {
  const base = { project_id: projectId.value, operation_id: operationId() }
  const row = selected.value
  if (row && action.value === 'stop') return { ...base, action: 'stop', expected_version: row.version, config_revision: row.config_revision }
  if (generation.value == null) throw new TypeError()
  const authorized = { ...base, expected_generation: generation.value }
  if (!row || action.value === 'configure') {
    const parsed = JSON.parse(config.value)
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw new TypeError()
    if (!row && target.value) return { ...authorized, pack_id: target.value.pack, service_id: target.value.spec.serviceId, name: name.value, config: parsed }
    if (row) return { ...authorized, action: 'configure', expected_version: row.version, config_revision: row.config_revision, config: parsed }
    throw new TypeError()
  }
  if (action.value !== 'start') throw new TypeError()
  return { ...authorized, action: 'start', expected_version: row.version, config_revision: row.config_revision, capabilities: [...approved.value] }
}
async function submit() {
  if (!canSubmit.value) return
  let body: ServiceCommand
  try { body = retryCommand.value || command() }
  catch { error.value = t('customNodes.managed.badConfig'); return }
  const current = scope
  busy.value = true
  error.value = ''
  try {
    const result = await submitServiceCommand(body, selected.value?.instance_id)
    if (scope !== current) return
    // 已确认的服务回执先显示。随后读取列表即使断线，也不会沿用“已停止”的旧记录。
    // 同操作号可返回历史回执，不能覆盖已经收到的更高修订。
    if (result.project_id === body.project_id) {
      const existing = instances.value.find(row => row.instance_id === result.instance_id)
      if (!existing) instances.value = [...instances.value, result]
      else if (result.version >= existing.version) {
        instances.value = instances.value.map(row => row === existing ? result : row)
      }
      receipt.value = { id: body.operation_id, name: result.name }
    }
    action.value = undefined
    retryCommand.value = undefined
    config.value = ''
  } catch (cause) {
    if (scope !== current) return
    // 服务控制接口通过完全相同的请求查询原回执，浏览器不得自行重发。
    if (!(cause instanceof ApiError) || !cause.status || cause.status >= 500) retryCommand.value = body
    else if (cause.status === 409) {
      retryCommand.value = undefined
      approvals.value = new Map()
      emit('refresh')
    }
    error.value = cause instanceof Error ? cause.message : t('customNodes.ui.failed')
  } finally {
    if (scope === current) {
      busy.value = false
      void reload()
    }
  }
}
</script>

<style scoped>
.service-tools, .actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.service-tools { justify-content: space-between; margin-bottom: 14px; }
.form { display: grid; gap: 14px; overflow-wrap: anywhere; }
.form :is(h3, p) { margin: 0; }
.form summary { cursor: pointer; }
.form pre { white-space: pre-wrap; }
.form textarea { font-family: monospace; width: 100%; resize: vertical; }
small { display: block; color: var(--am-text-muted); overflow-wrap: anywhere; }
</style>
