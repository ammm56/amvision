<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ArrowLeft } from '@lucide/vue'
import Button from '@/shared/ui/components/Button.vue'
import PaginationControls from '@/shared/ui/components/PaginationControls.vue'
import SearchField from '@/shared/ui/components/SearchField.vue'
import Select from '@/shared/ui/components/Select.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import AnnotationCanvas from '../components/AnnotationCanvas.vue'
import AnomalyTools from '../components/AnomalyTools.vue'
import SemanticMaskTools from '../components/SemanticMaskTools.vue'
import InstanceSegmentationTools from '../components/InstanceSegmentationTools.vue'
import * as api from '../services/annotation.service'
import { useAnnotationText } from '../composables/useAnnotationText'
import '../annotations.css'

const route = useRoute()
const router = useRouter()
const { text, status } = useAnnotationText()

const job = computed(() => String(route.params.jobId))
const versions = ref<api.AnnotationVersion[]>([])
const before = ref('')
const after = ref('')
const result = ref<api.VersionComparison | null>(null)
const selected = ref('')
const error = ref('')
const loading = ref(false)
const query = ref('')
const changedOnly = ref(true)
const offset = ref(0)
const limit = 40
const mode = ref('overlay')

const semantic = computed(() => result.value?.task_type === 'semantic-segmentation')
const displayMode = computed(() => (semantic.value && mode.value === 'overlay' ? 'side-by-side' : mode.value))
const versionOptions = computed(() => versions.value.map(v => ({ value: v.id, label: `v${v.number}${v.description ? ` · ${v.description}` : ''}` })))
const row = computed(() => result.value?.items.find(s => s.id === selected.value))
const sample = computed(() => row.value?.after || row.value?.before)

const categories = computed<api.Category[]>(() =>
  mode.value === 'overlay'
    ? [
        { id: 0, name: text('新增', 'Added'), color: '#00a36c', description: '', enabled: true },
        { id: 1, name: text('删除', 'Deleted'), color: '#e45757', description: '', enabled: true },
        { id: 2, name: text('修改前', 'Before change'), color: '#db9a20', description: '', enabled: true },
        { id: 3, name: text('修改后', 'After change'), color: '#3385ff', description: '', enabled: true },
      ]
    : result.value?.rules[mode.value === 'before' ? 'before' : 'after'].categories || [],
)

const draft = computed<api.Draft>(() => {
  if (mode.value !== 'overlay') {
    return (
      row.value?.[mode.value === 'before' ? 'before' : 'after']?.draft || {
        objects: [],
        disposition: 'normal',
        reason: '',
        is_anomalous: null,
      }
    )
  }
  const objects = row.value
    ? [
        ...row.value.added.map(o => ({ ...o, id: `added-${o.id}`, category_id: 0 })),
        ...row.value.deleted.map(o => ({ ...o, id: `deleted-${o.id}`, category_id: 1 })),
        ...row.value.modified.flatMap(o => [
          { ...o.before, id: `before-${o.before.id}`, category_id: 2 },
          { ...o.after, id: `after-${o.after.id}`, category_id: 3 },
        ]),
      ]
    : []
  return { objects, disposition: 'normal', reason: '', is_anomalous: null }
})

let epoch = 0
async function load() {
  if (!before.value || !after.value) return
  const ticket = ++epoch
  error.value = ''
  loading.value = true
  try {
    const value = await api.compareVersions(job.value, before.value, after.value, query.value, changedOnly.value, offset.value)
    if (ticket !== epoch) return
    result.value = value
    if (!value.items.some(s => s.id === selected.value)) selected.value = value.items[0]?.id || ''
  } catch (e) {
    if (ticket === epoch) error.value = (e as Error).message
  } finally {
    if (ticket === epoch) loading.value = false
  }
}

watch(
  [job, () => route.query.before, () => route.query.after],
  async ([jobId, initialBefore, initialAfter], _old, onCleanup) => {
    const request = new AbortController()
    onCleanup(() => request.abort())
    epoch++
    result.value = null
    error.value = ''
    versions.value = []
    before.value = ''
    after.value = ''
    try {
      const response = await api.listVersions(jobId, undefined, request.signal)
      if (request.signal.aborted) return
      versions.value = response.items
      const hasVersion = (id: unknown): id is string =>
        typeof id === 'string' && response.items.some(version => version.id === id)
      after.value = hasVersion(initialAfter) ? initialAfter : versions.value[0]?.id || ''
      before.value = hasVersion(initialBefore)
        ? initialBefore
        : versions.value.find(version => version.id !== after.value)?.id || after.value
    } catch (e) {
      if (!request.signal.aborted) error.value = (e as Error).message
    }
  },
  { immediate: true },
)

watch([before, after, changedOnly], () => {
  offset.value = 0
  void load()
})
watch(offset, () => void load())
</script>

<template>
  <section class="annotation-page annotation-comparison">
    <header class="ann-page-header">
      <div class="ann-page-header__left">
        <Button variant="secondary" @click="router.push(`/annotations/${encodeURIComponent(job)}/versions`)">
          <ArrowLeft :size="15" />
          {{ text('返回版本列表', 'Back to versions') }}
        </Button>
        <h1 class="ann-page-header__title">{{ text('标注版本对比', 'Compare versions') }}</h1>
      </div>
      <div class="ann-page-header__actions">
        <Select v-model="before" floating :options="versionOptions" :aria-label="text('基准版本', 'Baseline version')" />
        <span class="annotation-muted">→</span>
        <Select v-model="after" floating :options="versionOptions" :aria-label="text('对比版本', 'Compared version')" />
      </div>
    </header>

    <InlineError v-if="error" :message="error" />

    <div v-if="result" class="ann-stats-strip">
      <div class="ann-stats-strip__item">
        <strong>{{ result.summary.changed_samples || 0 }}</strong>
        <span>{{ text('变化样本', 'Changed samples') }}</span>
      </div>
      <div class="ann-stats-strip__item">
        <strong class="is-ok">+{{ result.summary.added || 0 }}</strong>
        <span>{{ text('新增对象', 'Added') }}</span>
      </div>
      <div class="ann-stats-strip__item">
        <strong class="is-warn">~{{ result.summary.modified || 0 }}</strong>
        <span>{{ text('修改对象', 'Modified') }}</span>
      </div>
      <div class="ann-stats-strip__item">
        <strong class="is-bad">-{{ result.summary.deleted || 0 }}</strong>
        <span>{{ text('删除对象', 'Deleted') }}</span>
      </div>
      <div v-if="result.rules_changed" class="ann-stats-strip__item">
        <strong>{{ text('已变化', 'Changed') }}</strong>
        <span>{{ text('类别与规则', 'Rules') }}</span>
      </div>
    </div>

    <div class="annotation-panel" style="padding: 12px 16px">
      <div class="annotation-toolbar">
        <SearchField
          v-model="query"
          style="min-width: 220px; max-width: 300px"
          :placeholder="text('搜索样本文件名', 'Search samples')"
          @keydown.enter="offset = 0; load()"
        />
        <label style="display: inline-flex; align-items: center; gap: 6px; font-size: 13px; cursor: pointer">
          <input v-model="changedOnly" type="checkbox" />
          <span>{{ text('仅显示有变化的样本', 'Changed samples only') }}</span>
        </label>
        <span class="grow" />
        <Select
          :model-value="displayMode"
          floating
          fit-options
          :aria-label="text('显示方式', 'Display mode')"
          :options="[
            ...(!semantic ? [{ value: 'overlay', label: text('变化叠加视图', 'Change overlay') }] : []),
            { value: 'side-by-side', label: text('左右并排对比', 'Side by side') },
            { value: 'before', label: text('仅看基准版本', 'Baseline only') },
            { value: 'after', label: text('仅看对比版本', 'Compared only') },
          ]"
          @update:model-value="mode = String($event)"
        />
      </div>
    </div>

    <div class="comparison-layout">
      <aside class="comparison-samples">
        <button
          v-for="item in result?.items"
          :key="item.id"
          :class="{ selected: selected === item.id }"
          @click="selected = item.id"
        >
          <strong>{{ item.file_name }}</strong>
          <span v-if="!semantic">+{{ item.added.length }} / ~{{ item.modified.length }} / −{{ item.deleted.length }}</span>
          <span v-if="item.mask_changed">{{ text('掩膜变化', 'Mask changed') }}</span>
          <span v-if="item.image_label_changed">{{ text('图像标签变化', 'Image label changed') }}</span>
          <span v-if="item.review_changed">{{ status(item.before?.status || '') }} → {{ status(item.after?.status || '') }}</span>
          <span v-if="item.disposition_changed">{{ text('样本处置变化', 'Disposition changed') }}</span>
        </button>
        <div v-if="!result?.items.length" class="annotation-muted">{{ text('当前筛选没有样本', 'No samples in this filter') }}</div>
      </aside>

      <section class="comparison-image" :class="{ 'comparison-image--paired': displayMode === 'side-by-side' }">
        <template v-if="displayMode === 'side-by-side' && row && result">
          <figure v-for="side in (['before', 'after'] as const)" :key="side">
            <figcaption>{{ side === 'before' ? text('基准版本', 'Baseline version') : text('对比版本', 'Compared version') }}</figcaption>
            <SemanticMaskTools
              v-if="semantic && row[side]"
              :key="row[side].id"
              :job="job"
              :sample="row[side]"
              :draft="row[side].draft"
              :categories="result.rules[side].categories"
              readonly
              :saving="false"
            />
            <InstanceSegmentationTools
              v-else-if="result.task_type === 'segmentation' && row[side]"
              :key="row[side].id"
              :job="job"
              :sample="row[side]"
              :draft="row[side].draft"
              :categories="result.rules[side].categories"
              readonly
              :selected="null"
            />
            <AnomalyTools
              v-else-if="result.task_type === 'anomaly' && row[side]"
              :key="row[side].id"
              :job="job"
              :sample="row[side]"
              :draft="row[side].draft"
              :categories="result.rules[side].categories"
              readonly
              :selected="null"
              :required="result.rules[side].anomaly_region_required ?? false"
            />
            <AnnotationCanvas
              v-else-if="row[side]"
              :job="job"
              :sample="row[side]"
              :draft="row[side].draft"
              :categories="result.rules[side].categories"
              :point-names="result.rules[side].keypoint_names"
              :skeleton="result.rules[side].skeleton"
              :category="0"
              tool="pan"
              readonly
              :selected="null"
            />
            <p v-else class="annotation-muted">{{ text('该版本没有此样本', 'Sample absent in this version') }}</p>
          </figure>
        </template>
        <SemanticMaskTools
          v-else-if="semantic && sample"
          :key="sample.id"
          :job="job"
          :sample="sample"
          :draft="draft"
          :categories="categories"
          readonly
          :saving="false"
        />
        <InstanceSegmentationTools
          v-else-if="result?.task_type === 'segmentation' && sample"
          :key="sample.id"
          :job="job"
          :sample="sample"
          :draft="draft"
          :categories="categories"
          readonly
          :selected="null"
        />
        <AnomalyTools
          v-else-if="result?.task_type === 'anomaly' && sample"
          :key="sample.id"
          :job="job"
          :sample="sample"
          :draft="{ ...draft, is_anomalous: sample.draft.is_anomalous }"
          :categories="categories"
          readonly
          :selected="null"
          :required="result.rules[mode === 'before' ? 'before' : 'after'].anomaly_region_required ?? false"
        />
        <AnnotationCanvas
          v-else-if="sample && result"
          :job="job"
          :sample="sample"
          :draft="draft"
          :categories="categories"
          :point-names="result.rules[mode === 'before' ? 'before' : 'after'].keypoint_names"
          :skeleton="result.rules[mode === 'before' ? 'before' : 'after'].skeleton"
          :category="0"
          tool="pan"
          readonly
          :selected="null"
        />
      </section>
    </div>

    <PaginationControls
      v-if="result && result.total > limit"
      :offset="offset"
      :limit="limit"
      :item-count="result.items.length"
      :total-count="result.total"
      :page-sizes="[]"
      :disabled="loading"
      @previous="offset = Math.max(0, offset - limit)"
      @next="offset += limit"
      @go="offset = $event"
    />

    <details v-if="result?.rules_changed" class="annotation-panel">
      <summary style="cursor: pointer; font-weight: 600">{{ text('查看类别与规则变化', 'Class and rule changes') }}</summary>
      <div class="comparison-rules">
        <section v-for="side in (['before', 'after'] as const)" :key="side">
          <h2>{{ side === 'before' ? text('基准版本', 'Baseline version') : text('对比版本', 'Compared version') }}</h2>
          <p v-for="c in result.rules[side].categories" :key="c.id">
            {{ c.id }} · {{ c.name }} · {{ c.enabled ? text('启用', 'Enabled') : text('禁用', 'Disabled') }} · {{ c.description || '—' }}
          </p>
          <p>{{ result.rules[side].instructions }}</p>
        </section>
      </div>
    </details>
  </section>
</template>

<style scoped>
.annotation-comparison {
  min-height: calc(100vh - 120px);
}
.comparison-layout {
  display: grid;
  grid-template-columns: minmax(220px, 260px) minmax(0, 1fr);
  gap: 16px;
  min-height: 56vh;
}
.comparison-samples {
  display: grid;
  align-content: start;
  gap: 6px;
  max-height: 70vh;
  overflow: auto;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-md);
  background: var(--am-surface);
  padding: 8px;
}
.comparison-samples button {
  display: grid;
  gap: 3px;
  text-align: left;
  padding: 10px;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-sm);
  background: transparent;
  color: inherit;
  cursor: pointer;
}
.comparison-samples button:hover {
  background: var(--am-hover-surface);
}
.comparison-samples button.selected {
  border-color: var(--am-brand-primary);
  background: var(--am-row-selected);
}
.comparison-samples strong {
  overflow-wrap: anywhere;
  font-size: 13px;
}
.comparison-samples span {
  font-size: 12px;
  color: var(--am-text-muted);
}
.comparison-image {
  display: grid;
  min-width: 0;
  min-height: 0;
  height: max(56vh, 420px);
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-md);
  background: var(--am-surface);
  overflow: hidden;
}
.comparison-image--paired {
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 1px;
  background: var(--am-border);
}
.comparison-image figure {
  display: grid;
  grid-template-rows: auto minmax(0, 1fr);
  margin: 0;
  min-width: 0;
  min-height: 0;
  background: var(--am-surface);
}
.comparison-image figcaption {
  padding: 8px 12px;
  border-bottom: 1px solid var(--am-border);
  font-size: 13px;
  font-weight: 600;
}
.comparison-rules {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
  gap: 16px;
  padding-top: 12px;
}
.comparison-rules h2 {
  font-size: 14px;
  margin: 0 0 8px;
}
.comparison-rules p {
  margin: 4px 0;
  font-size: 13px;
  overflow-wrap: anywhere;
}
@media (max-width: 1100px) {
  .comparison-layout,
  .comparison-image--paired {
    grid-template-columns: 1fr;
  }
}
</style>
