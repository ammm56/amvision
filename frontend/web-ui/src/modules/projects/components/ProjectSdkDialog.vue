<template>
  <ConfirmDialog :title="text(selecting ? 'selectRange' : 'sdk')" size="wide" panel-class="sdk-dialog" scroll-body allow-close-while-busy :confirm-label="text(selecting ? 'applySelection' : 'download')" :cancel-label="text('close')" confirm-variant="primary" :busy="blockingBusy" :confirm-disabled="requestBusy || !resourcesReady || (!selecting && (!preview?.files.length || !previewIsCurrent))" @cancel="close" @confirm="selecting ? refreshPreview() : download()">
    <template #leading-actions>
      <Button v-if="selecting" :disabled="requestBusy || !preview" @click="returnPreview">{{ text('returnPreview') }}</Button>
      <span v-else role="status" class="sdk-progress">{{ requestBusy ? text(generating ? 'sdkGenerating' : 'sdkReading') : '' }}<span v-if="generating"> {{ text('sdkClosedNote') }}</span></span>
    </template>
    <InlineError v-if="error" :message="error" />
    <Button v-if="error" :disabled="requestBusy" @click="initialize">{{ text('refresh') }}</Button>
    <template v-if="selecting">
      <div class="sdk-range-heading">
        <div><small>{{ text('name') }}</small><strong>{{ projectName(project) }}</strong></div>
        <SearchField v-model="query" :placeholder="text('searchResources')" :aria-label="text('searchResources')" class="sdk-search" />
      </div>
      <div class="sdk-selection-tools"><span>{{ text('selected') }} {{ selectedCount }}</span><Button size="sm" variant="ghost" @click="toggleVisible(true)">{{ text('selectVisible') }}</Button><Button size="sm" variant="ghost" @click="toggleVisible(false)">{{ text('unselect') }}</Button></div>
      <div class="sdk-paged-panel">
        <div ref="resourceScroll" class="sdk-resource-list sdk-list-scroll" tabindex="0" role="region" :aria-label="text('range')">
          <template v-for="group in resourceGroups" :key="group.kind">
            <h4 v-if="group.items.length" class="sdk-group-heading">{{ group.label }} <span>{{ group.selected }} / {{ group.total }}</span></h4>
            <label v-for="resource in group.items" :key="resource.id" class="sdk-resource">
              <input type="checkbox" :checked="selected.has(resource.id) || requiredRuntimes.has(resource.id)" :disabled="requiredRuntimes.has(resource.id)" @change="toggle(resource.id, ($event.target as HTMLInputElement).checked)" />
              <span><strong>{{ resource.name }}</strong><small>{{ resource.id }}</small><small v-if="requiredRuntimes.has(resource.id)">{{ text('dependency') }}</small></span>
              <span class="resource-kind">{{ resource.kind === 'runtime' ? 'Runtime' : resource.kind === 'trigger' ? 'Trigger' : text('deployments') }}</span>
            </label>
          </template>
          <p v-if="!visibleResources.length" class="sdk-empty sdk-note">{{ text(query ? 'noMatchesResources' : 'noResources') }} <Button v-if="query" size="sm" @click="query = ''">{{ text('clear') }}</Button></p>
        </div>
        <PaginationControls v-if="visibleResources.length" :offset="resourceOffset" :limit="resourceLimit" :page-sizes="[20, 50, 100]" :item-count="pageResources.length" :total-count="visibleResources.length" :has-more="resourceOffset + resourceLimit < visibleResources.length" @previous="resourceOffset -= resourceLimit" @next="resourceOffset += resourceLimit" @go="resourceOffset = $event" @update:limit="resourceLimit = $event; resourceOffset = 0" />
      </div>
    </template>
    <template v-else>
      <div class="sdk-summary">
        <dl class="sdk-heading">
          <div><dt>{{ text('name') }}</dt><dd>{{ projectName(project) }}</dd></div>
          <div><dt>{{ text('server') }}</dt><dd>{{ preview?.base_api_url || '—' }}</dd></div>
        </dl>
        <div v-if="preview" class="sdk-counts"><span>Workflow Runtime <strong>{{ preview.workflow_runtime_count }}</strong></span><span>Trigger <strong>{{ preview.trigger_source_count }}</strong></span><span>{{ text('models') }} <strong>{{ preview.model_deployment_count }}</strong></span></div>
      </div>
      <div class="sdk-settings">
        <div class="sdk-section-heading">
          <h3>{{ text('range') }}</h3>
          <p v-if="resourcesReady" class="sdk-note">{{ !selectedCount ? text('noResources') : selectedCount === resources.length ? text('allResources') : `${text('selected')} ${selectedCount}` }}</p>
          <Button size="sm" :disabled="requestBusy || !resourcesReady" @click="selecting = true">{{ text('adjust') }}</Button>
        </div>
        <div class="sdk-options">
          <label><input v-model="includeDisabled" :disabled="blockingBusy" type="checkbox" @change="refreshPreview" />{{ text('disabledTriggers') }}</label>
          <label><input v-model="includeToken" :disabled="blockingBusy" type="checkbox" @change="refreshPreview" />{{ text('token') }}</label>
          <label class="sdk-model-mode">{{ text('modelMode') }}<SelectField v-model="modelMode" floating :aria-label="text('modelMode')" :disabled="blockingBusy" :options="modeOptions" @update:model-value="refreshPreview" /></label>
        </div>
      </div>
      <div v-if="resourcesReady && !resources.length" class="project-actions"><Button v-if="canOpenApps" @click="openResource('/workflows/apps')">{{ text('openApps') }}</Button><Button v-if="canOpenDeployments" @click="openResource('/deployments')">{{ text('openDeployments') }}</Button></div>
      <h3 class="sdk-files-heading">{{ text('files') }}</h3>
      <div class="sdk-paged-panel">
        <div ref="fileScroll" class="sdk-files-scroll sdk-list-scroll" tabindex="0" role="region" :aria-label="text('files')" :aria-busy="requestBusy">
          <ResourceTable v-if="pageFiles.length" class="sdk-files-table" :label="text('files')">
            <thead><tr><th scope="col">{{ text('filePath') }}</th><th scope="col" class="sdk-file-count">{{ text('configurationCount') }}</th></tr></thead>
            <tbody><tr v-for="file in pageFiles" :key="file.path" class="sdk-file"><td><div class="sdk-file-path"><FileText :size="16" aria-hidden="true" /><span :title="file.path">{{ file.path }}</span></div></td><td class="sdk-file-count">{{ file.count }}</td></tr></tbody>
          </ResourceTable>
          <p v-else class="sdk-empty sdk-note">{{ text(requestBusy ? 'loading' : 'noResources') }}</p>
          <div v-if="preview?.warnings.length" class="sdk-notices">
            <p v-for="warning in preview?.warnings" :key="warning" class="sdk-warning">{{ warning }}</p>
          </div>
        </div>
        <PaginationControls v-if="preview?.files.length" :offset="fileOffset" :limit="fileLimit" :page-sizes="[20, 50, 100]" :item-count="pageFiles.length" :total-count="preview.files.length" :has-more="fileOffset + fileLimit < preview.files.length" :disabled="busy" @previous="fileOffset -= fileLimit" @next="fileOffset += fileLimit" @go="fileOffset = $event" @update:limit="fileLimit = $event; fileOffset = 0" />
      </div>
    </template>
  </ConfirmDialog>
</template>
<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { useProjectStore } from '@/app/stores/project.store'
import { useSessionStore } from '@/app/stores/session.store'
import { useFeedbackStore } from '@/app/stores/feedback.store'
import { canAccessPath } from '@/platform/auth/page-access'
import { FileText } from '@lucide/vue'
import type { ProjectCatalogItem } from '@/shared/contracts'
import { downloadSdkConfigPackage, listSdkResources, previewSdkConfigPackage, type SdkResource, type SdkConfigPackagePreview } from '../services/project.service'
import { projectError, projectName, useProjectText } from '../project-workspace'
import ConfirmDialog from '@/shared/ui/components/ConfirmDialog.vue'
import Button from '@/shared/ui/components/Button.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import PaginationControls from '@/shared/ui/components/PaginationControls.vue'
import SelectField from '@/shared/ui/components/Select.vue'
import SearchField from '@/shared/ui/components/SearchField.vue'
import ResourceTable from '@/shared/ui/data-display/ResourceTable.vue'
const props = defineProps<{ project: ProjectCatalogItem }>()
const emit = defineEmits<{ close: [] }>()
const text = useProjectText()
const feedback = useFeedbackStore()
const router = useRouter(), store = useProjectStore(), session = useSessionStore()
const canOpenApps = computed(() => canAccessPath(session.currentUser, '/workflows/apps') && session.hasScopes(['workflows:read']))
const canOpenDeployments = computed(() => canAccessPath(session.currentUser, '/deployments') && session.hasScopes(['models:read']))
function openResource(path: string) { if (!canAccessPath(session.currentUser, path)) return; store.selectedProjectId = props.project.project_id; store.selectedSummary = null; close(); void router.push(path) }
const resources = ref<SdkResource[]>([]), selected = ref(new Set<string>()), query = ref(''), selecting = ref(false)
const busy = ref(false), error = ref(''), preview = ref<SdkConfigPackagePreview | null>(null), includeToken = ref(true), includeDisabled = ref(true)
const generating = ref(false)
const previewLoading = ref(false)
const requestBusy = computed(() => busy.value || previewLoading.value)
// 已有预览时只更新数据，保持配置区可操作，不触发整个对话框的禁用和焦点切换。
const blockingBusy = computed(() => busy.value || (previewLoading.value && (selecting.value || !preview.value)))
let previewRequest: AbortController | undefined
const resourcesReady = ref(false), resourceOffset = ref(0), resourceLimit = ref(50), fileOffset = ref(0), fileLimit = ref(20)
const resourceScroll = ref<HTMLElement | null>(null), fileScroll = ref<HTMLElement | null>(null)
const pageFiles = computed(() => preview.value?.files.slice(fileOffset.value, fileOffset.value + fileLimit.value) ?? [])
// 翻页和修改每页数量后，从当前页第一项开始浏览；分页栏保持固定。
watch([resourceOffset, resourceLimit], () => { if (resourceScroll.value) resourceScroll.value.scrollTop = 0 }, { flush: 'post' })
watch([fileOffset, fileLimit], () => { if (fileScroll.value) fileScroll.value.scrollTop = 0 }, { flush: 'post' })
const controller = new AbortController()
watch(query, () => { resourceOffset.value = 0 })
let appliedSelection = new Set<string>(), active = true
function close() { active = false; controller.abort(); emit('close') }
// 子视图替换会移除触发按钮，显式把键盘焦点交给新视图。
watch(selecting, value => {
  document.querySelector<HTMLElement>(value ? '.sdk-search input' : '.sdk-dialog [data-confirm-cancel]')?.focus()
}, { flush: 'post' })
const modelMode = ref('sync'), previewInput = ref('')
const modeOptions = computed(() => [{ value: 'sync', label: text('sync') }, { value: 'async', label: text('async') }, { value: 'both', label: text('both') }])
const previewIsCurrent = computed(() => previewInput.value === JSON.stringify(input()))
function returnPreview() { selected.value = new Set(appliedSelection); selecting.value = false }
const requiredRuntimes = computed(() => new Set(resources.value.filter(item => item.kind === 'trigger' && selected.value.has(item.id)).map(item => item.runtime_id!)))
const effectiveSelected = computed(() => new Set([...selected.value, ...requiredRuntimes.value]))
const selectedCount = computed(() => effectiveSelected.value.size)
const visibleResources = computed(() => resources.value.filter(item => `${item.name} ${item.id}`.toLocaleLowerCase().includes(query.value.trim().toLocaleLowerCase())))
const pageResources = computed(() => visibleResources.value.slice(resourceOffset.value, resourceOffset.value + resourceLimit.value))
const resourceGroups = computed(() => (['runtime', 'trigger', 'deployment'] as const).map(kind => ({ kind, label: kind === 'runtime' ? 'Workflow Runtime' : kind === 'trigger' ? 'Trigger' : text('deployments'), items: pageResources.value.filter(item => item.kind === kind), total: resources.value.filter(item => item.kind === kind).length, selected: resources.value.filter(item => item.kind === kind && effectiveSelected.value.has(item.id)).length })))
function toggle(id: string, checked: boolean) { const next = new Set(selected.value); checked ? next.add(id) : next.delete(id); selected.value = next }
function toggleVisible(checked: boolean) { for (const item of pageResources.value) toggle(item.id, checked) }
function input() { return { include_access_token: includeToken.value, include_disabled_trigger_sources: includeDisabled.value,
  model_runtime_modes: (modelMode.value === 'both' ? ['sync', 'async'] : [modelMode.value]) as Array<'sync' | 'async'>,
  runtime_ids: selected.value.size === resources.value.length ? undefined : resources.value.filter(item => item.kind === 'runtime' && effectiveSelected.value.has(item.id)).map(item => item.id),
  trigger_source_ids: selected.value.size === resources.value.length ? undefined : resources.value.filter(item => item.kind === 'trigger' && selected.value.has(item.id)).map(item => item.id),
  deployment_ids: selected.value.size === resources.value.length ? undefined : resources.value.filter(item => item.kind === 'deployment' && selected.value.has(item.id)).map(item => item.id) } }
async function refreshPreview() {
  if (busy.value || !resourcesReady.value) return
  // 连续修改配置时取消旧读取，迟到结果不能覆盖最新选择。
  previewRequest?.abort()
  const currentRequest = new AbortController()
  previewRequest = currentRequest
  previewLoading.value = true; error.value = ''
  const request = input()
  const fromSelection = selecting.value
  previewInput.value = ''
  try {
    const next = await previewSdkConfigPackage(props.project.project_id, request, AbortSignal.any([controller.signal, currentRequest.signal]))
    if (!active || previewRequest !== currentRequest) return
    preview.value = next
    // 配置切换保留当前页；范围改变或文件减少导致页码越界时才调整。
    const lastOffset = Math.floor(Math.max(0, next.files.length - 1) / fileLimit.value) * fileLimit.value
    fileOffset.value = fromSelection ? 0 : Math.min(fileOffset.value, lastOffset)
    previewInput.value = JSON.stringify(request)
    appliedSelection = new Set(selected.value)
    selecting.value = false
  } catch (e) {
    if (active && previewRequest === currentRequest && !currentRequest.signal.aborted) error.value = projectError(e)
  } finally {
    if (previewRequest === currentRequest) {
      previewLoading.value = false
      previewRequest = undefined
    }
  }
}
async function download() {
  if (requestBusy.value || !preview.value || !previewIsCurrent.value) return
  busy.value = true; generating.value = true; error.value = ''
  try {
    const result = await downloadSdkConfigPackage(props.project.project_id, { ...input(), expected_revision: preview.value.configuration_revision }, controller.signal)
    if (!active) return
    const url = URL.createObjectURL(result.blob), link = document.createElement('a')
    link.href = url; link.download = result.fileName || preview.value.package_name
    try {
      link.click()
      // 只能确认已交给浏览器下载，不能确认文件已保存到用户磁盘。
      feedback.info(text('downloadStarted'))
    } finally { setTimeout(() => URL.revokeObjectURL(url), 1000) }
  } catch (e) { if (active) { error.value = projectError(e); selecting.value = true } } finally { busy.value = false; generating.value = false }
}
async function initialize() {
  busy.value = true; error.value = ''; resourcesReady.value = false
  try { const next = await listSdkResources(props.project.project_id, controller.signal); if (!active) return; const available = new Set(next.map(item => item.id)); selected.value = resources.value.length ? new Set([...selected.value].filter(id => available.has(id))) : available; resources.value = next; resourcesReady.value = true; resourceOffset.value = 0; busy.value = false; await refreshPreview() }
  catch (e) { error.value = projectError(e); selecting.value = true } finally { busy.value = false }
}
onMounted(initialize)
onBeforeUnmount(() => { active = false; controller.abort() })
</script>
<style scoped>
:deep(.sdk-dialog) {
  width: min(780px, calc(100vw - 64px));
  height: min(640px, calc(100dvh - 80px));
  max-height: calc(100dvh - 80px);
  gap: var(--am-space-md);
  overflow: hidden;
}

:deep(.sdk-dialog .confirm-dialog__content) {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-height: 0;
  padding: 0;
  gap: var(--am-space-md);
  overflow: hidden;
}

:deep(.sdk-dialog .confirm-dialog__content) > :not(.sdk-paged-panel) { flex-shrink: 0; }
:deep(.sdk-dialog .confirm-dialog__actions) { gap: var(--am-space-sm); }
:deep(.sdk-dialog .confirm-dialog__leading-actions) { display: flex; align-items: center; min-width: 0; }
.sdk-progress { color: var(--am-text-muted); font-size: 13px; line-height: 1.6; }

.sdk-summary { display: grid; gap: var(--am-space-md); padding-bottom: var(--am-space-md); border-bottom: 1px solid var(--am-border); }
.sdk-heading { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: var(--am-space-lg); margin: 0; }
.sdk-heading > div,.sdk-range-heading > div:first-child { display: grid; min-width: 0; gap: 4px; }
.sdk-heading dt,.sdk-range-heading small { color: var(--am-text-muted); font-size: 12px; }
.sdk-heading dd { margin: 0; font-size: 14px; overflow-wrap: anywhere; }
.sdk-heading > div:first-child dd { font-weight: 600; }
.sdk-counts { display: flex; flex-wrap: wrap; gap: 8px 28px; color: var(--am-text-muted); font-size: 13px; }
.sdk-counts > span { display: inline-flex; align-items: baseline; gap: var(--am-space-sm); }
.sdk-counts strong { color: var(--am-text-strong); font-size: 16px; font-variant-numeric: tabular-nums; }

.sdk-settings { display: grid; gap: var(--am-space-md); padding-bottom: var(--am-space-md); border-bottom: 1px solid var(--am-border); }
.sdk-section-heading,.sdk-selection-tools { display: flex; flex-wrap: wrap; align-items: center; gap: var(--am-space-sm); }
.sdk-section-heading h3,.sdk-files-heading { margin: 0; font-size: 14px; font-weight: 600; }
.sdk-section-heading > .ui-button { margin-inline-start: auto; }
.sdk-options { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 20px; font-size: 13px; }
.sdk-options label { display: flex; align-items: center; gap: var(--am-space-sm); }
.sdk-options input,.sdk-resource input { flex: none; margin: 0; }
.sdk-model-mode { margin-inline-start: auto; }
.sdk-options .ui-select { width: 140px; }

.sdk-paged-panel { display: flex; flex: 1; flex-direction: column; gap: var(--am-pagination-gap); min-width: 0; min-height: 0; overflow: hidden; }
.sdk-paged-panel > :deep(.pagination-controls) { flex-shrink: 0; margin: 0; }
.sdk-list-scroll { flex: 1; min-height: 0; overflow: auto; overscroll-behavior: contain; border: 1px solid var(--am-border); border-radius: var(--am-radius-md); background: var(--am-surface); }
.sdk-list-scroll:focus-visible { outline: 2px solid var(--am-focus-ring); outline-offset: -2px; }
.sdk-files-table { overflow: visible; border: 0; border-radius: 0; }
.sdk-files-table :deep(table) { width: 100%; min-width: 0; table-layout: fixed; }
.sdk-files-table :deep(thead) { position: sticky; top: 0; z-index: 1; background: var(--am-surface); }
.sdk-files-table .sdk-file-count { width: 100px; text-align: right; font-variant-numeric: tabular-nums; }
.sdk-file-path { display: flex; align-items: center; gap: 10px; min-width: 0; }
.sdk-file-path svg { flex: none; color: var(--am-text-muted); }
.sdk-file-path span { min-width: 0; overflow-wrap: anywhere; }
.sdk-notices { display: grid; gap: var(--am-space-sm); padding: var(--am-space-md); border-top: 1px solid var(--am-border); }
.sdk-note,.sdk-warning { margin: 0; font-size: 13px; line-height: 1.6; }
.sdk-note,.resource-kind,.sdk-resource small { color: var(--am-text-muted); }
.sdk-warning { color: var(--am-warning-icon); }
.sdk-empty { display: flex; justify-content: center; align-items: center; flex-wrap: wrap; gap: var(--am-space-sm); padding: 32px 16px; }

.sdk-range-heading { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); align-items: center; gap: var(--am-space-lg); }
.sdk-range-heading strong { font-size: 14px; overflow-wrap: anywhere; }
.sdk-search { width: 100%; min-width: 0; }
.sdk-selection-tools > span { margin-inline-end: auto; font-size: 13px; }
.sdk-group-heading { display: flex; justify-content: space-between; margin: 0; padding: 10px 14px; border-bottom: 1px solid var(--am-border); font-size: 13px; font-weight: 600; color: var(--am-text-muted); background: var(--am-surface-raised); }
.sdk-resource { display: flex; align-items: center; gap: var(--am-space-md); padding: 12px 14px; border-bottom: 1px solid var(--am-border); }
.sdk-resource:hover { background: var(--am-row-hover); }
.sdk-resource > span:first-of-type { display: grid; gap: 4px; min-width: 0; flex: 1; }
.sdk-resource strong { font-size: 14px; font-weight: 500; overflow-wrap: anywhere; }
.sdk-resource small { font-size: 12px; overflow-wrap: anywhere; }
.resource-kind { flex: none; font-size: 12px; }

@media (max-width: 700px) {
  .sdk-heading { gap: var(--am-space-sm); }
  .sdk-counts { column-gap: var(--am-space-lg); }
  .sdk-model-mode { margin-inline-start: 0; }
  .sdk-range-heading { grid-template-columns: minmax(0, 1fr); gap: var(--am-space-sm); }
}

@media (max-height: 800px) {
  :deep(.sdk-dialog),:deep(.sdk-dialog .confirm-dialog__content),.sdk-summary,.sdk-settings { gap: var(--am-space-sm); }
  .sdk-summary,.sdk-settings { padding-bottom: var(--am-space-sm); }
}
</style>
