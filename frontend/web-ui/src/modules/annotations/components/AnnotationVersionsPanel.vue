<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ChevronRight, Database, FileSearch, History, RotateCcw } from '@lucide/vue'
import { useFeedbackStore } from '@/app/stores/feedback.store'
import { useSessionStore } from '@/app/stores/session.store'
import { listDatasetCatalog, type DatasetItem } from '@/modules/datasets/services/dataset-workspace.service'
import { formatSystemDateTime } from '@/shared/formatters/date-time'
import AnnotationPublicationPreview from './AnnotationPublicationPreview.vue'
import AnnotationSplitControl from './AnnotationSplitControl.vue'
import Button from '@/shared/ui/components/Button.vue'
import PaginationControls from '@/shared/ui/components/PaginationControls.vue'
import SearchField from '@/shared/ui/components/SearchField.vue'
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
const targetModeChosen = ref(false)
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
const canSaveSnapshot = computed(() => session.hasScopes(['annotations:write']))
const canRestoreSnapshot = computed(() => session.hasScopes(['annotations:manage']))

const datasetOptions = computed(() =>
  datasets.value.map(item => ({
    value: item.dataset_id,
    label: item.display_name ? `${item.display_name} · ${item.dataset_id}` : item.dataset_id,
  })),
)

const modeOptions = computed(() => {
  const snapshot = publishVersionTarget.value
  const count = snapshot ? snapshot.summary?.counts.annotated : annotatedCount.value
  const annotated = text('仅已标注样本', 'Annotated samples only')
  const options = [{ value: 'annotated', label: count == null ? annotated : text(`${annotated} · ${count.toLocaleString()} 张`, `${annotated} · ${count.toLocaleString()} images`) }]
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
const selectedSummary = computed(() => detail.value?.summary ?? selected.value?.summary)

async function loadCompatibleDatasets(signal: AbortSignal) {
  if (!canPublish.value) return
  loadingDatasets.value = true
  try {
    const page = await listDatasetCatalog({
      project_id: props.job.project_id,
      task_type: props.job.task_type,
      limit: 100,
    }, signal)
    if (signal.aborted) return
    datasets.value = page.items
    if (page.items.length > 0) {
      const sourceMatch = page.items.find(item => item.dataset_id === props.job.source?.dataset_id)
      if (!page.items.some(item => item.dataset_id === existingDatasetId.value)) {
        existingDatasetId.value = sourceMatch?.dataset_id ?? page.items[0].dataset_id
      }
      if (!targetModeChosen.value) targetMode.value = 'existing'
    } else {
      targetMode.value = 'new'
    }
  } catch {
    // 目录拉取失败时保留新建数据集模式
    if (!signal.aborted && !datasets.value.length) targetMode.value = 'new'
  } finally {
    if (!signal.aborted) loadingDatasets.value = false
  }
}

watch(
  () => [props.job.id, props.job.project_id, props.job.task_type, props.refresh],
  (_, _old, onCleanup) => {
    const request = new AbortController()
    onCleanup(() => request.abort())
    if (!newDatasetName.value) newDatasetName.value = props.job.name
    void loadCompatibleDatasets(request.signal)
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
  if (!canPublish.value || publishing.value || props.blocked || !datasetIdValid.value) return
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

function restoreSnapshot(version: api.AnnotationVersion) {
  selected.value = null
  emit('restore', version)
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
    <div v-if="canPublish" class="ann-publish-workspace">
      <section class="ann-publish-card">
        <h3 class="ann-publish-card__title">{{ text('发布设置', 'Publish settings') }}</h3>
        <InlineError v-if="publishError && !publishVersionTarget" :message="publishError" />
        <div class="ann-publish-card__form">
          <fieldset class="ann-publish-target" :disabled="blocked || publishing">
            <legend class="ann-drawer-field__label">{{ text('目标数据集', 'Target dataset') }}</legend>
            <div class="ann-publish-target__options" role="radiogroup" :aria-label="text('目标数据集方式', 'Target dataset mode')" @change="targetModeChosen = true">
              <label>
                <input v-model="targetMode" type="radio" name="annotation-job-dataset-target" value="existing" :disabled="!datasetOptions.length" />
                {{ text('已有数据集', 'Existing dataset') }}
              </label>
              <label>
                <input v-model="targetMode" type="radio" name="annotation-job-dataset-target" value="new" />
                {{ text('新建数据集', 'New dataset') }}
              </label>
            </div>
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
          </fieldset>

          <div class="ann-drawer-field">
            <span class="ann-drawer-field__label">{{ text('样本范围', 'Sample range') }}</span>
            <Select
              v-model="publishMode"
              floating
              :disabled="blocked || publishing"
              :options="modeOptions"
              :aria-label="text('样本范围', 'Sample range')"
            />
          </div>
          <AnnotationSplitControl v-if="publishMode === 'annotated'" v-model="ratios" :disabled="blocked || publishing" />
          <AnnotationSplitControl v-else-if="sourceRatios" :model-value="sourceRatios" disabled />

          <label class="ann-drawer-field">
            <span class="ann-drawer-field__label">{{ text('快照说明（可选）', 'Snapshot description (optional)') }}</span>
            <textarea v-model="description" rows="2" maxlength="2000" :disabled="blocked || publishing" />
          </label>
        </div>
        <div class="ann-publish-card__submit">
          <Button v-if="canSaveSnapshot" :disabled="blocked || publishing" @click="emit('save', description)">
            {{ text('仅保存标注快照', 'Save snapshot only') }}
          </Button>
          <Button variant="primary" :loading="publishing && !publishVersionTarget"
            :disabled="blocked || publishing || !datasetIdValid || annotatedCount === 0"
            @click="retryPublication && lastPublishedSnapshot ? openSnapshotPublish(lastPublishedSnapshot) : submitDirectPublish()">
            {{ retryPublication ? text('重新提交', 'Retry publish') : text('生成数据集版本', 'Publish dataset version') }}
          </Button>
        </div>
      </section>

      <AnnotationPublicationPreview :job="job" :mode="publishMode" :ratios="ratios" @counts="sourceCounts = $event" />
    </div>

    <header class="annotation-toolbar ann-snapshot-heading">
      <h3>{{ text('标注快照', 'Annotation snapshots') }}</h3>
      <SearchField
        v-model="search"
        class="annotation-version-search"
        maxlength="200"
        :placeholder="text('搜索快照说明', 'Search snapshot descriptions')"
        :aria-label="text('搜索快照说明', 'Search snapshot descriptions')"
        :clear-label="text('清除搜索', 'Clear search')"
        @keydown.enter="applySearch"
      />
      <Button
        v-if="!canPublish && canSaveSnapshot"
        variant="primary"
        class="ann-snapshot-heading__save"
        :disabled="blocked"
        @click="emit('save', description)"
      >
        {{ text('保存标注快照', 'Save snapshot') }}
      </Button>
    </header>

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
        <col class="col-time" />
        <col class="col-pub" />
        <col class="col-act" />
      </colgroup>
      <thead>
        <tr>
          <th scope="col">{{ text('快照', 'Snapshot') }}</th>
          <th scope="col">{{ text('说明', 'Description') }}</th>
          <th scope="col">{{ text('创建时间', 'Created at') }}</th>
          <th scope="col">{{ text('输出数据集版本', 'Output dataset version') }}</th>
          <th scope="col">{{ text('操作', 'Actions') }}</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="version in response.items" :key="version.id" :class="{ 'is-selected': (selected?.id ?? publishVersionTarget?.id) === version.id }">
          <td><strong>v{{ version.number }}</strong></td>
          <td class="annotation-version-description" :title="version.description">{{ version.description || '—' }}</td>
          <td class="ann-num" :title="formatSystemDateTime(version.created_at, 'minutes')">
            <span class="ann-ellipsis">{{ formatSystemDateTime(version.created_at, 'minutes') }}</span>
          </td>
          <td>
            <template v-if="version.latest_publication">
              <RouterLink
                v-if="canOpenPublication(version.latest_publication)"
                class="resource-table__row-action ann-publication-link"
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
            <Button size="sm" variant="ghost" class="ui-button--row-view" @click="showVersion(version)">
              {{ text('查看', 'View') }}
            </Button>
          </td>
        </tr>
      </tbody>
    </ResourceTable>

    <EmptyState
      v-else-if="!error && !loading"
      :icon="query ? FileSearch : History"
      :title="query ? text('未找到匹配的快照', 'No matching snapshots') : text('暂无快照或发布记录', 'No snapshots or releases yet')"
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

    <!-- 快照详情抽屉 -->
    <SideDrawer
      :open="!!selected"
      :title="selected ? `${text('标注快照', 'Snapshot')} v${selected.number}` : ''"
      :close-label="text('关闭', 'Close')"
      size="compact"
      plain
      @close="selected = null"
    >
      <div v-if="selected" class="ann-drawer-form ann-snapshot-detail">
        <dl class="ann-snapshot-meta">
          <dt>{{ text('快照说明', 'Snapshot description') }}</dt>
          <dd><strong>{{ selected.description || '—' }}</strong></dd>
          <dt>{{ text('创建时间', 'Created at') }}</dt>
          <dd>{{ formatSystemDateTime(selected.created_at, 'minutes') }}</dd>
          <dt>{{ text('样本范围', 'Sample range') }}</dt>
          <dd v-if="selectedSummary">
            {{ selectedSummary.counts.annotated === selectedSummary.sample_count ? text('已标注样本', 'Annotated samples') : text('快照样本', 'Snapshot samples') }}
            · {{ text(`${selectedSummary.sample_count.toLocaleString()} 张`, `${selectedSummary.sample_count.toLocaleString()} images`) }}
          </dd>
          <dd v-else>—</dd>
        </dl>

        <section class="ann-drawer-section">
          <h3>{{ text('关联数据集版本', 'Linked dataset versions') }}</h3>
          <div v-if="publicationError" class="ann-drawer-section">
            <InlineError :message="publicationError" />
            <Button size="sm" @click="detailReload++">{{ text('重试', 'Retry') }}</Button>
          </div>
          <p v-else-if="fetchingPublications" class="annotation-muted">{{ text('正在读取…', 'Loading…') }}</p>
          <ul v-else-if="publications.length" class="annotation-version-publications">
            <li v-for="item in publications" :key="item.dataset_version_id">
              <RouterLink v-if="canOpenPublication(item)" class="ann-publication-link" :to="publicationRoute(item)">
                <Database :size="15" aria-hidden="true" />
                <span>{{ publicationLabel(item) }}</span>
                <ChevronRight :size="14" aria-hidden="true" />
              </RouterLink>
              <span v-else>{{ publicationLabel(item) }}</span>
              <small class="annotation-muted">{{ formatSystemDateTime(item.created_at, 'minutes') }}</small>
            </li>
          </ul>
          <p v-else class="annotation-muted">{{ text('未生成', 'Unpublished') }}</p>
        </section>

        <div v-if="detailError" class="ann-drawer-section">
          <InlineError :message="detailError" />
          <Button size="sm" @click="detailReload++">{{ text('重试', 'Retry') }}</Button>
        </div>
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

          <section class="ann-drawer-section">
            <h3>{{ text('快照样本', 'Snapshot samples') }}</h3>
            <ResourceTable v-if="detail.snapshot.samples.length" class="ann-table-wrap ann-table ann-snapshot-samples" :label="text('快照样本', 'Snapshot samples')" :aria-busy="detailLoading">
              <thead>
                <tr>
                  <th scope="col">{{ text('文件名', 'File name') }}</th>
                  <th scope="col">{{ text('标注状态', 'Status') }}</th>
                  <th scope="col">{{ text('对象数', 'Objects') }}</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="sample in detail.snapshot.samples" :key="sample.id">
                  <td :title="sample.file_name"><span class="ann-ellipsis">{{ sample.file_name }}</span></td>
                  <td><StatusBadge class="ann-badge-clean ann-snapshot-sample-status" with-dot :tone="sampleBadgeTone(sample.status)" :label="status(sample.status)" /></td>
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
          </section>
        </template>
        <details v-if="selectedSummary" class="annotation-version-rules">
          <summary>{{ text('快照统计', 'Snapshot statistics') }}</summary>
          <dl class="ann-snapshot-meta">
            <dt>{{ text('创建人', 'Created by') }}</dt><dd>{{ selected.created_by || '—' }}</dd>
            <dt>{{ text('对象数', 'Objects') }}</dt><dd>{{ selectedSummary.object_count.toLocaleString() }}</dd>
            <template v-for="stateKey in statuses" :key="stateKey">
              <dt>{{ status(stateKey) }}</dt><dd>{{ (selectedSummary.counts[stateKey] ?? 0).toLocaleString() }}</dd>
            </template>
          </dl>
        </details>
      </div>
      <template #footer>
        <div class="ann-snapshot-footer">
          <Button @click="selected = null">{{ text('关闭', 'Close') }}</Button>
          <Button v-if="selected && canRestoreSnapshot" variant="ghost" :disabled="blocked" @click="restoreSnapshot(selected)">
            <RotateCcw :size="15" />
            {{ text('恢复为当前草稿', 'Restore to draft') }}
          </Button>
          <Button v-if="selected && canPublish" class="ann-snapshot-footer__primary" variant="primary" :disabled="blocked" @click="openSnapshotPublish(detail ?? selected)">
            {{ text('以此快照生成数据集', 'Publish from snapshot') }}
          </Button>
        </div>
      </template>
    </SideDrawer>

    <!-- 从历史快照生成数据集抽屉 -->
    <SideDrawer
      :open="!!publishVersionTarget"
      :title="text('以此快照生成数据集', 'Publish from snapshot')"
      :close-label="text('关闭', 'Close')"
      size="compact"
      plain
      :busy="publishing"
      @close="publishVersionTarget = null"
    >
      <div v-if="publishVersionTarget" class="ann-drawer-form ann-snapshot-publish">
        <section class="ann-drawer-section ann-snapshot-source">
          <h3>{{ text('来源快照', 'Source snapshot') }}</h3>
          <p><strong class="ann-snapshot-version">v{{ publishVersionTarget.number }}</strong><strong>{{ publishVersionTarget.description }}</strong></p>
          <p class="annotation-muted">
            {{ text('创建时间', 'Created at') }}
            <span>{{ formatSystemDateTime(publishVersionTarget.created_at, 'minutes') }}</span>
          </p>
        </section>
        <InlineError v-if="publishError" :message="publishError" />
        <fieldset class="ann-publish-target" :disabled="blocked || publishing">
          <legend class="ann-drawer-field__label">{{ text('目标数据集', 'Target dataset') }}</legend>
          <div class="ann-publish-target__options" role="radiogroup" :aria-label="text('目标数据集方式', 'Target dataset mode')" @change="targetModeChosen = true">
            <label>
              <input v-model="targetMode" type="radio" name="annotation-snapshot-dataset-target" value="existing" :disabled="!datasetOptions.length" />
              {{ text('已有数据集', 'Existing dataset') }}
            </label>
            <label>
              <input v-model="targetMode" type="radio" name="annotation-snapshot-dataset-target" value="new" />
              {{ text('新建数据集', 'New dataset') }}
            </label>
          </div>
          <Select v-if="targetMode === 'existing'" v-model="existingDatasetId" floating :disabled="blocked || publishing"
            :options="datasetOptions" :aria-label="text('选择已有数据集', 'Existing dataset')"
          />
          <input v-else v-model="newDatasetName" type="text" maxlength="255" :aria-label="text('新建数据集名称', 'New dataset name')" />
        </fieldset>
        <div class="ann-drawer-field">
          <span class="ann-drawer-field__label">{{ text('样本范围', 'Sample range') }}</span>
          <Select v-model="publishMode" floating :disabled="blocked || publishing" :options="modeOptions" :aria-label="text('样本范围', 'Sample range')" />
        </div>
        <AnnotationSplitControl v-if="publishMode === 'annotated'" v-model="ratios" :disabled="blocked || publishing" />
        <AnnotationSplitControl v-else-if="sourceRatios" :model-value="sourceRatios" disabled />
      </div>
      <template #footer>
        <Button :disabled="publishing" @click="publishVersionTarget = null">{{ text('取消', 'Cancel') }}</Button>
        <Button
          variant="primary"
          :disabled="blocked || publishing || !datasetIdValid"
          :loading="publishing"
          @click="void submitDirectPublish()"
        >
          {{ text('确认生成', 'Confirm publish') }}
        </Button>
      </template>
    </SideDrawer>
  </section>
</template>

<style scoped>
.annotation-versions {
  container: annotation-versions / inline-size;
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 14px;
  min-width: 0;
}
.ann-publish-workspace {
  display: grid;
  grid-template-columns: minmax(min-content, clamp(255px, 29cqi, 430px)) minmax(0, 1fr);
  align-items: stretch;
  gap: 12px;
  min-width: 0;
}
.ann-publish-card {
  display: flex;
  flex-direction: column;
  min-width: 0;
  gap: 14px;
  padding: 16px;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-md);
  background: var(--am-surface);
}
.ann-publish-card__title,
.ann-snapshot-heading h3 {
  margin: 0;
  font-size: 15px;
  font-weight: 650;
  color: var(--am-text-strong);
}
.ann-publish-card__form {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  align-content: start;
  gap: 14px;
}
.ann-publish-target {
  margin: 0;
  padding: 0;
  border: 0;
  min-width: 0;
  display: grid;
  gap: 9px;
}
.ann-publish-target legend { padding: 0 0 8px; }
.ann-publish-target__options {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px 16px;
}
.ann-publish-target__options label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
}
.ann-publish-target__options input { accent-color: var(--am-brand-primary); margin: 0; }
.ann-publish-target__options label:has(:disabled) { color: var(--am-text-disabled); }
.ann-publish-card__form textarea {
  min-height: 48px;
  min-width: 0;
  resize: vertical;
}
.ann-publish-card__submit,
.ann-snapshot-footer {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}
.ann-publish-card__submit {
  flex-wrap: nowrap;
  justify-content: flex-end;
  margin-block-start: auto;
}
.ann-publish-card__submit > button {
  flex: none;
  padding-inline: 8px;
  white-space: nowrap;
}
.ann-snapshot-footer { width: 100%; }
.ann-snapshot-footer__primary,
.ann-snapshot-heading__save { margin-inline-start: auto; }
.annotation-version-search {
  width: min(100%, 240px);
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
  gap: 8px;
  min-width: 0;
}
.ann-drawer-section p {
  margin: 0;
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
  padding-block: 10px;
}
.annotation-version-rules {
  border-block: 1px solid var(--am-border);
  min-width: 0;
}
.annotation-version-rules > p {
  overflow-wrap: anywhere;
  white-space: pre-wrap;
}
.annotation-version-rules[open] { padding-block-end: 10px; }
.ann-snapshot-meta {
  display: grid;
  grid-template-columns: max-content minmax(0, 1fr);
  gap: 10px 20px;
  margin: 0;
  font-size: 13px;
}
.ann-snapshot-meta dt { color: var(--am-text-muted); }
.ann-snapshot-meta dd {
  margin: 0;
  overflow-wrap: anywhere;
  white-space: pre-wrap;
}
.ann-snapshot-source {
  padding-block-end: 18px;
  border-block-end: 1px solid var(--am-border);
}
.ann-snapshot-source p {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  overflow-wrap: anywhere;
  gap: 8px;
}
.ann-snapshot-version {
  border-radius: 4px;
  padding: 2px 6px;
  background: var(--am-surface-muted);
}
.annotation-version-publications {
  display: grid;
  gap: 6px;
  margin: 0;
  padding: 0;
  list-style: none;
}
.annotation-version-publications small {
  margin-inline-start: 8px;
}
.ann-publication-link { color: var(--am-action-primary-strong); }
.annotation-version-publications .ann-publication-link {
  display: inline-flex;
  align-items: center;
  max-width: 100%;
  gap: 6px;
  overflow-wrap: anywhere;
}
.annotation-version-publications .ann-publication-link svg { flex: none; }
.ann-num {
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
.ann-versions-table :deep(table),
.ann-snapshot-samples :deep(table) { min-width: 0; }
.ann-versions-table .col-ver { width: 13%; }
.ann-versions-table .col-time { width: clamp(124px, 24cqi, 360px); }
.ann-versions-table .col-pub { width: 23%; }
.ann-versions-table .col-act { width: 70px; }
.ann-versions-table .ann-actions-cell { white-space: normal; }
.ann-snapshot-samples {
  max-height: clamp(150px, 41vh, 360px);
  scrollbar-width: thin;
}
.ann-snapshot-samples thead {
  position: sticky;
  inset-block-start: 0;
  z-index: 1;
}
.ann-snapshot-samples th:first-child { width: 49%; }
.ann-snapshot-samples :is(th, td):last-child { width: 66px; text-align: right; }
.ann-snapshot-sample-status { box-shadow: none; }
.ann-snapshot-detail :deep(.pagination-controls) { padding: 4px 0; border: 0; }
.ann-snapshot-detail :deep(.pagination-controls__actions) { width: auto; }

@container annotation-versions (width < 680px) {
  .ann-publish-workspace { grid-template-columns: minmax(0, 1fr); }
}
@container annotation-versions (width < 520px) {
  .ann-versions-table .col-time { width: 24%; }
  .ann-versions-table .col-act { width: 49px; }
  .ann-versions-table .ann-num { white-space: normal; }
  .ann-versions-table .ann-num .ann-ellipsis { white-space: normal; overflow-wrap: anywhere; }
}
</style>
