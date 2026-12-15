<template>
  <ModelPickerDialogShell class="training-export-picker" :open="open" :loading="loading || namesLoading || reading || preparing" compact :title="title" :close-label="closeLabel"
    :list-title="zh ? '数据集' : 'Datasets'" :list-count="groups.length" :detail-title="zh ? '版本与导出' : 'Versions and exports'" @close="$emit('close')">
    <template #toolbar>
      <label class="input-with-icon training-export-picker__search">
        <Search :size="16" aria-hidden="true" />
        <input :disabled="preparing" :value="searchValue" :aria-label="searchLabel" :placeholder="searchLabel" @input="$emit('update:searchValue', ($event.target as HTMLInputElement).value)" />
      </label>
    </template>
    <template #list>
      <div class="training-export-picker__list">
        <p v-if="reading || namesLoading" class="training-export-picker__hint" role="status">{{ zh ? '正在读取数据集名称和版本…' : 'Loading dataset names and versions…' }}</p>
        <p v-else-if="readError" role="alert">{{ readError }} <Button size="sm" @click="loadVersions">{{ zh ? '重试' : 'Retry' }}</Button></p>
        <p v-else-if="namesError" class="training-export-picker__hint" role="status">
          {{ zh ? '部分数据集名称暂不可用。' : 'Some dataset names are unavailable.' }}
          <Button size="sm" variant="ghost" @click="$emit('retry-names')">{{ zh ? '重试' : 'Retry' }}</Button>
        </p>
        <p v-if="!groups.length && !namesLoading && !reading && !readError" class="training-export-picker__hint">
          {{ searchValue ? (zh ? '没有符合条件的数据集' : 'No matching datasets') : emptyTitle }}
        </p>
        <button v-for="group in groups" :key="group.id" class="training-export-picker__dataset" type="button"
          :disabled="preparing" :aria-pressed="group.id === selectedGroup?.id" @click="selectDataset(group)">
          <Database :size="17" aria-hidden="true" />
          <strong>{{ group.name }}</strong>
          <small>{{ group.versions.length || group.exports.length }} {{ group.versions.length ? (zh ? '个版本' : 'versions') : (zh ? '条导出' : 'exports') }}</small>
          <ChevronRight :size="16" aria-hidden="true" />
        </button>
      </div>
    </template>
    <template #detail>
      <div class="training-export-picker__list" v-if="selectedGroup">
        <fieldset class="training-export-picker__versions" :disabled="preparing">
          <legend>{{ selectedGroup.name }}</legend>
          <label v-for="version in unprepared" :key="version.dataset_version_id" class="training-export-picker__export"
            :class="{ 'is-selected': version === selectedVersion, 'is-disabled': !!versionIssue(version) }">
            <input type="radio" :name="radioName" :checked="version === selectedVersion" :disabled="!!versionIssue(version)"
              @change="chooseVersion(version)" />
            <span class="training-export-picker__export-copy">
              <strong>v{{ version.version_number }} · {{ count(version.sample_count) }} {{ zh ? '样本' : 'samples' }}</strong>
              <small>{{ versionIssue(version) || (zh ? '待准备训练数据' : 'Prepare training input') }}</small>
            </span>
          </label>
          <label v-for="item in selectedGroup.exports" :key="item.dataset_export_id" class="training-export-picker__export"
            :class="{ 'is-selected': item === selectedExport, 'is-disabled': !canUse(item) }">
            <input type="radio" :name="radioName" :checked="item === selectedExport" :disabled="!canUse(item)"
              @change="chooseExport(item)" />
            <span class="training-export-picker__export-copy">
              <strong>{{ versionLabel(item) }} · {{ datasetFormatLabel(item.format_id) }}</strong>
              <small>{{ count(item.sample_count) }} {{ zh ? '样本' : 'samples' }} · {{ formatSystemDateTime(item.created_at, 'minutes') }}</small>
            </span>
            <small :class="{ 'is-ready': canUse(item) }">{{ stateLabel(item) }}</small>
          </label>
        </fieldset>
        <section v-if="selectedVersion" class="training-export-picker__categories">
          <h3>{{ zh ? '训练输入格式' : 'Training format' }}</h3>
          <label v-for="format in supportedFormats" :key="format" class="training-export-picker__format">
            <input v-if="(supportedFormats?.length ?? 0) > 1" type="radio" v-model="formatId" :value="format" :disabled="preparing" />
            {{ datasetFormatLabel(format) }}
          </label>
          <p>{{ zh ? '训练 / 验证 / 测试' : 'Train / validation / test' }}　{{ ['train','val','test'].map(k => count(selectedVersion!.split_counts[k] || 0)).join(' / ') }}</p>
          <p>{{ zh ? '按原划分生成训练输入，完成后自动选中。' : 'Prepare and select this version with its original splits.' }}</p>
        </section>
        <section v-else-if="selectedExport" class="training-export-picker__categories">
          <h3>{{ zh ? '类别' : 'Classes' }} <small>{{ count(selectedExport.category_names.length) }}</small></h3>
          <ul v-if="selectedExport.category_names.length" class="training-export-picker__category-list" role="list">
            <li v-for="(name, index) in selectedExport.category_names" :key="index">{{ name }}</li>
          </ul>
          <p v-else>{{ zh ? '此导出没有类别' : 'This export has no classes' }}</p>
        </section>
      </div>
      <p v-else class="training-export-picker__hint">{{ zh ? '选择数据集以查看版本和已有导出。' : 'Select a dataset to see versions and exports.' }}</p>
    </template>
    <template #footer>
      <span v-if="prepareError" class="training-export-picker__error" role="alert">{{ prepareError }}</span>
      <Button @click="$emit('close')">{{ preparing ? (zh ? '后台继续' : 'Continue in background') : (zh ? '取消' : 'Cancel') }}</Button>
      <Button variant="primary" :loading="preparing" :disabled="loading || reading || preparing || !canApply" @click="applyExport">
        {{ preparing ? (zh ? '正在准备' : 'Preparing') : selectedVersion ? (zh ? '准备并使用' : 'Prepare and use') : applyLabel }}
      </Button>
    </template>
  </ModelPickerDialogShell>
</template>

<script setup lang="ts">
import { computed, onScopeDispose, ref, useId, watch } from 'vue'
import { ChevronRight, Database, Search } from '@lucide/vue'
import { useI18n } from 'vue-i18n'
import { datasetFormatLabel } from '@/modules/datasets/dataset-workspace'
import type { DatasetExportSummary } from '@/modules/datasets/services/dataset.service'
import { listDatasetVersionPage, type DatasetVersion } from '@/modules/datasets/services/dataset-workspace.service'
import { usableTrainingExport } from '@/modules/datasets/training-export'
import { completeVersionExport, prepareTrainingInput } from '../training-dataset-input'
import { formatSystemDateTime } from '@/shared/formatters/date-time'
import Button from '@/shared/ui/components/Button.vue'
import ModelPickerDialogShell from '@/shared/ui/components/ModelPickerDialogShell.vue'

interface DatasetGroup { id: string; name: string; exports: DatasetExportSummary[]; versions: DatasetVersion[] }

const props = defineProps<{
  open: boolean
  projectId?: string
  taskType?: string
  canExport?: boolean
  loading: boolean
  namesLoading: boolean
  namesError: boolean
  title: string
  closeLabel: string
  searchValue: string
  applyLabel: string
  emptyTitle: string
  exports: DatasetExportSummary[]
  selectedExportId: string | null
  supportedFormats?: string[]
}>()

const emit = defineEmits<{
  close: []
  'update:searchValue': [value: string]
  'select-export': [datasetExportId: string]
  'apply-export': [datasetExport: DatasetExportSummary]
  'retry-names': []
}>()

const { locale } = useI18n()
const zh = computed(() => locale.value.startsWith('zh'))
const searchLabel = computed(() => zh.value ? '搜索数据集名称、版本或类别' : 'Search dataset names, versions, or classes')
const radioName = useId()

function versionLabel(item: DatasetExportSummary): string {
  return item.version_number ? `v${item.version_number}` : zh.value ? '版本未登记' : 'Unnumbered version'
}

const canUse = (item: DatasetExportSummary) => usableTrainingExport(item, props.supportedFormats)

function stateLabel(item: DatasetExportSummary): string {
  if (item.metadata?.files_cleaned_at) return zh.value ? '文件已清理' : 'Files cleaned'
  if (!item.manifest_object_key?.trim()) return zh.value ? '缺少导出清单' : 'Manifest missing'
  if (!usableTrainingExport(item)) return zh.value ? '缺少训练集' : 'No training split'
  if (!canUse(item)) return zh.value ? '格式不兼容' : 'Incompatible format'
  return zh.value ? '已完成' : 'Completed'
}

function count(value: number): string {
  return value.toLocaleString(locale.value)
}

const versions = ref<DatasetVersion[]>([])
const reading = ref(false), preparing = ref(false)
const readError = ref(''), prepareError = ref('')
const versionId = ref(''), formatId = ref('')
let controller = new AbortController()
onScopeDispose(() => controller.abort())

async function loadVersions() {
  controller.abort()
  controller = new AbortController()
  const { signal } = controller
  const { projectId, taskType } = props
  versions.value = []
  versionId.value = readError.value = prepareError.value = ''
  formatId.value = props.supportedFormats?.[0] ?? ''
  preparing.value = reading.value = false
  if (!props.open || !projectId || !taskType) return
  reading.value = true
  try {
    const rows: DatasetVersion[] = []
    while (true) {
      const page = await listDatasetVersionPage({ project_id: projectId, task_type: taskType, offset: rows.length, limit: 100 }, signal)
      if (signal.aborted) return
      rows.push(...page.items)
      if (!page.items.length || rows.length >= page.total) break
    }
    versions.value = rows.filter(v => v.project_id === projectId && v.task_type === taskType)
  } catch (error) {
    if (!signal.aborted) readError.value = error instanceof Error ? error.message : (zh.value ? '读取版本失败' : 'Failed to load versions')
  } finally {
    if (!signal.aborted) reading.value = false
  }
}
watch(() => [props.open, props.projectId, props.taskType, props.supportedFormats?.join(',')], loadVersions, { immediate: true })

function versionIssue(version: DatasetVersion) {
  if (!version.sample_count || !version.split_counts.train) return zh.value ? '缺少训练样本' : 'No training samples'
  if (version.availability && version.availability.state !== 'available')
    return version.availability.reason || (zh.value ? '版本文件不可用' : 'Version unavailable')
  if (!props.supportedFormats?.length) return zh.value ? '当前模型未提供训练格式' : 'No compatible format'
  if (!props.canExport) return zh.value ? '准备新版本需要数据集写入权限' : 'Dataset write access required'
  return ''
}

const groups = computed(() => {
  const grouped = new Map<string, DatasetGroup>()
  const terms = props.searchValue.trim().toLocaleLowerCase(locale.value).split(/\s+/).filter(Boolean)
  const names = new Map(props.exports.filter(item => item.display_name).map(item => [item.dataset_id, item.display_name!]))
  const identities = new Map(versions.value.map(v => [v.dataset_version_id, v]))
  for (const version of versions.value) {
    const id = version.dataset_id, name = version.display_name
    names.set(id, name)
    const searchable = [name, id, version.dataset_version_id].join(' ').toLocaleLowerCase(locale.value)
    if (!terms.every(term => /^v\d+$/.test(term) ? term === `v${version.version_number}` : searchable.includes(term))) continue
    if (!grouped.has(id)) grouped.set(id, { id, name, exports: [], versions: [] })
    grouped.get(id)!.versions.push(version)
  }
  for (const item of props.exports) {
    if ((props.projectId && item.project_id !== props.projectId) || (props.taskType && item.task_type !== props.taskType)) continue
    const version = identities.get(item.dataset_version_id)
    const number = version?.version_number ?? item.version_number
    const name = names.get(item.dataset_id) || item.package_file_name || (zh.value ? '数据集名称暂不可用' : 'Dataset name unavailable')
    const searchable = [name, datasetFormatLabel(item.format_id), item.format_id, item.dataset_export_id,
      item.dataset_id, item.dataset_version_id, ...item.category_names].join(' ').toLocaleLowerCase(locale.value)
    if (!terms.every(term => /^v\d+$/.test(term) ? term === `v${number}` : searchable.includes(term))) continue
    let group = grouped.get(item.dataset_id)
    if (!group) {
      group = { id: item.dataset_id, name, exports: [], versions: [] }
      grouped.set(group.id, group)
    }
    group.exports.push(version ? { ...item, display_name: name, version_number: number } : item)
  }
  return [...grouped.values()]
})

const selectedGroup = computed(() => groups.value.find(group => versionId.value
  ? group.versions.some(v => v.dataset_version_id === versionId.value)
  : group.exports.some(item => item.dataset_export_id === props.selectedExportId)) ?? groups.value[0])
const unprepared = computed(() => {
  const group = selectedGroup.value
  if (!group) return []
  return group.versions.filter(v => !group.exports.some(e => canUse(e) && completeVersionExport(e, v)))
})
const selectedVersion = computed(() => {
  const chosen = unprepared.value.find(v => v.dataset_version_id === versionId.value)
  if (chosen || selectedGroup.value?.exports.some(e => e.dataset_export_id === props.selectedExportId)) return chosen
  const latest = selectedGroup.value?.versions[0]
  return latest && unprepared.value.includes(latest) && !versionIssue(latest) ? latest : undefined
})
function preferredExport(group: DatasetGroup) {
  const latest = group.versions[0]
  return (latest && group.exports.find(e => canUse(e) && completeVersionExport(e, latest)))
    ?? group.exports.find(canUse) ?? group.exports[0]
}
const selectedExport = computed(() => {
  const group = selectedGroup.value
  if (!group || selectedVersion.value) return
  return group.exports.find(item => item.dataset_export_id === props.selectedExportId) ?? preferredExport(group)
})
const canApply = computed(() => selectedVersion.value ? !versionIssue(selectedVersion.value) && !!formatId.value
  : !!selectedExport.value && canUse(selectedExport.value))

function chooseVersion(version: DatasetVersion) {
  prepareError.value = ''
  versionId.value = version.dataset_version_id
  emit('select-export', '')
}
function chooseExport(item: DatasetExportSummary) {
  prepareError.value = versionId.value = ''
  emit('select-export', item.dataset_export_id)
}
function selectDataset(group: DatasetGroup) {
  if (group === selectedGroup.value) return
  const latest = group.versions[0]
  const ready = preferredExport(group)
  if (latest && (!ready || (!versionIssue(latest) && !(canUse(ready) && completeVersionExport(ready, latest))))) chooseVersion(latest)
  else if (ready) chooseExport(ready)
}
async function applyExport() {
  if (preparing.value || reading.value || props.loading || !canApply.value) return
  const version = selectedVersion.value
  if (!version) {
    if (selectedExport.value) emit('apply-export', selectedExport.value)
    return
  }
  preparing.value = true
  prepareError.value = ''
  const { signal } = controller
  try {
    const item = await prepareTrainingInput(version, formatId.value, signal, zh.value)
    if (!signal.aborted) emit('apply-export', { ...item, display_name: version.display_name, version_number: version.version_number })
  } catch (error) {
    if (!signal.aborted) prepareError.value = error instanceof Error ? error.message : (zh.value ? '准备失败，请重试' : 'Preparation failed. Retry.')
  } finally {
    if (!signal.aborted) preparing.value = false
  }
}
</script>

<style scoped>
.training-export-picker :deep(.model-picker-shell) { height:auto; min-height:min(460px,calc(100dvh - 36px)); max-height:min(680px,calc(100dvh - 36px)); }
.training-export-picker__search { width:100%; }
.training-export-picker__format { display:flex; gap:8px; align-items:center; font-size:13px; }
.training-export-picker__error { flex:1; min-width:0; overflow-wrap:anywhere; font-size:12px; color:var(--am-danger-text); }
.training-export-picker__list { display:grid; align-content:start; gap:8px; min-height:0; min-width:0; padding:2px 5px 2px 2px; overflow:auto; overscroll-behavior:contain; scrollbar-gutter:stable; }
.training-export-picker__dataset,.training-export-picker__export { display:flex; align-items:center; gap:10px; min-width:0; padding:10px 12px; border:1px solid var(--am-border); border-radius:6px; background:var(--am-surface); color:var(--am-text); text-align:start; cursor:pointer; }
.training-export-picker__dataset strong,.training-export-picker__export-copy { flex:1; min-width:0; overflow-wrap:anywhere; }
.training-export-picker__dataset svg,.training-export-picker__export input { flex:none; }
.training-export-picker__dataset:hover,.training-export-picker__export:not(.is-disabled):hover { background:var(--am-hover-surface); }
.training-export-picker__dataset[aria-pressed='true'],.training-export-picker__export.is-selected { border-color:var(--am-action-primary); background:var(--am-row-selected); }
.training-export-picker__dataset small,.training-export-picker__export small,.training-export-picker__hint { color:var(--am-text-muted); }
.training-export-picker__export-copy { display:grid; gap:3px; }
.training-export-picker__export input { accent-color:var(--am-action-primary); }
.training-export-picker__export.is-disabled { cursor:not-allowed; }
.training-export-picker__export .is-ready { color:var(--am-success-text); }
.training-export-picker__versions { display:grid; gap:8px; padding:0; margin:0; border:0; min-inline-size:0; }
.training-export-picker__versions legend { margin-block-end:8px; color:var(--am-text-strong); font-weight:600; overflow-wrap:anywhere; }
.training-export-picker__categories { display:grid; gap:8px; min-width:0; padding-block:10px 2px; border-block-start:1px solid var(--am-border); }
.training-export-picker__categories h3,.training-export-picker__categories p { margin:0; }
.training-export-picker__categories h3 { display:flex; align-items:center; gap:8px; font-size:14px; }
.training-export-picker__categories h3 small { color:var(--am-text-muted); font-weight:500; }
.training-export-picker__categories p { color:var(--am-text-muted); }
.training-export-picker__category-list { display:flex; flex-wrap:wrap; gap:6px; min-width:0; padding:0; margin:0; list-style:none; }
.training-export-picker__category-list li { max-width:100%; padding:4px 8px; border:1px solid var(--am-border); border-radius:5px; background:var(--am-surface); color:var(--am-text); font-size:13px; overflow-wrap:anywhere; }
.training-export-picker__hint { margin:0; padding:8px 10px; overflow-wrap:anywhere; }
@media (max-width:960px) { .training-export-picker__list { max-height:260px; } }
</style>
