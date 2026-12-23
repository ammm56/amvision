<template>
  <section ref="pageSection" class="page-stack custom-node-catalog-page paged-workbench">
    <div class="custom-node-catalog__navigation">
      <TabList
        class="custom-node-catalog__tabs"
        variant="underline"
        :model-value="activeTab"
        :tabs="tabs"
        :label="t('customNodes.title')"
        @update:model-value="selectTab"
      />
      <div class="custom-node-catalog__nav-actions">
        <Button v-if="canRead && !denied" variant="secondary" :disabled="loading" :loading="loading" @click="refresh">
          <RefreshCw :size="16" />
          {{ t('common.refresh') }}
        </Button>
        <Button v-if="operationAvailable && canManage" @click="changeDrawer?.reopen()">
          {{ t(operationPending ? 'customNodes.ui.pending' : 'customNodes.ui.lastResult') }}
        </Button>
        <Button v-if="activeTab === 'packs' && canManage" data-testid="pack-install" variant="primary"
          :disabled="!writable" @click="beginChange({ action: 'install' })">
          <Upload :size="16" />{{ t('customNodes.actions.install') }}
        </Button>
      </div>
    </div>
    <NodePackChangeDrawer v-if="canManage" ref="changeDrawer" :key="identity" :intent="changeIntent"
      :status="nodePackStatus" :can-write="!stale.packs && !loading" :storage-key="operationStorageKey"
      @pending="operationPending = $event" @available="operationAvailable = $event"
      @close="changeIntent = null" @changed="refreshAfterChange" />
    <EmptyState v-if="!canRead || denied" :title="t('customNodes.ui.noAccess')" :description="t('customNodes.ui.noAccessHint')">
      <ButtonLink to="/projects" variant="secondary">{{ t('customNodes.ui.returnProjects') }}</ButtonLink>
      <Button v-if="canRead && denied" variant="secondary" @click="loadCatalog">{{ t('customNodes.ui.retry') }}</Button>
    </EmptyState>
    <template v-else>
    <p v-if="ready && stale[readKey]" class="muted-note" role="status">
      {{ readFailure(readKey) }} {{ checked[readKey] ? t('customNodes.ui.lastRead', { time: formatTimestamp(checked[readKey]) }) : '' }}
    </p>
    <PageLoading v-if="loading && !ready" />
    <EmptyState v-else-if="!ready" :title="readFailure(readKey)">
      <Button variant="secondary" @click="refresh">{{ t('customNodes.ui.retry') }}</Button>
    </EmptyState>

    <section v-else-if="activeTab === 'nodes'" class="catalog-workbench paged-workbench__region">
      <div class="catalog-workbench__main paged-workbench__region">
        <div class="catalog-toolbar">
          <SearchField class="catalog-toolbar__search" v-model="keyword" :aria-label="t('customNodes.fields.keyword')" :placeholder="t('customNodes.searchPlaceholder')" />

          <div class="catalog-toolbar__actions">
            <div class="catalog-toolbar__filter"><span>{{ t('customNodes.fields.source') }}</span><SelectField :aria-label="t('customNodes.fields.source')" :model-value="sourceFilter" :options="sourceOptions" @update:model-value="setSourceFilter" /></div>
            <div class="catalog-toolbar__filter"><span>{{ t('customNodes.ui.purpose') }}</span><SelectField :aria-label="t('customNodes.ui.purpose')" :model-value="categoryFilter" :options="categoryOptions" @update:model-value="setCategoryFilter" /></div>
            <details ref="advancedDetails" class="catalog-filter-menu" @toggle="resetFilterDraft" @keydown.esc.stop="closeAdvanced">
              <summary class="ui-button ui-button--secondary ui-button--md">
                <ListFilter :size="16" />
                {{ t('customNodes.actions.filters') }}
                <span v-if="activeFilterCount" class="catalog-filter-menu__count">{{ activeFilterCount }}</span>
              </summary>
              <div class="catalog-filter-menu__panel">
                <label class="field">
                  <span>{{ t('customNodes.fields.nodePack') }}</span>
                  <SelectField :model-value="draftFilters.pack" :options="nodePackOptions" @update:model-value="draftFilters.pack = selectValue($event)" />
                </label>
                <label class="field">
                  <span>{{ t('customNodes.fields.payloadType') }}</span>
                  <SelectField :model-value="draftFilters.port" :options="payloadOptions" @update:model-value="draftFilters.port = selectValue($event)" />
                </label>
                <label class="field">
                  <span>{{ t('customNodes.fields.capability') }}</span>
                  <SelectField :model-value="draftFilters.capability" :options="capabilityOptions" @update:model-value="draftFilters.capability = selectValue($event)" />
                </label>
                <label class="field">
                  <span>{{ t('customNodes.fields.runtimeKind') }}</span>
                  <SelectField :model-value="draftFilters.runtime" :options="runtimeKindOptions" @update:model-value="draftFilters.runtime = selectValue($event)" />
                </label>
                <div class="catalog-toolbar__actions">
                  <Button size="sm" variant="ghost" @click="clearNodeFilters(); closeAdvanced()">{{ t('customNodes.actions.clearFilters') }}</Button>
                  <Button size="sm" variant="primary" @click="applyAdvanced">{{ t('customNodes.ui.apply') }}</Button>
                </div>
              </div>
            </details>
          </div>
        </div>

        <div v-if="appliedFilters.length" class="catalog-applied-filters">
          <Button v-for="filter in appliedFilters" :key="filter.label" size="sm" variant="secondary" @click="filter.clear()">{{ filter.label }} ×</Button>
        </div>
        <EmptyState
          v-if="filteredNodes.length === 0"
          :title="t(nodePackFilter !== 'all' && !countByPack(nodePackFilter) ? 'customNodes.ui.noCatalogNodes' : 'customNodes.emptyTitle')"
        >
          <Button v-if="keyword || sourceFilter !== 'all' || categoryFilter !== 'all' || appliedFilters.length" variant="secondary" @click="resetNodeSearch">{{ t('customNodes.actions.clearFilters') }}</Button>
        </EmptyState>

        <TooltipProvider v-else :delay-duration="220">
          <div class="paged-list">
            <div class="resource-table custom-node-catalog__table paginated-table">
              <table>
                <thead>
                  <tr>
                    <th>{{ t('customNodes.columns.node') }}</th>
                    <th>{{ t('customNodes.columns.source') }}</th>
                    <th>{{ t('customNodes.columns.ports') }}</th>
                    <th class="catalog-secondary">{{ t('customNodes.fields.version') }}</th><th>{{ t('customNodes.ui.actions') }}</th>
                  </tr>
                </thead>
                <tbody>
                  <tr
                    v-for="node in pageNodes"
                    :key="node.node_type_id"
                    :class="{ 'is-selected': selectedNode?.node_type_id === node.node_type_id }"
                    :aria-selected="selectedNode?.node_type_id === node.node_type_id"
                  >
                    <td>
                      <TooltipRoot>
                        <TooltipTrigger as-child>
                          <button type="button" class="resource-table__row-action" @click="selectNode(node)">
                            <strong>{{ readNodeDisplayName(node) || node.node_type_id }}</strong>
                          </button>
                        </TooltipTrigger>
                        <TooltipPortal>
                          <TooltipContent class="catalog-node-tooltip" side="top" align="start" :side-offset="6" :collision-padding="12">
                            {{ readNodeDescription(node) || readNodeDisplayName(node) || node.node_type_id }}
                          </TooltipContent>
                        </TooltipPortal>
                      </TooltipRoot>
                    </td>
                    <td><StatusBadge :tone="node.node_pack_id ? 'neutral' : 'brand'" :title="readNodeSource(node)">{{ readNodeSource(node) }}</StatusBadge></td>
                    <td>{{ node.input_ports.length }} / {{ node.output_ports.length }}</td>
                    <td class="catalog-secondary"><StatusBadge v-if="node.version" tone="neutral">{{ node.version }}</StatusBadge><span v-else>—</span></td>
                    <td><Button size="sm" variant="ghost" class="ui-button--row-view" @click.stop="selectNode(node)">{{ t('customNodes.ui.view') }}</Button></td>
                  </tr>
                </tbody>
              </table>
            </div>
            <PaginationControls :offset="offsets.nodes" :limit="limits.nodes"
              :item-count="pageNodes.length" :total-count="filteredNodes.length" @update:limit="setPageSize"
              @go="setOffset" @next="setOffset(offsets.nodes + limits.nodes)" @previous="setOffset(offsets.nodes - limits.nodes)" />
          </div>
        </TooltipProvider>
      </div>

      <SideDrawer plain :open="!!selectedNode" :title="selectedNode ? readNodeDisplayName(selectedNode) : t('customNodes.detail.title')" :close-label="t('common.close')" panel-class="node-management-drawer" @close="closeNodeDetails">
        <template #header-leading><Blocks :size="20" aria-hidden="true" /></template>
        <NodeCatalogDetail v-if="selectedNode" :key="selectedNode.node_type_id" :node="selectedNode" :source="readNodeSource(selectedNode)" @pack="openRelatedPack" />
        <template #footer>
          <div v-if="selectedNode" class="node-pack-actions node-pack-actions--end">
            <span v-if="copyStatus" role="status" class="muted-note">{{ copyStatus }}</span>
            <Button variant="secondary" @click="closeNodeDetails">{{ t('common.close') }}</Button>
            <Button variant="primary" @click="copyText(selectedNode.node_type_id)"><Copy :size="15" />{{ t('customNodes.ui.copyId') }}</Button>
          </div>
        </template>
      </SideDrawer>

    </section>

    <NodePackLibrary v-else-if="installedStatus && canManage" :key="identity" :status="installedStatus"
      :diagnostics="activeTab === 'diagnostics'" :stale="stale.packs" :writable="writable" :names="packNames"
      :manifests="catalog?.node_pack_manifests ?? []" :node-count="selectedNodePackId ? countByPack(selectedNodePackId) : 0"
      v-model:selected="selectedNodePackId" @change="beginChange" @nodes="browseNodes" @refresh="refresh"
      @issues="issueCount = $event" />
    </template>
  </section>
</template>

<script setup lang='ts'>
import { copyPlainText } from '@/shared/ui/clipboard'
import PageLoading from '@/shared/ui/feedback/PageLoading.vue'
import { formatSystemDateTime } from '@/shared/formatters/date-time'
import { computed, nextTick, onBeforeUnmount, reactive, ref, shallowRef, watch } from 'vue'
import StatusBadge from '@/shared/ui/data-display/StatusBadge.vue'
import { Blocks, Copy, ListFilter, RefreshCw, Upload } from '@lucide/vue'
import { TooltipContent, TooltipPortal, TooltipProvider, TooltipRoot, TooltipTrigger } from 'reka-ui'
import { useI18n } from 'vue-i18n'

import type { SupportedLocale } from '@/platform/i18n'
import { getWorkflowNodeCatalog } from '@/workflows/workflow-editor/services/node-catalog.service'
import {
  resolveNodeDefinitionDescription,
  resolveNodeDefinitionDisplayName,
} from '@/workflows/workflow-editor/node-definition-localization'
import { getNodePackStatus, type ChangeIntent, type NodePackStatusResponse } from '../services/node-pack-status.service'
import { extensionCatalog, refreshExtensions } from '@/platform/extensions/runtime'
import type {
  NodeDefinition,
  WorkflowNodeCatalogResponse,
  WorkflowNodePackManifest,
} from '@/workflows/workflow-editor/types'
import Button from '@/shared/ui/components/Button.vue'
import SearchField from '@/shared/ui/components/SearchField.vue'
import ButtonLink from '@/shared/ui/components/ButtonLink.vue'
import SelectField from '@/shared/ui/components/Select.vue'
import EmptyState from '@/shared/ui/feedback/EmptyState.vue'
import TabList from '@/shared/ui/navigation/TabList.vue'
import { useSessionStore } from '@/app/stores/session.store'
import { ApiError } from '@/shared/api/error'
import SideDrawer from '@/shared/ui/components/SideDrawer.vue'
import PaginationControls from '@/shared/ui/components/PaginationControls.vue'
import NodeCatalogDetail from './NodeCatalogDetail.vue'
import NodePackChangeDrawer from './NodePackChangeDrawer.vue'
import NodePackLibrary from './NodePackLibrary.vue'

type SelectValue = string | number | boolean | null
type CatalogTabId = 'nodes' | 'packs' | 'diagnostics'
interface NodePackOption {
  id: string
  displayName: string
}
interface CatalogTabItem {
  id: CatalogTabId
  label: string
  count?: number
}

const { t, locale } = useI18n()
const currentLocale = computed(() => (typeof locale.value === 'string' ? locale.value : 'en-US') as SupportedLocale)
const copyStatus = ref('')
const catalog = shallowRef<WorkflowNodeCatalogResponse | null>(null)
const nodePackStatus = shallowRef<NodePackStatusResponse | null>(null)
const loading = ref(false)
const session = useSessionStore()
const canRead = computed(() => session.hasScopes(['workflows:read']))
const denied = ref(false)
const canManage = computed(() => canRead.value && !denied.value && session.hasScopes(['node-packs:manage']))
const identity = computed(() => JSON.stringify([session.currentUser?.principal_id, session.currentUser?.project_ids, session.currentUser?.scopes]))
const issueCount = ref<number>()
const search = reactive({ nodes: '', packs: '', diagnostics: '' })
const keyword = computed({ get: () => search[activeTab.value], set: (value) => { search[activeTab.value] = value } })
const offsets = reactive({ nodes: 0, packs: 0, diagnostics: 0 })
const limits = reactive({ nodes: 20, packs: 20, diagnostics: 20, services: 20 })
const pageSection = ref<HTMLElement | null>(null)
const tabScroll = { nodes: 0, packs: 0, diagnostics: 0 }
const stale = reactive({ nodes: false, packs: false })
type ReadKey = 'nodes' | 'packs'
const failures = reactive<Record<ReadKey, 'timeout' | 'denied' | 'failed'>>({ nodes: 'failed', packs: 'failed' })
function readFailure(key: ReadKey): string {
  if (failures[key] === 'denied') return t('customNodes.managed.packAccessDenied')
  const resource = t(key === 'packs' ? 'customNodes.tabs.packs' : 'customNodes.tabs.nodes')
  return t(failures[key] === 'timeout' ? 'customNodes.managed.readTimeout' : 'customNodes.managed.readError', { resource })
}
const checked = reactive({ nodes: '', packs: '' })
let readGeneration = 0
let catalogRequest: AbortController | undefined
onBeforeUnmount(() => {
  readGeneration++
  catalogRequest?.abort()
})
const readKey = computed(() => activeTab.value === 'nodes' ? 'nodes' : 'packs')
const ready = computed(() => readKey.value === 'nodes' ? !!catalog.value : !!nodePackStatus.value)
function scrollOwner(): Element | null {
  const table = pageSection.value?.querySelector('.custom-node-catalog__table, .node-pack-workbench__table, .node-diagnostics-workbench__table')
  if (table) return table
  let parent = pageSection.value?.parentElement
  while (parent && !/(auto|scroll)/.test(getComputedStyle(parent).overflowY)) parent = parent.parentElement
  return parent ?? document.scrollingElement
}
function setOffset(offset: number): void {
  offsets[activeTab.value] = offset
  scrollOwner()?.scrollTo?.({ top: 0 })
}
function setPageSize(limit: number): void {
  limits[activeTab.value] = limit
  setOffset(0)
}
function categoryLabel(category: string): string {
  return catalog.value?.palette_groups.find((group) => group.category === category)?.display_name
    || category.split('.').filter(Boolean).map((part) => part.replaceAll('-', ' ')).join(' / ') || '—'
}
const runtimeKindFilter = ref('all')
const sourceFilter = ref('all')
const advancedDetails = ref<HTMLDetailsElement | null>(null)
const draftFilters = reactive({ pack: 'all', port: 'all', capability: 'all', runtime: 'all' })
function selectValue(value: SelectValue): string { return typeof value === 'string' ? value : 'all' }
function resetFilterDraft(): void {
  if (advancedDetails.value?.open) Object.assign(draftFilters, { pack: nodePackFilter.value, port: payloadFilter.value, capability: capabilityFilter.value, runtime: runtimeKindFilter.value })
}
function closeAdvanced(): void {
  if (advancedDetails.value) advancedDetails.value.open = false
}
function applyAdvanced(): void {
  nodePackFilter.value = draftFilters.pack
  payloadFilter.value = draftFilters.port
  capabilityFilter.value = draftFilters.capability
  runtimeKindFilter.value = draftFilters.runtime
  closeAdvanced()
}
const categoryFilter = ref('all')
const nodePackFilter = ref('all')
const payloadFilter = ref('all')
const capabilityFilter = ref('all')
const activeTab = ref<CatalogTabId>('nodes')
const selectedNode = ref<NodeDefinition | null>(null)
const selectedNodePackId = ref<string | null>(null)
// 完全卸载后仍保留归属和发布记录供安装预检使用。管理列表只展示至少安装了一端的包。
const installedStatus = computed(() => {
  const status = nodePackStatus.value
  if (!status) return null
  const packages = Object.fromEntries(Object.entries(status.packages).filter(([, pack]) => pack.backend.version || pack.ui.version))
  return { ...status, packages }
})
watch(installedStatus, status => {
  if (selectedNodePackId.value && !status?.packages[selectedNodePackId.value]) selectedNodePackId.value = null
})
const changeIntent = ref<ChangeIntent | null>(null)
const changeDrawer = ref<InstanceType<typeof NodePackChangeDrawer> | null>(null)
const operationPending = ref(false)
const operationAvailable = ref(false)
const writable = computed(() => canManage.value && !!nodePackStatus.value && !stale.packs && !operationPending.value && !loading.value)
const operationStorageKey = computed(() => session.currentUser?.principal_id ? 'amvision.node-pack-operation.v2.' + session.currentUser.principal_id : '')
const packNames = computed(() => Object.fromEntries(nodePacks.value.map((pack) => [pack.id, pack.displayName])))
function beginChange(intent: ChangeIntent): void {
  if (!writable.value) return
  selectedNodePackId.value = null
  changeIntent.value = intent
}
async function refreshAfterChange(): Promise<void> {
  const before = readGeneration
  await refreshExtensions({ broadcast: true })
  if (before === readGeneration) await loadCatalog()
}
async function refresh(): Promise<void> {
  await Promise.all([refreshExtensions(), loadCatalog()])
}


const allNodes = computed(() => catalog.value?.node_definitions ?? [])
const runtimeKindOptions = computed(() => {
  const runtimeKinds = Array.from(new Set(allNodes.value.map((node) => node.runtime_kind).filter(Boolean))).sort((left, right) =>
    left.localeCompare(right),
  )
  return [{ label: t('customNodes.runtimeOptions.all'), value: 'all' }, ...runtimeKinds.map((kind) => ({ label: kind, value: kind }))]
})
const sourceOptions = computed(() => [
  { label: t('customNodes.filterOptions.all'), value: 'all' },
  { label: t('customNodes.sourceOptions.core'), value: 'core-node' },
  { label: t('customNodes.sourceOptions.custom'), value: 'custom-node' },
])
const categoryOptions = computed(() => [
  { label: t('customNodes.filterOptions.all'), value: 'all' },
  ...Array.from(new Set(allNodes.value.map((node) => node.category).filter(Boolean)))
    .sort((left, right) => left.localeCompare(right))
    .map((category) => ({ label: categoryLabel(category), value: category })),
])
const payloadTypes = computed(() => catalog.value?.payload_contracts ?? [])
const capabilityTags = computed(() =>
  Array.from(new Set(allNodes.value.flatMap((node) => node.capability_tags))).sort((left, right) => left.localeCompare(right)),
)
const nodePacks = computed<NodePackOption[]>(() => {
  const packMap = new Map<string, NodePackOption>()
  for (const manifest of catalog.value?.node_pack_manifests ?? []) {
    const packId = readStringField(manifest, 'node_pack_id', 'pack_id', 'id', 'name')
    if (!packId) continue
    packMap.set(packId, {
      id: packId,
      displayName: readStringField(manifest, 'display_name', 'displayName', 'name') ?? packId,
    })
  }

  for (const packId of allNodes.value
    .map((node) => node.node_pack_id)
    .filter((value): value is string => typeof value === 'string' && value.length > 0)
  ) {
    if (!packMap.has(packId)) {
      packMap.set(packId, { id: packId, displayName: packId })
    }
  }
  return Array.from(packMap.values()).sort((left, right) => left.displayName.localeCompare(right.displayName))
})
const nodePackOptions = computed(() => [
  { label: t('customNodes.filterOptions.all'), value: 'all' },
  ...nodePacks.value.map((pack) => ({ label: pack.displayName, value: pack.id })),
])
const payloadOptions = computed(() => [
  { label: t('customNodes.filterOptions.all'), value: 'all' },
  ...payloadTypes.value.map((payload) => ({ label: payload.display_name || payload.payload_type_id, value: payload.payload_type_id })),
])
const capabilityOptions = computed(() => [
  { label: t('customNodes.filterOptions.all'), value: 'all' },
  ...capabilityTags.value.map((tag) => ({ label: tag, value: tag })),
])
const activeFilterCount = computed(
  () =>
    [nodePackFilter, payloadFilter, capabilityFilter, runtimeKindFilter].filter(
      (filter) => filter.value !== 'all',
    ).length,
)
const appliedFilters = computed(() => [
  { value: nodePackFilter, options: nodePackOptions.value },
  { value: payloadFilter, options: payloadOptions.value },
  { value: capabilityFilter, options: capabilityOptions.value },
  { value: runtimeKindFilter, options: runtimeKindOptions.value },
].filter(({ value }) => value.value !== 'all').map(({ value, options }) => ({
  label: options.find((option) => option.value === value.value)?.label ?? value.value,
  clear: () => { value.value = 'all' },
})))
async function copyText(value: string): Promise<void> {
  try {
    await copyPlainText(value)
    copyStatus.value = t('customNodes.ui.copied')
  } catch { copyStatus.value = t('customNodes.ui.copyFailed') }
}
const tabs = computed<CatalogTabItem[]>(() => [
  { id: 'nodes', label: t('customNodes.tabs.nodes'), count: catalog.value ? allNodes.value.length : undefined },
  ...(canManage.value ? [
    { id: 'packs' as const, label: t('customNodes.tabs.packs'), count: installedStatus.value ? Object.keys(installedStatus.value.packages).length : undefined },
    { id: 'diagnostics' as const, label: t('customNodes.tabs.diagnostics'), count: issueCount.value },
  ] : []),
])
// 搜索时才构建索引；目录刷新或语言切换自动失效，输入字符不重复解析节点元数据。
const nodeSearchText = computed(() => new Map(allNodes.value.map((node) => [node.node_type_id, [
  node.node_type_id,
  readNodeDisplayName(node),
  categoryLabel(node.category),
  node.category,
  readNodeDescription(node),
  node.node_pack_id ?? '',
  node.node_pack_version ?? '',
  ...node.capability_tags,
  ...node.input_ports.map((port) => port.payload_type_id),
  ...node.output_ports.map((port) => port.payload_type_id),
].join(' ').toLowerCase()])))

const filteredNodes = computed(() => {
  const normalizedKeyword = search.nodes.trim().toLowerCase()
  return allNodes.value.filter((node) => {
    if (runtimeKindFilter.value !== 'all' && node.runtime_kind !== runtimeKindFilter.value) return false
    if (sourceFilter.value !== 'all' && node.implementation_kind !== sourceFilter.value) return false
    if (categoryFilter.value !== 'all' && node.category !== categoryFilter.value) return false
    if (nodePackFilter.value !== 'all' && node.node_pack_id !== nodePackFilter.value) return false
    if (
      payloadFilter.value !== 'all' &&
      ![...node.input_ports, ...node.output_ports].some((port) => port.payload_type_id === payloadFilter.value)
    )
      return false
    if (capabilityFilter.value !== 'all' && !node.capability_tags.includes(capabilityFilter.value)) return false
    if (!normalizedKeyword) return true
    return nodeSearchText.value.get(node.node_type_id)?.includes(normalizedKeyword) ?? false
  })
})

const pageNodes = computed(() => filteredNodes.value.slice(offsets.nodes, offsets.nodes + limits.nodes))
watch([() => search.nodes, sourceFilter, categoryFilter, nodePackFilter, payloadFilter, capabilityFilter, runtimeKindFilter], () => { offsets.nodes = 0 })
watch(filteredNodes, (nodes) => {
  const limit = limits.nodes
  offsets.nodes = Math.min(offsets.nodes, Math.floor(Math.max(0, nodes.length - 1) / limit) * limit)
})
watch(identity, () => {
  denied.value = false
  clearReadAccess()
  activeTab.value = 'nodes'
  if (canRead.value) void loadCatalog()
}, { immediate: true })
watch(() => extensionCatalog.value?.generation, (generation, previous) => {
  // 跨标签页的切换可发生在读取中。开始新的读取，使旧响应无法覆盖最新状态。
  if (generation != null && canRead.value && generation !== nodePackStatus.value?.generation) {
    // 首次扩展目录与节点包状态并行返回，等当前请求结束后再核对代次。
    if (previous == null && loading.value && !nodePackStatus.value) return
    void loadCatalog()
  }
})
function clearReadAccess(): void {
  readGeneration++
  catalogRequest?.abort()
  loading.value = false
  catalog.value = null
  nodePackStatus.value = null
  stale.nodes = stale.packs = false
  checked.nodes = checked.packs = ''
  selectedNode.value = null
  selectedNodePackId.value = null
  issueCount.value = undefined
  changeIntent.value = null
  operationPending.value = false
  operationAvailable.value = false
}
watch(filteredNodes, (nodes) => {
  if (selectedNode.value) selectedNode.value = nodes.find(node => node.node_type_id === selectedNode.value?.node_type_id) ?? null
})

watch(runtimeKindOptions, (options) => {
  if (!options.some((option) => option.value === runtimeKindFilter.value)) {
    runtimeKindFilter.value = 'all'
  }
})

async function loadCatalog(): Promise<void> {
  if (!canRead.value) return
  const initialGeneration = extensionCatalog.value?.generation
  const generation = ++readGeneration
  catalogRequest?.abort()
  catalogRequest = new AbortController()
  const signal = AbortSignal.any([catalogRequest.signal, AbortSignal.timeout(20_000)])
  denied.value = false
  loading.value = true
  async function read<T>(key: ReadKey, request: () => Promise<T>, save: (value: T) => void): Promise<void> {
    try {
      const result = await request()
      if (generation !== readGeneration || !canRead.value) return
      save(result)
      checked[key] = new Date().toISOString()
      stale[key] = false
    } catch (error) {
      if (generation !== readGeneration) return
      const timeout = signal.reason?.name === 'TimeoutError'
        || (typeof error === 'object' && error !== null && 'name' in error && error.name === 'TimeoutError')
      failures[key] = timeout ? 'timeout' : 'failed'
      if (error instanceof ApiError && [401, 403].includes(error.status) && key === 'packs') {
        nodePackStatus.value = null
        issueCount.value = undefined
        failures.packs = 'denied'
        changeIntent.value = null
        selectedNodePackId.value = null
        stale.packs = true
        return
      }
      if (error instanceof ApiError && [401, 403].includes(error.status)) {
        denied.value = true
        clearReadAccess()
      } else stale[key] = true
    }
  }
  await Promise.all([
    read('nodes', () => getWorkflowNodeCatalog({ resolveParameterUi: false }, signal), value => { catalog.value = value }),
    ...(canManage.value ? [read('packs', () => getNodePackStatus(signal), value => { nodePackStatus.value = value })] : []),
  ])
  if (generation !== readGeneration) return
  loading.value = false
  const current = extensionCatalog.value?.generation
  if (initialGeneration == null && current != null && nodePackStatus.value && !stale.packs && nodePackStatus.value.generation < current) {
    await loadCatalog()
  }
}

function selectNode(node: NodeDefinition): void {
  copyStatus.value = ''
  selectedNode.value = node
}

function closeNodeDetails(): void {
  selectedNode.value = null
}

async function selectTab(tabId: string): Promise<void> {
  if (tabId !== 'nodes' && tabId !== 'packs' && tabId !== 'diagnostics') return
  tabScroll[activeTab.value] = scrollOwner()?.scrollTop ?? 0
  activeTab.value = tabId
  await nextTick()
  scrollOwner()?.scrollTo?.({ top: tabScroll[tabId] })
}
async function openRelatedPack(packId: string): Promise<void> {
  selectedNode.value = null
  if (!canManage.value || !installedStatus.value?.packages[packId]) {
    await browseNodes(packId)
    return
  }
  await selectTab('packs')
  selectedNodePackId.value = packId
}
async function browseNodes(packId: string): Promise<void> {
  selectedNodePackId.value = null
  resetNodeSearch()
  nodePackFilter.value = packId
  await selectTab('nodes')
}

function setSourceFilter(value: SelectValue): void {
  sourceFilter.value = typeof value === 'string' ? value : 'all'
}

function setCategoryFilter(value: SelectValue): void {
  categoryFilter.value = typeof value === 'string' ? value : 'all'
}

function clearNodeFilters(): void {
  nodePackFilter.value = 'all'
  payloadFilter.value = 'all'
  capabilityFilter.value = 'all'
  runtimeKindFilter.value = 'all'
}
function resetNodeSearch(): void {
  search.nodes = ''
  sourceFilter.value = 'all'
  categoryFilter.value = 'all'
  clearNodeFilters()
}

function readNodeSource(node: NodeDefinition): string {
  if (node.node_pack_id) return nodePacks.value.find((pack) => pack.id === node.node_pack_id)?.displayName ?? node.node_pack_id
  return node.implementation_kind === 'custom-node' ? t('customNodes.sourceOptions.custom') : t('customNodes.sourceOptions.core')
}

function countByPack(packId: string): number {
  return allNodes.value.filter((node) => node.node_pack_id === packId).length
}

function formatTimestamp(value: string): string {
  return formatSystemDateTime(value)
}


function readNodeDisplayName(node: NodeDefinition): string {
  return resolveNodeDefinitionDisplayName(node, currentLocale.value)
}

function readNodeDescription(node: NodeDefinition): string {
  return resolveNodeDefinitionDescription(node, currentLocale.value)
}

function readStringField(source: WorkflowNodePackManifest, ...fieldNames: string[]): string | null {
  for (const fieldName of fieldNames) {
    const value = source[fieldName]
    if (typeof value === 'string' && value.length > 0) return value
  }
  return null
}

</script>

<style scoped>
.custom-node-catalog__navigation {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
}
.custom-node-catalog__navigation :deep(.local-tabs) { align-self: stretch; }
.custom-node-catalog__nav-actions, .catalog-toolbar, .catalog-toolbar__actions, .catalog-toolbar__filter, .node-pack-actions, .catalog-applied-filters {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}
.catalog-toolbar { justify-content: space-between; margin-bottom: 14px; }
.catalog-applied-filters { margin-bottom: 10px; }
.catalog-toolbar__search { flex: 1 1 240px; max-width: 330px; }
.catalog-toolbar__filter { flex-wrap: nowrap; gap: 8px; }
.catalog-toolbar__filter span { white-space: nowrap; color: var(--am-text-muted); }
.catalog-toolbar__filter :deep(button[role="combobox"]) { width: 108px; }
.catalog-filter-menu { position: relative; }
.catalog-filter-menu > summary { list-style: none; cursor: pointer; }
.catalog-filter-menu > summary::-webkit-details-marker { display: none; }
.catalog-filter-menu__panel {
  position: absolute;
  inset: calc(100% + 6px) 0 auto auto;
  z-index: 6;
  width: min(300px, 84vw);
  display: grid;
  gap: 12px;
  padding: 14px;
  background: var(--am-surface-raised);
  border: 1px solid var(--am-border);
  border-radius: 8px;
  box-shadow: var(--am-shadow-floating);
}
.catalog-filter-menu__panel { grid-template-columns: minmax(0, 1fr); }
:global(.catalog-node-tooltip) {
  z-index: var(--am-z-tooltip);
  max-width: min(380px, calc(100vw - 24px));
  padding: 8px 12px;
  border: 1px solid var(--am-border-strong);
  border-radius: 6px;
  background: var(--am-surface-raised);
  color: var(--am-text);
  box-shadow: var(--am-shadow-floating);
  font-size: 13px;
  line-height: 1.6;
  overflow-wrap: anywhere;
}
.custom-node-catalog__table .resource-table__row-action { width: fit-content; }
.custom-node-catalog__table .resource-table__row-action,
.custom-node-catalog__table .resource-table__row-action strong,
.custom-node-catalog__table :deep(.status-badge__label) {
  display: block;
  max-width: 100%;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
  text-align: start;
}
.custom-node-catalog__table :deep(.status-badge) { max-width: 100%; }
.custom-node-catalog__table th:nth-child(2) { width: 22%; }
.custom-node-catalog__table th:first-child { width: 39%; }
.custom-node-catalog__table table { min-width: 0; table-layout: fixed; }
.custom-node-catalog__table tbody tr { cursor: default; }
.node-pack-actions--end { justify-content: flex-end; }
:global(.side-drawer.node-management-drawer) { width: min(620px, 100vw); }
:global(.side-drawer.node-management-drawer > .side-drawer__footer) { padding-block: 12px; }
@media (max-width: 720px) {
  .catalog-secondary { display: none; }
  .custom-node-catalog__table th:first-child { width: 34%; }
  .custom-node-catalog__navigation { flex-wrap: wrap; }
}
</style>
