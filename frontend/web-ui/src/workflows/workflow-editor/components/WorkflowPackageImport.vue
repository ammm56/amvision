<template>
  <SideDrawer open plain size="compact" :busy="busy" close-label="关闭" :title="editing ? '核对触发配置' : showingTriggers ? '触发入口' : '导入应用'" @close="close">
    <div class="transfer">
      <nav v-if="!result && !showingTriggers" aria-label="导入步骤">
        <span v-for="(label, i) of ['选择文件', '配置检查', '确认导入']" :key="label" :class="{ active: step === i }">
          {{ step > i ? '✓' : i + 1 }}　{{ label }}
        </span>
      </nav>
      <InlineError :message="error" />
      <template v-if="result">
        <div class="success"><CheckCircle2 :size="32" /><h3>应用导入成功</h3></div>
        <strong :title="name">{{ name }}</strong>
        <div class="row">发布版本 <span>{{ report?.versions.length }}</span></div>
        <div class="row">运行实例 <span>{{ report?.runtimes.length }} · 已停止</span></div>
        <div class="row">触发入口 <span>{{ enabled.size }} · 已禁用</span></div>
        <p v-if="enabled.size">核对现场配置后，先启动运行实例，再启用触发入口。外部调用请更新 SDK 配置。</p>
      </template>
      <template v-else-if="editing">
        <div class="row"><strong>{{ editing.display_name }}</strong><span>{{ protocolName(editing.trigger_kind) }}</span></div>
        <p v-if="editing.trigger_kind === 'directory-poll'">扫描进度不会迁移。首次启用后，目录内已有文件可能再次触发。</p>
        <label v-if="editing.trigger_kind === 'zeromq-topic'">监听地址<input v-model.trim="editing.transport_config.bind_endpoint" /></label>
        <label v-if="editing.trigger_kind.startsWith('directory-')">目标目录<input v-model.trim="editing.transport_config.directory_path" /></label>
        <template v-if="editing.trigger_kind === 'plc-register'">
          <div v-if="editing.transport_config.read_node_id" class="row">
            PLC 读取节点<span>{{ editing.transport_config.read_node_id }}</span>
          </div>
          <template v-else>
            <label>主机地址<input v-model.trim="editing.transport_config.host" /></label>
            <label>端口<input v-model.number="editing.transport_config.port" type="number" min="1" max="65535" placeholder="502" /></label>
          </template>
        </template>
        <div class="row">提交方式<span>{{ editing.submit_mode === 'sync' ? '同步' : '异步' }}</span></div>
        <div class="row">回执方式<span>{{ resultModes[editing.result_mode] || editing.result_mode }}</span></div>
        <div v-for="(mapping, binding) in editing.input_binding_mapping" :key="binding" class="row">
          <span :title="binding">{{ binding }}</span><small>{{ bindingSource(mapping) }}</small>
        </div>
        <label v-if="editing.reply_timeout_seconds != null">回执超时（秒）<input v-model.number="editing.reply_timeout_seconds" type="number" min="1" /></label>
        <details v-for="field in jsonFields" :key="field.key" :open="field.key === 'input_binding_mapping'">
          <summary>{{ field.label }}</summary>
          <textarea v-model="jsonDraft[field.key]" :aria-label="field.label" spellcheck="false" rows="6" />
        </details>
      </template>
      <template v-else-if="report && showingTriggers">
        <section v-for="rt in report.runtimes" :key="rt.key">
          <div class="row"><strong :title="rt.display_name">{{ rt.display_name }}</strong><span>{{ versionName(rt.version) }}</span></div>
          <div v-for="t in triggers.filter(t => t.runtime === rt.key)" :key="t.key" class="trigger">
            <input v-model="enabled" type="checkbox" :value="t.key" :aria-label="'导入 ' + t.display_name" />
            <button type="button" :disabled="!enabled.has(t.key)" @click="edit(t)">
              <strong :title="t.display_name">{{ t.display_name }}</strong>
              <small>{{ protocolName(t.trigger_kind) }} · {{ t.submit_mode === 'sync' ? '同步' : '异步' }}</small>
              <small>{{ t.transport_config.bind_endpoint || t.transport_config.directory_path || t.transport_config.read_node_id || t.transport_config.host }}</small>
              <span v-if="enabled.has(t.key) && issue(t.key)" class="problem">{{ issue(t.key) }}</span>
              <span v-else-if="enabled.has(t.key) && t.trigger_kind === 'directory-poll'">首次启用可能重新扫描已有文件</span>
            </button>
            <ChevronRight :size="16" />
          </div>
        </section>
      </template>
      <template v-else-if="step === 0">
        <div class="row file"><FileArchive :size="18"/><strong :title="file.name">{{ file.name }}</strong>
          <Button size="sm" icon-only aria-label="重新选择文件" :disabled="busy" @click="emit('clear')"><X :size="15" /></Button>
        </div>
        <p v-if="busy">正在检查应用包…</p>
        <label v-if="report">应用名称<input v-model="name" maxlength="128" /></label>
      </template>
      <template v-else-if="report && step === 1">
        <div class="row"><h3>依赖检查</h3><span :class="{problem: report.issues.length}">{{ report.issues.length ? report.issues.length + ' 项待处理' : '已通过' }}</span></div>
        <section v-if="report.node_change_id">
          <h3>节点差异（{{ report.node_changes.length }}）</h3>
          <p>导入将使用本机节点重新发布。即使输入输出一致，处理结果也可能变化，启用触发前请用实样复核。</p>
          <details>
            <summary>查看包内版本与本机版本</summary>
            <div v-for="change of report.node_changes" :key="change.scope + change.source.kind + change.source.name" class="change">
              <div class="row"><span :title="change.source.name">{{ change.source.name }}</span><small>{{ change.scope === 'draft' ? '草稿' : versionName(change.scope) }}</small></div>
              <small class="package-hashes">
                {{ change.source.version }} <ChecksumButton :value="change.source.sha256" label="应用包 · SHA-256" />
                → {{ change.target.version }} <ChecksumButton :value="change.target.sha256" label="本机 · SHA-256" />
              </small>
            </div>
          </details>
          <label class="row"><input type="checkbox" v-model="acceptedChanges" :true-value="report.node_change_id" :false-value="undefined" />确认使用以上本机节点</label>
        </section>
        <details v-if="nodes.length">
          <summary>节点和节点包（{{ nodes.length }}）</summary>
          <RouterLink to="/custom-nodes" target="_blank" rel="noopener">检查本机节点包</RouterLink>
          <div v-for="node of nodes" :key="node.name + node.version" class="row"><span :title="node.name">{{ node.name }}</span><small>{{ node.version }}</small></div>
        </details>
        <label v-for="item in report.resources" :key="item.key">{{ resourceLabel(item.kind) }} · {{ item.name }}
          <SelectField :model-value="mappings[item.key] || null" :options="item.options" placeholder="选择目标资源" :aria-label="item.name"
            @update:model-value="mappings[item.key] = String($event || ''); grants = []" />
          <small v-if="item.kind === 'runtime_id' && item.options.length">请确认副本要调用的实例，选择原实例会继续调用原应用。</small>
          <small v-if="issue(item.key)" class="problem">{{ issue(item.key) }}</small>
          <small v-else-if="!item.options.length" class="problem">目标项目缺少兼容资源，请配置后重新检查。</small>
          <RouterLink v-if="item.kind === 'deployment_instance_id'" to="/deployments" target="_blank" rel="noopener">查看模型部署</RouterLink>
        </label>
        <section v-if="report.private_devices?.length">
          <h3>独立连接</h3>
          <p>独立连接会沿用包内地址。请核对目标设备和点位，必要时修改后再确认。</p>
          <details v-for="item in report.private_devices" :key="item.key">
            <summary>{{ item.locations.map(locationName).join('、') }} · {{ confirmed(item.key) ? '已确认' : '待确认' }}</summary>
            <template v-if="drafts[item.key]">
              <DeviceForm :draft="drafts[item.key]" :profiles="drivers" :shared="false" />
              <label class="row"><input type="checkbox" :disabled="busy || !drivers.some(d => d.driver === item.settings.driver)"
                :checked="confirmed(item.key)" @change="confirmDevice(item.key, ($event.target as HTMLInputElement).checked)" />
                确认使用当前连接和点位</label>
            </template>
          </details>
        </section>
        <section v-if="grants.length && report.target_application_id">
          <h3>点位授权</h3>
          <p>仅将新应用加入所列点位的允许名单。授权会立即保存，取消导入不会撤销。设备使用中请先停止相关实例。</p>
          <p>{{ name }} · {{ report.target_application_id }}</p>
          <div v-for="row in grants" :key="row.device.device_id" class="change">
            <strong>{{ row.device.name }} · {{ row.device.device_id }}</strong>
            <p>{{ Object.values(row.device.connection).join(' · ') }}</p>
            <p v-for="point in row.points" :key="point.channel">{{ point.channel }} · {{ point.actions.map(actionName).join('、') }}</p>
            <Button size="sm" :disabled="busy || row.inUse" @click="authorize(row.device, row.points)">授权所列点位</Button>
          </div>
        </section>
        <p v-for="item in generalIssues" :key="item.key + item.message" class="problem">{{ item.key === 'draft' ? '应用草稿' : versionName(item.key) }} · {{ item.message }}</p>
        <section>
          <h3>运行实例（{{ report.runtimes.length }}）</h3>
          <div v-for="rt in report.runtimes" :key="rt.key" class="row"><span :title="rt.display_name">{{ rt.display_name }}</span><small>{{ versionName(rt.version) }} · {{ rt.request_timeout_seconds }} 秒</small></div>
        </section>
        <button v-if="triggers.length" class="row link" @click="openTriggers">
          触发入口（{{ enabled.size }} / {{ triggers.length }}）<span :class="{problem: triggerIssues}">{{ triggerIssues ? triggerIssues + ' 项待处理' : '核对配置' }}</span><ChevronRight :size="16" />
        </button>
        <p v-if="triggers.some(t => t.trigger_kind === 'directory-poll' && enabled.has(t.key))">目录轮询首次启用可能再次处理已有文件。</p>
      </template>
      <template v-else-if="report">
        <div class="row">应用名称<strong :title="name">{{ name }}</strong></div>
        <div class="row">目标项目<span>{{ projectName || projectId }}</span></div>
        <div class="row">配置检查<span class="active">已通过</span></div>
        <div v-if="report.node_change_id" class="row">节点差异<span>已确认使用本机版本</span></div>
        <section><h3>导入后的状态</h3><p>运行实例已停止，触发入口已禁用。已有应用保持不变。</p></section>
      </template>
      <section v-if="report && !result && !showingTriggers && step !== 1">
        <h3>导入内容</h3>
        <div class="row">发布版本 <span>{{ report.versions.length }}</span></div>
        <div class="row">运行实例 <span>{{ report.runtimes.length }}</span></div>
        <div class="row">触发入口 <span>{{ enabled.size }}</span></div>
      </section>
    </div>
    <template #footer>
      <template v-if="result"><Button @click="close">完成</Button><Button variant="primary" @click="view">查看应用</Button></template>
      <template v-else-if="editing"><Button @click="editing = undefined">取消</Button><Button variant="primary" :loading="busy" @click="saveEdit">核对配置</Button></template>
      <template v-else-if="showingTriggers">
        <Button :disabled="busy" @click="discardChanges">返回</Button>
        <Button variant="primary" :loading="busy" @click="validate(false)">确认配置</Button>
      </template>
      <template v-else>
        <Button :disabled="busy || uncertain" @click="step ? step-- : close()">{{ step ? '上一步' : '取消' }}</Button>
        <Button variant="primary" :loading="busy" :disabled="!report || !name.trim()" @click="next">{{ uncertain ? '核对导入结果' : step === 2 ? '确认导入' : '下一步' }}</Button>
      </template>
    </template>
  </SideDrawer>
</template>

<script setup lang="ts">
import ChecksumButton from '@/shared/ui/components/ChecksumButton.vue'
import { computed, onBeforeUnmount, ref } from 'vue'
import { RouterLink, useRouter } from 'vue-router'
import { CheckCircle2, ChevronRight, FileArchive, X } from '@lucide/vue'
import Button from '@/shared/ui/components/Button.vue'
import SideDrawer from '@/shared/ui/components/SideDrawer.vue'
import SelectField from '@/shared/ui/components/Select.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import DeviceForm from '../project/DeviceForm.vue'
import { deviceDraft, listDevices, saveDevice, type Device, type Driver } from '../project/devices'
import type { AccessGrant, ConnectionSettings } from '../services/app-package.service'
import { ApiError, getErrorMessage } from '@/shared/api/error'
import { transferPackage, protocolName, getReceipt, type TriggerConfig, type ImportReport, type ImportResult } from '../services/app-package.service'

const props = defineProps<{ projectId: string; projectName?: string; file: File }>()
const emit = defineEmits<{ close: []; clear: []; done: [] }>()
const router = useRouter()
const controller = new AbortController()
onBeforeUnmount(() => controller.abort())
const step = ref(0)
const report = ref<ImportReport>()
const result = ref<ImportResult>()
const name = ref('')
const triggers = ref<TriggerConfig[]>([])
const enabled = ref(new Set<string>())
const mappings = ref<Record<string, string>>({})
const acceptedChanges = ref<string>()
const editing = ref<TriggerConfig>()
const showingTriggers = ref(false)
let beforeEdit: { rows: TriggerConfig[]; included: Set<string>; report?: ImportReport; mappings: Record<string, string> }
function openTriggers() {
  beforeEdit = { rows: triggers.value, included: new Set(enabled.value), report: report.value, mappings: { ...mappings.value } }
  showingTriggers.value = true
}
function discardChanges() {
  triggers.value = beforeEdit.rows
  enabled.value = beforeEdit.included
  report.value = beforeEdit.report
  mappings.value = beforeEdit.mappings
  error.value = ''
  showingTriggers.value = false
}
const busy = ref(false)
const uncertain = ref(false)
const error = ref('')
let operation = ''
const drivers = ref<Driver[]>([])
const drafts = ref<Record<string, Device>>({})
const approvals = ref<Record<string, string>>({})
const grants = ref<{device: Device; points: AccessGrant[]; inUse: boolean}[]>([])
const actionName = (key: string) => ({read:'读取',write:'写入',capture:'采集',latest:'最近帧'} as Record<string,string>)[key] ?? key
function locationName(value: string) {
  return value.replace(/^(draft|version-\d+) \/ /, (_, scope: string) =>
    (scope === 'draft' ? '应用草稿' : versionName(scope)) + ' / ')
}
function confirmDevice(key: string, checked: boolean) {
  if (checked) approvals.value[key] = JSON.stringify(drafts.value[key])
  else delete approvals.value[key]
}
function confirmed(key: string) {
  return !!approvals.value[key] && approvals.value[key] === JSON.stringify(drafts.value[key])
}
async function prepareDevices(data: ImportReport) {
  grants.value = []
  if (!data.private_devices?.length && !data.required_grants?.length) return
  const catalog = await listDevices(props.projectId, controller.signal)
  drivers.value = catalog.drivers
  for (const item of data.private_devices ?? []) drafts.value[item.key] ??= deviceDraft(item.settings)
  for (const row of catalog.devices) {
    const points = data.required_grants?.filter(g => g.device_id === row.device_id && g.revision === row.revision)
    if (points?.length) grants.value.push({ device: deviceDraft(row), points, inUse: !!row.runtime_ids.length })
  }
}
async function authorize(device: Device, points: AccessGrant[]) {
  const id = report.value?.target_application_id
  if (!id || busy.value) return
  busy.value = true
  try {
    const row = deviceDraft(device)
    for (const point of row.channels) {
      if (point.applications.length && !point.applications.includes(id) && points.some(p => p.channel === point.key))
        point.applications.push(id)
    }
    await saveDevice(props.projectId, row)
    await validate(false)
  } catch (e) { error.value = getErrorMessage(e) }
  finally { busy.value = false }
}
const jsonFields = [
  { key: 'input_binding_mapping', label: '输入绑定' }, { key: 'result_mapping', label: '输出映射' },
  { key: 'match_rule', label: '匹配规则' }, { key: 'transport_config', label: '其他协议参数' },
] as const
const jsonDraft = ref<Record<string,string>>({})
const explicitFields = ['bind_endpoint', 'directory_path', 'host', 'port']
const resultModes: Record<string, string> = {
  'sync-reply': '同步返回结果', 'accepted-then-query': '受理后查询', 'event-only': '仅发送事件',
}
function bindingSource(mapping: unknown) {
  if (mapping && typeof mapping === 'object') {
    if ('source' in mapping) return String(mapping.source)
    if ('value' in mapping) return '固定值'
  }
  return typeof mapping === 'string' ? mapping : '查看输入绑定'
}
const nodes = computed(() => {
  const rows = Object.values(report.value?.dependencies || {}).flat().filter(r => r.kind === 'node' || r.kind === 'pack')
  return [...new Map(rows.map(r => [r.name + r.version, r])).values()]
})
const generalIssues = computed(() => report.value?.issues.filter(i =>
  !i.key.startsWith('trigger-') && i.key !== 'nodes' && !(i.key === 'devices' && grants.value.length)
  && !report.value?.private_devices?.some(d => d.key === i.key) && !report.value?.resources.some(r => r.key === i.key)) ?? [])
const triggerIssues = computed(() => report.value?.issues.filter(i => enabled.value.has(i.key)).length || 0)
const versionName = (key: string) => report.value?.versions.find(v => v.key === key)?.display_version
  || report.value?.resources.find(r => r.key === key)?.name || report.value?.runtimes.find(r => r.key === key)?.display_name || key
// 同一版本可同时被草稿和多个发布节点使用，逐行显示各自的范围错误。
const issue = (key: string) => report.value?.issues.filter(i => i.key === key)
  .map(i => i.message.replace(/^(draft|version-\d+) \/ /, (_, scope: string) =>
    (scope === 'draft' ? '应用草稿' : versionName(scope)) + ' / ')).join('\n')
const resourceLabel = (kind: string) => ({deployment_instance_id: '模型部署', execution_policy_id: '执行策略', model_version_id: '模型版本', dataset_version_id: '数据集版本', model_build_id: '模型构建',
  job_id: '标注作业', annotation_version_id: '标注版本', dataset_id: '数据集', dataset_export_id: '数据集导出',
  runtime_id: '被调用实例', project_device: '项目设备', rule_id: '外部规则'} as Record<string,string>)[kind] || '固定资源'
function close() {
  if (result.value) emit('done')
  else emit('close')
}
function view() {
  if (result.value) void router.push('/workflows/apps/' + encodeURIComponent(result.value.application_id))
  close()
}
function edit(t: TriggerConfig) {
  error.value = ''
  editing.value = JSON.parse(JSON.stringify(t))
  for (const field of jsonFields) {
    const value = field.key === 'transport_config' ? Object.fromEntries(Object.entries(t.transport_config).filter(([k]) => !explicitFields.includes(k))) : t[field.key]
    jsonDraft.value[field.key] = JSON.stringify(value, null, 2)
  }
}
async function saveEdit() {
  const row = editing.value
  if (!row) return
  try {
    const kept = Object.entries(row.transport_config).filter(([k]) => explicitFields.includes(k))
    for (const { key } of jsonFields) {
      const value = JSON.parse(jsonDraft.value[key] || '{}')
      if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error()
      row[key] = key === 'transport_config' ? { ...value, ...Object.fromEntries(kept) } : value
    }
    triggers.value = triggers.value.map(t => t.key === row.key ? row : t)
    editing.value = undefined
    await validate(false, true)
  } catch { error.value = '请输入有效的 JSON 对象' }
}
function options() {
  const confirmed_devices: Record<string,ConnectionSettings> = {}
  for (const {key} of report.value?.private_devices ?? []) {
    if (!confirmed(key)) continue
    const {driver, connection, channels} = drafts.value[key]
    confirmed_devices[key] = {driver, connection, channels}
  }
  return { display_name: name.value.trim(), mappings: mappings.value, confirmed_devices, triggers: triggers.value.filter(t => enabled.value.has(t.key)),
    accepted_node_changes: acceptedChanges.value === report.value?.node_change_id ? acceptedChanges.value : undefined }
}
async function validate(advance: boolean, stay = false) {
  busy.value = true
  error.value = ''
  try {
    operation ||= Array.from(crypto.getRandomValues(new Uint8Array(16)), n => n.toString(16).padStart(2, '0')).join('')
    const data = await transferPackage(props.projectId, props.file, controller.signal, report.value ? options() : undefined, operation)
    if (!('issues' in data)) return
    if (!report.value) {
      name.value = data.display_name
      triggers.value = data.triggers
      enabled.value = new Set(data.triggers.map(t => t.key))
    }
    for (const resource of data.resources) {
      if (resource.selected) mappings.value[resource.key] = resource.selected
      else delete mappings.value[resource.key]
    }
    report.value = data
    await prepareDevices(data)
    if (data.node_change_id !== acceptedChanges.value) acceptedChanges.value = undefined
    if (advance && data.issues.some(i => i.key === 'nodes')) error.value = '请先核对并确认使用本机节点。'
    if (advance && data.private_devices?.some(item => !confirmed(item.key))) error.value = '请逐项确认独立连接和点位。'
    if (!stay) showingTriggers.value = false
    if (advance && !data.issues.length) step.value = 2
  } catch (e) { error.value = getErrorMessage(e) }
  finally { busy.value = false }
}
async function next() {
  if (busy.value) return
  if (!step.value) { step.value = 1; return }
  if (step.value === 1) return validate(true)
  busy.value = true
  error.value = ''
  try {
    const data = uncertain.value ? await getReceipt(props.projectId, operation, controller.signal)
      : await transferPackage(props.projectId, props.file, controller.signal, options(), operation, true)
    if ('state' in data && data.state === 'completed') result.value = data
    else if ('state' in data && data.state === 'failed') {
      uncertain.value = false
      operation = ''
      step.value = 1
      error.value = '导入失败，已清理本次创建的资源。请重新检查配置。'
    } else {
      uncertain.value = true
      error.value = '导入尚未完成，请稍后核对结果。操作号 ' + operation
    }
  } catch (e) {
    error.value = getErrorMessage(e)
    uncertain.value = true
    try {
      const receipt = await getReceipt(props.projectId, operation, controller.signal)
      if (receipt.state === 'completed') { result.value = receipt; error.value = '' }
      else if (receipt.state === 'failed') {
        operation = ''
        uncertain.value = false
        step.value = 1
        if (e instanceof ApiError && e.status === 409) {
          await validate(false)
          if (!error.value) error.value = getErrorMessage(e)
        }
      }
    } catch (lookup) {
      // 未登记的请求可用原操作号重试，避免网络断开后生成第二份应用。
      if (lookup instanceof ApiError && lookup.status === 404) {
        uncertain.value = false
        if (e instanceof ApiError && e.status === 409) {
          step.value = 1
          await validate(false)
          if (!error.value) error.value = getErrorMessage(e)
        } else if (e instanceof ApiError && [400, 413, 422].includes(e.status)) {
          step.value = 1
          operation = ''
        }
      }
      if (operation) error.value += ' · 操作号 ' + operation
    }
  } finally { busy.value = false }
}
void validate(false)
</script>

<style scoped>
.package-hashes { display: inline-flex; gap: 4px; align-items: center; flex-wrap: wrap; }
.transfer, section, label { display:grid; grid-template-columns:minmax(0,1fr); gap:12px; font-size:14px; }
.transfer { gap:18px; overflow-wrap:anywhere; }
.change { padding:6px 0; min-width:0; }
.change small { font-variant-numeric:tabular-nums; }
nav, .row, .trigger { display:flex; align-items:center; gap:10px; min-width:0; }
nav { justify-content:space-between; color:var(--am-text-muted); font-size:13px; }
.active, .success { color:var(--am-action-primary); font-weight:650; }
.success { text-align:center; padding:24px 0; }
.row > :last-child, .row > strong:last-child { margin-left:auto; max-width:75%; }
.row > span, small, strong { overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
h3, p { margin:0; font-size:14px; }
p, small { color:var(--am-text-muted); font-size:13px; }
section, .link { border-top:1px solid var(--am-border); padding-top:14px; }
button.link, .trigger button { padding:10px 0; border:0; background:none; color:inherit; text-align:left; cursor:pointer; }
button.link { border-block:1px solid var(--am-border); }
.link span { margin-left:auto; }
.trigger button { display:grid; gap:4px; min-width:0; flex:1; }
.trigger button:disabled { opacity:.55; }
.problem { color:var(--am-danger, #c34a43); font-size:13px; white-space:pre-line; }
label { gap:6px; }
input:not([type=checkbox]), textarea { width:100%; box-sizing:border-box; min-width:0; padding:8px 10px; background:var(--am-surface); color:var(--am-text); border:1px solid var(--am-border-strong); border-radius:var(--am-radius-sm); }
summary { cursor:pointer; font-weight:600; margin-bottom:8px; }
textarea { resize:vertical; font-size:13px; }
</style>
