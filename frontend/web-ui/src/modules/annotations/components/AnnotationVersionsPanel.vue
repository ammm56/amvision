<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { Database, RotateCcw, Save, Sparkles } from '@lucide/vue'
import { useFeedbackStore } from '@/app/stores/feedback.store'
import { useSessionStore } from '@/app/stores/session.store'
import { listDatasetCatalog, type DatasetItem } from '@/modules/datasets/services/dataset-workspace.service'
import { formatSystemDateTime } from '@/shared/formatters/date-time'
import AnnotationPublicationPreview from './AnnotationPublicationPreview.vue'
import AnnotationSplitControl from './AnnotationSplitControl.vue'
import Button from '@/shared/ui/components/Button.vue'
import PaginationControls from '@/shared/ui/components/PaginationControls.vue'
import ResourceMenu from '@/shared/ui/components/ResourceMenu.vue'
import SearchField from '@/shared/ui/components/SearchField.vue'
import SegmentedButtonGroup from '@/shared/ui/components/SegmentedButtonGroup.vue'
import Select from '@/shared/ui/components/Select.vue'
import SideDrawer from '@/shared/ui/components/SideDrawer.vue'
import ResourceTable from '@/shared/ui/data-display/ResourceTable.vue'
import StatusBadge, { type StatusBadgeTone } from '@/shared/ui/data-display/StatusBadge.vue'
import EmptyState from '@/shared/ui/feedback/EmptyState.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import { useAnnotationText } from '../composables/useAnnotationText'
import * as api from '../services/annotation.service'

const props = defineProps<{ job: api.AnnotationJob; refresh: number; blocked: boolean; retryPublication?: boolean }>()
const emit = defineEmits<{
  save: [description: string]
  restore: [version: api.AnnotationVersion]
  published: [taskId: string]
}>()

const session = useSessionStore()
const feedback = useFeedbackStore()
const { text, status } = useAnnotationText()

const pageSize = 20
const detailPageSize = 20
const search = ref('')
const query = ref('')
const offset = ref(0)
const reload = ref(0)
const response = ref<api.Page<api.AnnotationVersion> | null>(null)
const error = ref('')
const loading = ref(false)

const selected = ref<api.AnnotationVersion | null>(null)
const detailOffset = ref(0)
const detailReload = ref(0)
const detail = ref<api.AnnotationVersionDetail | null>(null)
const detailError = ref('')
const detailLoading = ref(false)
const publications = ref<Awaited<ReturnType<typeof api.listPublications>>['items']>([])
const publicationError = ref('')
const fetchingPublications = ref(false)

// 一键发布 / 快照发布配置
const canPublish = computed(() => session.hasScopes(['annotations:publish', 'datasets:write']))
const datasets = ref<DatasetItem[]>([])
const loadingDatasets = ref(false)
const targetMode = ref<'existing' | 'new'>('new')
const existingDatasetId = ref('')
const newDatasetName = ref('')
const publishMode = ref<'annotated' | 'preserve_source'>('annotated')
const ratios = ref<[number, number, number]>([60, 20, 20])
const sourceCounts = ref<Record<string, number> | null>(null)
const sourceRatios = computed<[number, number, number] | null>(() => {
  if (!sourceCounts.value || publishMode.value !== 'preserve_source') return null
  const { train = 0, val = 0, test = 0 } = sourceCounts.value
  const total = train + val + test
  if (!total) return null
  const first = Math.round(1000 * train / total)
  const second = Math.round(1000 * (train + val) / total)
  return [first / 10, (second - first) / 10, (1000 - second) / 10]
})
watch([publishMode, () => props.job.id], () => { sourceCounts.value = null })
const description = ref('')
const publishing = ref(false)
const publishError = ref('')
const publishVersionTarget = ref<api.AnnotationVersion | null>(null)

const statuses = ['unannotated', 'annotated', 'skipped'] as const

const annotatedCount = computed(() => props.job.counts?.annotated ?? 0)

const datasetOptions = computed(() =>
  datasets.value.map(item => ({
    value: item.dataset_id,
    label: item.display_name ? `${item.display_name} (${item.dataset_id})` : item.dataset_id,
  })),
)

const modeOptions = computed(() => {
  const options = [{ value: 'annotated', label: text('仅发布已标注样本', 'Annotated samples only') }]
  if (['dataset_version', 'dataset_version_snapshot'].includes(props.job.source?.kind)) {
    options.push({
      value: 'preserve_source',
      label: text('保留来源数据集原划分并更新已标注样本', 'Preserve source splits & update annotated'),
    })
  }
  return options
})

const resolvedDatasetId = computed(() =>
  targetMode.value === 'existing' ? existingDatasetId.value.trim() : newDatasetName.value.trim(),
)

const datasetIdValid = computed(() => !!resolvedDatasetId.value)

const allowedActions = computed(() => [
  ...(canPublish.value
    ? [{ id: 'publish', label: text('以此快照生成数据集', 'Publish from snapshot'), icon: Database, disabled: props.blocked }]
    : []),
  ...(session.hasScopes(['annotations:manage'])
    ? [{ id: 'restore', label: text('恢复为当前草稿', 'Restore to draft'), icon: RotateCcw, disabled: props.blocked }]
    : []),
])


async function loadCompatibleDatasets() {
  if (!canPublish.value) return
  loadingDatasets.value = true
  try {
    const page = await listDatasetCatalog({
      project_id: props.job.project_id,
      task_type: props.job.task_type,
      limit: 100,
    })
    datasets.value = page.items
    if (page.items.length > 0) {
      const sourceMatch = page.items.find(item => item.dataset_id === props.job.source?.dataset_id)
      if (!existingDatasetId.value) {
        existingDatasetId.value = sourceMatch?.dataset_id ?? page.items[0].dataset_id
      }
      if (targetMode.value === 'new' && !newDatasetName.value) {
        targetMode.value = 'existing'
      }
    } else {
      targetMode.value = 'new'
    }
  } catch {
    // 目录拉取失败时保留新建数据集模式
    if (!datasets.value.length) targetMode.value = 'new'
  } finally {
    loadingDatasets.value = false
  }
}

watch(
  () => [props.job.id, props.job.project_id, props.job.task_type, props.refresh],
  () => {
    if (!newDatasetName.value) newDatasetName.value = props.job.name
    void loadCompatibleDatasets()
  },
  { immediate: true },
)

function applySearch() {
  query.value = search.value.trim()
  offset.value = 0
}

watch(search, (_, _old, onCleanup) => {
  const timer = setTimeout(applySearch, 250)
  onCleanup(() => clearTimeout(timer))
})

watch(
  [query, offset, reload, () => props.refresh],
  async (_, _old, onCleanup) => {
    const request = new AbortController()
    onCleanup(() => request.abort())
    loading.value = true
    error.value = ''
    try {
      const result = await api.listVersions(
        props.job.id,
        { q: query.value, offset: offset.value, limit: pageSize },
        request.signal,
      )
      if (!request.signal.aborted) response.value = result
    } catch (failure) {
      if (!request.signal.aborted) error.value = (failure as Error).message
    } finally {
      if (!request.signal.aborted) loading.value = false
    }
  },
  { immediate: true },
)

watch([selected, detailOffset, detailReload], async ([version], _old, onCleanup) => {
  if (detail.value?.id !== version?.id) detail.value = null
  detailError.value = ''
  detailLoading.value = !!version
  if (!version) return
  const request = new AbortController()
  onCleanup(() => request.abort())
  try {
    const result = await api.getVersion(props.job.id, version.id, detailOffset.value, detailPageSize, request.signal)
    if (!request.signal.aborted) detail.value = result
  } catch (failure) {
    if (!request.signal.aborted) detailError.value = (failure as Error).message
  } finally {
    if (!request.signal.aborted) detailLoading.value = false
  }
})

watch([selected, detailReload], async ([version], _old, onCleanup) => {
  publications.value = []
  publicationError.value = ''
  fetchingPublications.value = !!version
  if (!version) return
  const request = new AbortController()
  onCleanup(() => request.abort())
  try {
    const result = await api.listPublications(props.job.id, version.id, request.signal)
    if (!request.signal.aborted) publications.value = result.items
  } catch (failure) {
    if (!request.signal.aborted) publicationError.value = (failure as Error).message
  } finally {
    if (!request.signal.aborted) fetchingPublications.value = false
  }
})

const lastPublishedSnapshot = ref<api.AnnotationVersion | null>(null)
let pendingRequest: {signature:string; id:ReturnType<typeof crypto.randomUUID>} | undefined
async function submitDirectPublish() {
  if (publishing.value || props.blocked || !datasetIdValid.value) return
  publishing.value = true
  publishError.value = ''
  try {
    const signature = JSON.stringify([props.job.id, props.job.revision, publishVersionTarget.value?.id, targetMode.value, resolvedDatasetId.value, publishMode.value, ratios.value, description.value])
    if (pendingRequest?.signature !== signature) pendingRequest = {signature, id:crypto.randomUUID()}
    const task = publishVersionTarget.value
      ? await api.publishVersion(
          props.job.id,
          publishVersionTarget.value.id,
          props.job.revision,
          resolvedDatasetId.value,
          publishMode.value,
          ratios.value[0] / 100,
          pendingRequest.id,
          { dataset_name: targetMode.value === 'new' ? newDatasetName.value.trim() : undefined,
            split_ratios: publishMode.value === 'annotated' ? ratios.value : undefined, description: description.value },
        )
      : await api.publishJob(
          props.job.id,
          props.job.revision,
          resolvedDatasetId.value,
          publishMode.value,
          ratios.value[0] / 100,
          pendingRequest.id,
          { dataset_name: targetMode.value === 'new' ? newDatasetName.value.trim() : undefined,
            split_ratios: publishMode.value === 'annotated' ? ratios.value : undefined, description: description.value },
        )
    pendingRequest = undefined
    lastPublishedSnapshot.value = publishVersionTarget.value
    publishVersionTarget.value = null
    selected.value = null
    feedback.success(
      text(
        '数据集版本生成任务已提交，正在打包版本与标注文件…',
        'Dataset publish task submitted. Packaging annotations and images…',
      ),
    )
    emit('published', task.task_id)
  } catch (failure) {
    publishError.value = (failure as Error).message
  } finally {
    publishing.value = false
  }
}

function showVersion(version: api.AnnotationVersion) {
  detailOffset.value = 0
  selected.value = version
}

function openSnapshotPublish(version: api.AnnotationVersion) {
  publishError.value = ''
  selected.value = null
  publishVersionTarget.value = version
}

function runAction(action: string, version: api.AnnotationVersion) {
  if (action === 'restore') emit('restore', version)
  if (action === 'publish') openSnapshotPublish(version)
}

function publicationLabel(publication: api.PublicationReference) {
  const name = publication.dataset_name || publication.dataset_id
  return publication.version_number === null
    ? `${name} · ${publication.dataset_version_id}`
    : `${name} v${publication.version_number}`
}

function canOpenPublication(publication: api.PublicationReference) {
  return publication.version_number !== null && session.hasScopes(['datasets:read'])
}

function publicationRoute(publication: api.PublicationReference) {
  return {
    path: `/datasets/${encodeURIComponent(publication.dataset_id)}/versions/${encodeURIComponent(publication.dataset_version_id)}`,
    query: { project_id: props.job.project_id },
  }
}

function sampleBadgeTone(sampleStatus: string): StatusBadgeTone {
  if (sampleStatus === 'annotated') return 'success'
  if (sampleStatus === 'unannotated') return 'warning'
  return 'neutral'
}
</script>

<template>
  <section class="annotation-versions">
    <!-- 生成数据集版本卡片 -->
    <div v-if="canPublish" class="ann-publish-workspace">
    <div class="ann-publish-card">
      <div class="ann-publish-card__head">
        <div>
          <h3 class="ann-publish-card__title">
            <Sparkles :size="16" />
            {{ text('生成数据集版本', 'Publish Dataset Version') }}
          </h3>
          <p class="annotation-muted ann-publish-card__desc">
            {{
              text(
                `当前共 ${annotatedCount} 张已标注样本；发布将自动锁定为不可变标注快照并写入项目数据集。`,
                `${annotatedCount} annotated samples ready. Publishing creates an immutable snapshot and dataset version.`,
              )
            }}
          </p>
        </div>
        <Button v-if="session.hasScopes(['annotations:write'])" variant="secondary" :disabled="blocked" @click="emit('save', description)">
          <Save :size="15" />
          {{ text('仅保存标注快照', 'Save snapshot only') }}
        </Button>
      </div>

      <InlineError v-if="publishError && !publishVersionTarget" :message="publishError" />

      <div class="ann-publish-card__form">
        <div class="ann-publish-card__field">
          <span class="ann-drawer-field__label">{{ text('目标数据集', 'Target dataset') }}</span>
          <div class="ann-publish-card__target-row">
            <SegmentedButtonGroup
              v-model="targetMode" :disabled="blocked || publishing"
              :label="text('目标数据集方式', 'Target dataset mode')"
              :options="[
                ...(datasetOptions.length ? [{ value: 'existing', label: text('已有数据集', 'Existing') }] : []),
                { value: 'new', label: text('新建数据集', 'New dataset') },
              ]"
            />
            <Select
              v-if="targetMode === 'existing'"
              v-model="existingDatasetId"
              floating
              :disabled="blocked || loadingDatasets || publishing"
              :options="datasetOptions"
              :placeholder="text('选择目标数据集', 'Select dataset')"
              :aria-label="text('选择目标数据集', 'Select target dataset')"
            />
            <input
              v-else
              v-model="newDatasetName"
              type="text"
              maxlength="255"
              :disabled="blocked || publishing"
              :placeholder="text('输入数据集名称', 'Dataset name')"
              :aria-label="text('新建数据集名称', 'New dataset name')"
            />
          </div>

        </div>

        <label class="ann-drawer-field">
          <span class="ann-drawer-field__label">{{ text('样本筛选与划分方式', 'Publish mode') }}</span>
          <Select
            v-model="publishMode"
            floating
            :disabled="blocked || publishing"
            :options="modeOptions"
            :aria-label="text('样本筛选与划分方式', 'Publish mode')"
          />
        </label>

        <AnnotationSplitControl v-if="publishMode === 'annotated'" v-model="ratios" :disabled="blocked || publishing" />
        <AnnotationSplitControl v-else-if="sourceRatios" :model-value="sourceRatios" disabled />

        <label class="ann-drawer-field"><span>{{ text('快照说明', 'Snapshot description') }}</span><input v-model="description" maxlength="2000" :disabled="blocked || publishing" /></label>
        <div class="ann-publish-card__submit">
          <Button
            variant="primary"
            :disabled="blocked || publishing || !datasetIdValid || annotatedCount === 0"
            @click="retryPublication && lastPublishedSnapshot ? openSnapshotPublish(lastPublishedSnapshot) : submitDirectPublish()"
          >
            <Database :size="15" />
            {{ publishing ? text('提交发布中…', 'Publishing…') : retryPublication ? text('重新提交','Retry publish') : text('生成数据集版本', 'Publish Dataset Version') }}
          </Button>
        </div>
      </div>
    </div>

    <AnnotationPublicationPreview :job="job" :mode="publishMode" :ratios="ratios" @counts="sourceCounts = $event" />
    </div>

    <div class="annotation-toolbar">
      <SearchField
        v-model="search"
        class="annotation-version-search"
        maxlength="200"
        :placeholder="text('搜索快照说明', 'Search snapshot descriptions')"
        :aria-label="text('搜索快照说明', 'Search snapshot descriptions')"
        :clear-label="text('清除搜索', 'Clear search')"
        @keydown.enter="applySearch"
      />
      <span class="grow" />
      <Button
        v-if="!canPublish && session.hasScopes(['annotations:write'])"
        variant="primary"
        :disabled="blocked"
        @click="emit('save', description)"
      >
        <Save :size="15" />
        {{ text('保存标注快照', 'Save snapshot') }}
      </Button>
    </div>

    <InlineError v-if="error" :message="error" />
    <p v-if="loading && !response" class="annotation-muted" role="status">{{ text('正在读取版本…', 'Loading versions…') }}</p>

    <ResourceTable
      v-if="response?.items.length"
      class="ann-table-wrap ann-table ann-versions-table"
      :label="text('标注快照与发布历史', 'Snapshots & publications')"
      :aria-busy="loading"
    >
      <colgroup>
        <col class="col-ver" />
        <col class="col-desc" />
        <col class="col-num" />
        <col class="col-num" />
        <col class="col-num" />
        <col class="col-author" />
        <col class="col-time" />
        <col class="col-pub" />
        <col class="col-act" />
      </colgroup>
      <thead>
        <tr>
          <th>{{ text('版本', 'Version') }}</th>
          <th>{{ text('说明', 'Description') }}</th>
          <th>{{ text('样本数', 'Samples') }}</th>
          <th>{{ text('对象数', 'Objects') }}</th>
          <th>{{ text('已标注', 'Annotated') }}</th>
          <th>{{ text('创建人', 'Created by') }}</th>
          <th>{{ text('创建时间', 'Created at') }}</th>
          <th>{{ text('输出数据集', 'Published') }}</th>
          <th>{{ text('操作', 'Actions') }}</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="version in response.items" :key="version.id" :class="{ 'is-selected': selected?.id === version.id }">
          <td><strong>v{{ version.number }}</strong></td>
          <td class="annotation-version-description" :title="version.description">{{ version.description || '—' }}</td>
          <td class="ann-num">{{ version.summary?.sample_count ?? '—' }}</td>
          <td class="ann-num">{{ version.summary?.object_count ?? '—' }}</td>
          <td class="ann-num">{{ version.summary ? (version.summary.counts.annotated ?? 0) : '—' }}</td>
          <td :title="version.created_by"><span class="ann-ellipsis">{{ version.created_by }}</span></td>
          <td class="ann-num" :title="formatSystemDateTime(version.created_at, 'minutes')">
            <span class="ann-ellipsis">{{ formatSystemDateTime(version.created_at, 'minutes') }}</span>
          </td>
          <td>
            <template v-if="version.latest_publication">
              <RouterLink
                v-if="canOpenPublication(version.latest_publication)"
                class="resource-table__row-action"
                :title="publicationLabel(version.latest_publication)"
                :to="publicationRoute(version.latest_publication)"
              >
                {{ publicationLabel(version.latest_publication) }}
              </RouterLink>
              <span v-else class="ann-ellipsis" :title="publicationLabel(version.latest_publication)">{{ publicationLabel(version.latest_publication) }}</span>
            </template>
            <span v-else class="annotation-muted">{{ text('未生成', 'Unpublished') }}</span>
          </td>
          <td class="ann-actions-cell">
            <div class="ann-row-actions">
              <Button size="sm" variant="ghost" class="ui-button--row-view" @click="showVersion(version)">
                {{ text('查看', 'View') }}
              </Button>
              <ResourceMenu
                v-if="allowedActions.length"
                :label="text('更多操作', 'More actions') + ` v${version.number}`"
                :items="allowedActions"
                @action="runAction($event, version)"
              />
            </div>
          </td>
        </tr>
      </tbody>
    </ResourceTable>

    <EmptyState
      v-else-if="!error && !loading"
      :title="query ? text('未找到匹配的快照', 'No matching snapshots') : text('还没有标注快照或发布记录', 'No snapshots or dataset releases yet')"
    />

    <PaginationControls
      v-if="response && response.total > pageSize"
      :offset="response.offset"
      :limit="pageSize"
      :item-count="response.items.length"
      :total-count="response.total"
      :page-sizes="[]"
      :disabled="loading"
      @previous="offset -= pageSize"
      @next="offset += pageSize"
      @go="offset = $event"
    />

    <p v-if="response?.items.length" class="annotation-muted">
      {{ text('快照保存不可变内容状态，恢复快照将把当前未发布草稿重置为该快照内容。', 'Snapshots are immutable. Restoring replaces the current working draft.') }}
    </p>

    <!-- 快照详情抽屉 -->
    <SideDrawer
      :open="!!selected"
      :title="selected ? `${text('标注快照', 'Snapshot')} v${selected.number}` : ''"
      :close-label="text('关闭', 'Close')"
      size="compact"
      plain
      :busy="detailLoading"
      @close="selected = null"
    >
      <div v-if="selected" class="ann-drawer-form">
        <p v-if="selected.description" style="margin: 0">{{ selected.description }}</p>

        <div v-if="selected.summary" class="ann-meta-bar">
          <div class="ann-meta-item">
            <small>{{ text('样本数', 'Samples') }}</small>
            <strong>{{ selected.summary.sample_count }}</strong>
          </div>
          <div class="ann-meta-item">
            <small>{{ text('对象数', 'Objects') }}</small>
            <strong>{{ selected.summary.object_count }}</strong>
          </div>
          <div class="ann-meta-item">
            <small>{{ text('已标注', 'Annotated') }}</small>
            <strong>{{ selected.summary.counts.annotated ?? 0 }}</strong>
          </div>
          <div class="ann-meta-item">
            <small>{{ text('创建时间', 'Created') }}</small>
            <strong>{{ formatSystemDateTime(selected.created_at, 'minutes') }}</strong>
          </div>
        </div>

        <div v-if="selected.summary" class="ann-status-strip">
          <span v-for="stateKey in statuses" :key="stateKey" class="annotation-state" :class="stateKey">
            {{ status(stateKey) }} {{ selected.summary.counts[stateKey] ?? 0 }}
          </span>
        </div>

        <section class="ann-drawer-section">
          <h3>{{ text('已生成数据集版本', 'Published dataset versions') }}</h3>
          <InlineError v-if="publicationError" :message="publicationError" />
          <p v-else-if="fetchingPublications" class="annotation-muted">{{ text('正在读取…', 'Loading…') }}</p>
          <ul v-else-if="publications.length" class="annotation-version-publications">
            <li v-for="item in publications" :key="item.dataset_version_id">
              <RouterLink v-if="canOpenPublication(item)" class="resource-table__row-action" :to="publicationRoute(item)">
                {{ publicationLabel(item) }}
              </RouterLink>
              <span v-else>{{ publicationLabel(item) }}</span>
              <small class="annotation-muted">{{ formatSystemDateTime(item.created_at, 'minutes') }}</small>
            </li>
          </ul>
          <p v-else class="annotation-muted">{{ text('暂未由此快照生成数据集版本。', 'No dataset versions published from this snapshot.') }}</p>
        </section>

        <InlineError v-if="detailError" :message="detailError" />
        <p v-else-if="detailLoading" class="annotation-muted">{{ text('正在读取快照样本…', 'Loading snapshot samples…') }}</p>

        <template v-if="detail">
          <details class="annotation-version-rules">
            <summary>{{ text('类别与规则', 'Classes & rules') }} r{{ detail.snapshot.rules_revision }}</summary>
            <p v-if="detail.snapshot.rules.instructions" class="annotation-muted">{{ detail.snapshot.rules.instructions }}</p>
            <div class="ann-status-strip">
              <span v-for="category in detail.snapshot.rules.categories" :key="category.id" class="ann-cat-mini">
                <i class="ann-color-dot" :style="{ background: category.color }" />
                {{ category.name }}<template v-if="!category.enabled"> ({{ text('已停用', 'Disabled') }})</template>
              </span>
            </div>
          </details>

          <ResourceTable v-if="detail.snapshot.samples.length" class="ann-table-wrap ann-table" :label="text('快照样本', 'Snapshot samples')">
            <thead>
              <tr>
                <th>{{ text('样本', 'Sample') }}</th>
                <th>{{ text('状态', 'Status') }}</th>
                <th>{{ text('对象', 'Obj') }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="sample in detail.snapshot.samples" :key="sample.id">
                <td style="overflow-wrap: anywhere">{{ sample.file_name }}</td>
                <td><StatusBadge :tone="sampleBadgeTone(sample.status)" :label="status(sample.status)" /></td>
                <td class="ann-num">{{ sample.object_count }}</td>
              </tr>
            </tbody>
          </ResourceTable>
          <p v-else class="annotation-muted">{{ text('此快照没有样本', 'This snapshot has no samples') }}</p>

          <PaginationControls
            v-if="detail.total > detailPageSize"
            :offset="detail.offset"
            :limit="detailPageSize"
            :item-count="detail.snapshot.samples.length"
            :total-count="detail.total"
            :page-sizes="[]"
            :disabled="detailLoading"
            @previous="detailOffset = Math.max(0, detail.offset - detailPageSize)"
            @next="detailOffset = detail.offset + detailPageSize"
            @go="detailOffset = $event"
          />
        </template>
      </div>
      <template #footer>
        <Button variant="secondary" @click="selected = null">{{ text('关闭', 'Close') }}</Button>
        <Button
          v-if="selected && canPublish && !blocked"
          variant="primary"
          @click="openSnapshotPublish(selected)"
        >
          {{ text('以此快照生成数据集', 'Publish dataset') }}
        </Button>
      </template>
    </SideDrawer>

    <!-- 从历史快照生成数据集抽屉 -->
    <SideDrawer
      :open="!!publishVersionTarget"
      :title="publishVersionTarget ? `${text('从快照生成数据集', 'Publish Snapshot')} v${publishVersionTarget.number}` : ''"
      :close-label="text('关闭', 'Close')"
      size="compact"
      plain
      :busy="publishing"
      @close="publishVersionTarget = null"
    >
      <div v-if="publishVersionTarget" class="ann-drawer-form">
        <dl class="ann-snapshot-source"><dt>{{ text('来源快照','Source snapshot') }}</dt><dd>v{{ publishVersionTarget.number }} · {{ publishVersionTarget.description }}</dd>
          <dt>{{ text('已标注样本','Annotated samples') }}</dt><dd>{{ publishVersionTarget.summary?.counts.annotated ?? '—' }}</dd></dl>
        <InlineError v-if="publishError" :message="publishError" />
        <label class="ann-drawer-field">
          <span class="ann-drawer-field__label">{{ text('目标数据集方式', 'Target dataset mode') }}</span>
          <SegmentedButtonGroup
            v-model="targetMode" :disabled="blocked || publishing"
            :label="text('目标数据集方式', 'Target dataset mode')"
            :options="[
              ...(datasetOptions.length ? [{ value: 'existing', label: text('已有数据集', 'Existing') }] : []),
              { value: 'new', label: text('新建数据集', 'New dataset') },
            ]"
          />
        </label>
        <label v-if="targetMode === 'existing'" class="ann-drawer-field">
          <span class="ann-drawer-field__label">{{ text('选择已有数据集', 'Existing dataset') }}</span>
          <Select v-model="existingDatasetId" floating :options="datasetOptions" :aria-label="text('选择已有数据集', 'Existing dataset')" />
        </label>
        <label v-else class="ann-drawer-field">
          <span class="ann-drawer-field__label">{{ text('新建数据集名称', 'New dataset name') }}</span>
          <input v-model="newDatasetName" type="text" maxlength="255" :aria-label="text('新建数据集名称', 'New dataset name')" />
        </label>
        <label class="ann-drawer-field">
          <span class="ann-drawer-field__label">{{ text('样本筛选与划分方式', 'Publish mode') }}</span>
          <Select v-model="publishMode" floating :options="modeOptions" :aria-label="text('样本筛选与划分方式', 'Publish mode')" />
        </label>
        <AnnotationSplitControl v-if="publishMode === 'annotated'" v-model="ratios" :disabled="blocked || publishing" />
        <AnnotationSplitControl v-else-if="sourceRatios" :model-value="sourceRatios" disabled />
      </div>
      <template #footer>
        <Button variant="secondary" :disabled="blocked || publishing" @click="publishVersionTarget = null">{{ text('取消', 'Cancel') }}</Button>
        <Button
          variant="primary"
          :disabled="blocked || publishing || !datasetIdValid"
          @click="void submitDirectPublish()"
        >
          {{ publishing ? text('提交发布中…', 'Publishing…') : text('确认生成', 'Confirm publish') }}
        </Button>
      </template>
    </SideDrawer>
  </section>
</template>

<style scoped>
.ann-publish-workspace { display:grid;grid-template-columns:minmax(245px,.8fr) minmax(0,1.35fr);gap:12px;align-items:start; }
.ann-publish-workspace .ann-publish-card__form { display:grid;grid-template-columns:minmax(0,1fr); }
@media(max-width:900px){.ann-publish-workspace { grid-template-columns:1fr; }}

.annotation-versions {
  display: grid;
  gap: 14px;
  min-width: 0;
}
.ann-publish-card {
  display: grid;
  gap: 12px;
  padding: 16px;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-lg, 10px);
  background: var(--am-surface-elevated, var(--am-surface));
}
.ann-publish-card__head {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}
.ann-publish-card__title {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  margin: 0 0 4px;
  font-size: 15px;
  font-weight: 600;
  color: var(--am-text-strong);
}
.ann-publish-card__desc {
  margin: 0;
  font-size: 13px;
}
.ann-publish-card__form {
  display: grid;
  grid-template-columns: minmax(260px, 1.5fr) minmax(200px, 1fr) minmax(140px, 0.7fr) auto;
  align-items: end;
  gap: 12px;
}
.ann-publish-card__field {
  display: grid;
  gap: 6px;
}
.ann-publish-card__target-row {
  display: flex;
  align-items: center;
  gap: 8px;
}
.ann-publish-card__target-row > :last-child {
  flex: 1;
  min-width: 0;
}
.ann-publish-card__hint {
  color: var(--am-danger-text);
  font-size: 12px;
}
.ann-publish-card__submit {
  display: flex;
  justify-content: flex-end;
}
.annotation-version-search {
  width: min(100%, 340px);
}
.annotation-version-description {
  max-width: 300px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.ann-status-strip {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.ann-drawer-section {
  display: grid;
  gap: 6px;
}
.ann-drawer-section h3 {
  margin: 0;
  font-size: 13px;
  font-weight: 600;
  color: var(--am-text-strong);
}
.ann-cat-mini {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 12px;
  padding: 2px 8px;
  border-radius: 4px;
  border: 1px solid var(--am-border);
}
.annotation-version-rules > summary {
  cursor: pointer;
  font-size: 13px;
  font-weight: 600;
  color: var(--am-text-strong);
  margin-bottom: 8px;
}
.annotation-version-publications {
  display: grid;
  gap: 6px;
  margin: 0;
  padding-inline-start: 18px;
}
.annotation-version-publications small {
  margin-inline-start: 8px;
}
.ann-num {
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
.ann-versions-table > table {
  min-width: 840px;
}
.ann-versions-table .col-ver { width: 58px; }
.ann-versions-table .col-desc { width: auto; }
.ann-versions-table .col-num { width: 64px; }
.ann-versions-table .col-author { width: 92px; }
.ann-versions-table .col-time { width: 134px; }
.ann-versions-table .col-pub { width: 140px; }
.ann-versions-table .col-act { width: 120px; }

@media (max-width: 1320px) {
  .ann-publish-card__form {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .ann-publish-card__field {
    grid-column: 1 / -1;
  }
  .ann-publish-card__submit {
    grid-column: 1 / -1;
    justify-content: flex-start;
  }
}
@media (max-width: 900px) {
  .ann-publish-card__form {
    grid-template-columns: 1fr;
  }
}
</style>
