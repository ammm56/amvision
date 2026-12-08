<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { Database, RotateCcw, Save } from '@lucide/vue'
import { useRouter } from 'vue-router'
import { useSessionStore } from '@/app/stores/session.store'
import { formatSystemDateTime } from '@/shared/formatters/date-time'
import Button from '@/shared/ui/components/Button.vue'
import ResourceTable from '@/shared/ui/data-display/ResourceTable.vue'
import StatusBadge, { type StatusBadgeTone } from '@/shared/ui/data-display/StatusBadge.vue'
import PaginationControls from '@/shared/ui/components/PaginationControls.vue'
import ResourceMenu from '@/shared/ui/components/ResourceMenu.vue'
import SearchField from '@/shared/ui/components/SearchField.vue'
import Select from '@/shared/ui/components/Select.vue'
import SideDrawer from '@/shared/ui/components/SideDrawer.vue'
import EmptyState from '@/shared/ui/feedback/EmptyState.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import { useAnnotationText } from '../composables/useAnnotationText'
import * as api from '../services/annotation.service'

const props = defineProps<{ job: api.AnnotationJob; refresh: number; blocked: boolean }>()
const emit = defineEmits<{ save: []; restore: [version: api.AnnotationVersion]; publish: [version: api.AnnotationVersion] }>()
const router = useRouter()
const session = useSessionStore()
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
const knownVersions = ref<api.AnnotationVersion[]>([])
const baseline = ref('')

const baselineOptions = computed(() => knownVersions.value.map(row => ({ value: row.id, label: `v${row.number}` })))
const allowedActions = computed(() => [
  ...(session.hasScopes(['annotations:publish', 'datasets:write'])
    ? [{ id: 'publish', label: text('生成数据集版本', 'Publish dataset version'), icon: Database, disabled: props.blocked }]
    : []),
  ...(session.hasScopes(['annotations:manage'])
    ? [{ id: 'restore', label: text('恢复为草稿', 'Restore draft'), icon: RotateCcw, disabled: props.blocked }]
    : []),
])

const statuses = ['unannotated', 'draft', 'pending_review', 'approved', 'returned', 'skipped']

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
      if (request.signal.aborted) return
      response.value = result
      if (result.items.length) {
        const rows = new Map(knownVersions.value.map(row => [row.id, row]))
        for (const row of result.items) rows.set(row.id, row)
        knownVersions.value = [...rows.values()].sort((left, right) => right.number - left.number)
        if (!baseline.value) baseline.value = knownVersions.value[1]?.id ?? ''
      }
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

function showVersion(version: api.AnnotationVersion) {
  detailOffset.value = 0
  selected.value = version
}

function compare(version: api.AnnotationVersion) {
  void router.push({
    path: `/annotations/${encodeURIComponent(props.job.id)}/versions/compare`,
    query: { before: baseline.value, after: version.id },
  })
}

function runAction(action: string, version: api.AnnotationVersion) {
  if (action === 'restore') emit('restore', version)
  if (action === 'publish') emit('publish', version)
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
  if (sampleStatus === 'approved') return 'success'
  if (sampleStatus === 'pending_review' || sampleStatus === 'draft') return 'warning'
  if (sampleStatus === 'returned') return 'danger'
  return 'neutral'
}
</script>

<template>
  <section class="annotation-versions">
    <div class="annotation-toolbar">
      <SearchField
        v-model="search"
        class="annotation-version-search"
        maxlength="200"
        :placeholder="text('搜索版本说明', 'Search version descriptions')"
        :aria-label="text('搜索版本说明', 'Search version descriptions')"
        :clear-label="text('清除搜索', 'Clear search')"
        @keydown.enter="applySearch"
      />
      <span class="grow" />
      <label v-if="baselineOptions.length > 1" class="annotation-version-baseline">
        <span class="ann-filter-label">{{ text('对比基准', 'Baseline') }}</span>
        <Select
          v-model="baseline"
          floating
          :options="baselineOptions"
          :aria-label="text('对比基准', 'Comparison baseline')"
        />
      </label>
      <Button v-if="session.hasScopes(['annotations:write'])" variant="primary" :disabled="blocked" @click="emit('save')">
        <Save :size="15" />
        {{ text('保存标注版本', 'Save version') }}
      </Button>
    </div>

    <InlineError v-if="error" :message="error" />
    <p v-if="loading && !response" class="annotation-muted" role="status">{{ text('正在读取版本…', 'Loading versions…') }}</p>

    <ResourceTable
      v-if="response?.items.length"
      class="ann-table-wrap ann-table ann-versions-table"
      :label="text('标注版本', 'Annotation versions')"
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
          <th>{{ text('已通过', 'Approved') }}</th>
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
          <td class="ann-num">{{ version.summary ? (version.summary.counts.approved ?? 0) : '—' }}</td>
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
              <Button
                size="sm"
                variant="ghost"
                class="ui-button--row-view"
                :disabled="!baseline || baseline === version.id"
                @click="compare(version)"
              >
                {{ text('对比', 'Compare') }}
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
      :title="query ? text('未找到匹配的版本', 'No matching versions') : text('还没有保存标注版本', 'No annotation versions saved yet')"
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
      {{ text('标注版本保存不可变内容快照，恢复版本会先保留当前草稿并创建新草稿修订。', 'Annotation versions are immutable snapshots. Restoring creates a new draft revision.') }}
    </p>

    <SideDrawer
      :open="!!selected"
      :title="selected ? `${text('标注版本', 'Annotation version')} v${selected.number}` : ''"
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
            <small>{{ text('已通过', 'Approved') }}</small>
            <strong>{{ selected.summary.counts.approved ?? 0 }}</strong>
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
          <h3>{{ text('已发布数据集关联', 'Published dataset versions') }}</h3>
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
          <p v-else class="annotation-muted">{{ text('暂未由此版本生成数据集版本。', 'No dataset versions published from this snapshot.') }}</p>
        </section>

        <InlineError v-if="detailError" :message="detailError" />
        <p v-else-if="detailLoading" class="annotation-muted">{{ text('正在读取版本样本…', 'Loading version samples…') }}</p>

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

          <ResourceTable v-if="detail.snapshot.samples.length" class="ann-table-wrap ann-table" :label="text('版本样本', 'Version samples')">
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
          <p v-else class="annotation-muted">{{ text('此版本没有样本', 'This version has no samples') }}</p>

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
          v-if="selected && session.hasScopes(['annotations:publish', 'datasets:write']) && !blocked"
          variant="primary"
          @click="emit('publish', selected)"
        >
          {{ text('以此版本生成数据集', 'Publish dataset') }}
        </Button>
      </template>
    </SideDrawer>
  </section>
</template>

<style scoped>
.annotation-versions {
  display: grid;
  gap: 14px;
  min-width: 0;
}
.annotation-version-search {
  width: min(100%, 340px);
}
.annotation-version-baseline {
  display: inline-flex;
  align-items: center;
  gap: 8px;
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
  min-width: 880px;
}
.ann-versions-table .col-ver { width: 58px; }
.ann-versions-table .col-desc { width: auto; }
.ann-versions-table .col-num { width: 64px; }
.ann-versions-table .col-author { width: 92px; }
.ann-versions-table .col-time { width: 134px; }
.ann-versions-table .col-pub { width: 124px; }
.ann-versions-table .col-act { width: 148px; }

@media (max-width: 1200px) {
  .ann-versions-table .col-ver { width: 56px; }
  .ann-versions-table .col-desc { width: auto; }
  .ann-versions-table .col-num { width: 64px; }
  .ann-versions-table .col-author { width: 78px; }
  .ann-versions-table .col-time { width: 134px; }
  .ann-versions-table .col-pub { width: 112px; }
  .ann-versions-table .col-act { width: 152px; }
}
</style>
