<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ChevronDown, ChevronRight } from '@lucide/vue'
import { useResizeObserver } from '@vueuse/core'
import Select from '@/shared/ui/components/Select.vue'
import StatusBadge, { type StatusBadgeTone } from '@/shared/ui/data-display/StatusBadge.vue'
import AnnotationImage from './AnnotationImage.vue'
import * as api from '../services/annotation.service'
import { useAnnotationText } from '../composables/useAnnotationText'

const props = defineProps<{
  job: api.AnnotationJob
  samples: api.AnnotationSample[]
  currentSampleId: string
  total: number
  statusFilter: string
}>()

const emit = defineEmits<{
  'update:statusFilter': [value: string]
  selectSample: [sampleId: string]
}>()

const { text, status } = useAnnotationText()
const countsExpanded = ref(false)
const queueList = ref<HTMLElement | null>(null)

function scrollCurrentSampleIntoView() {
  const list = queueList.value
  const current = list?.querySelector('button[aria-current="true"]')
  if (!list || !current) return
  const bounds = list.getBoundingClientRect()
  const item = current.getBoundingClientRect()
  if (item.top < bounds.top) list.scrollTop += item.top - bounds.top
  else if (item.bottom > bounds.bottom) list.scrollTop += item.bottom - bounds.bottom
}

watch([queueList, () => props.currentSampleId, () => props.samples], scrollCurrentSampleIntoView, { flush: 'post' })
useResizeObserver(queueList, scrollCurrentSampleIntoView)

const filterOptions = computed(() => [
  { value: '', label: text('全部状态', 'All statuses') },
  ...(['unannotated', 'annotated', 'skipped'] as const).map(s => ({
    value: s,
    label: status(s),
  })),
])

const totalInJob = computed(() =>
  Object.values(props.job.counts).reduce((acc, count) => acc + count, 0),
)

const breakdownKeys = ['unannotated', 'annotated', 'skipped'] as const

function statusTone(value: string): StatusBadgeTone {
  if (value === 'annotated') return 'success'
  if (value === 'unannotated') return 'warning'
  if (value === 'preparation_failed' || value === 'preparation_timed_out') return 'danger'
  return 'neutral'
}
</script>

<template>
  <aside class="ann-queue annotation-panel" :aria-label="text('图片队列', 'Image queue')">
    <header class="ann-queue__header">
      <strong>{{ text('图片队列', 'Image queue') }} ({{ total }})</strong>
    </header>

    <div class="ann-queue__filter">
      <Select
        :model-value="statusFilter"
        floating
        :aria-label="text('图片队列状态筛选', 'Image queue status filter')"
        :options="filterOptions"
        @update:model-value="emit('update:statusFilter', String($event))"
      />
    </div>

    <div ref="queueList" class="ann-queue__list">
      <button
        v-for="item in samples"
        :key="item.id"
        type="button"
        class="ann-queue-item"
        :class="{ 'is-current': item.id === currentSampleId }"
        :aria-current="item.id === currentSampleId ? 'true' : undefined"
        @click="emit('selectSample', item.id)"
      >
        <div class="ann-queue-item__thumb">
          <AnnotationImage :job="job.id" :sample="item.id" alt="" />
        </div>
        <div class="ann-queue-item__meta">
          <span class="ann-queue-item__name" :title="item.file_name">{{ item.file_name }}</span>
          <span class="ann-queue-item__dim">{{ item.width }} × {{ item.height }}</span>
          <StatusBadge :tone="statusTone(item.status)" :label="status(item.status)" />
        </div>
      </button>
      <p v-if="!samples.length" class="annotation-muted" style="text-align: center; padding: 12px 4px">
        {{ text('当前筛选无样本', 'No samples') }}
      </p>
    </div>

    <footer class="ann-queue__summary">
      <button
        type="button"
        class="ann-queue__summary-toggle"
        :aria-expanded="countsExpanded"
        @click="countsExpanded = !countsExpanded"
      >
        <span>{{ text(`共 ${totalInJob} 张`, `${totalInJob} total`) }}</span>
        <component :is="countsExpanded ? ChevronDown : ChevronRight" :size="14" />
      </button>
      <div v-if="countsExpanded" class="ann-queue__breakdown">
        <div v-for="key in breakdownKeys" :key="key" class="ann-queue__breakdown-row">
          <span>{{ status(key) }}</span>
          <strong>
            {{ job.counts[key] ?? 0 }}
          </strong>
        </div>
      </div>
    </footer>
  </aside>
</template>

<style scoped>
.ann-queue {
  display: grid;
  grid-template-rows: auto auto minmax(0, 1fr) auto;
  gap: 10px;
  padding: 10px;
  min-height: 0;
  min-width: 0;
  overflow: hidden;
}
.ann-queue__header {
  font-size: 13px;
  color: var(--am-text-strong);
}
.ann-queue__filter :deep(.ui-select) {
  width: 100%;
}
.ann-queue__list {
  display: grid;
  align-content: start;
  gap: 8px;
  overflow-y: auto;
  overflow-x: hidden;
  padding-inline-end: 2px;
  scrollbar-width: thin;
}
.ann-queue-item {
  display: grid;
  grid-template-columns: 58px minmax(0, 1fr);
  gap: 8px;
  align-items: center;
  width: 100%;
  min-width: 0;
  padding: 6px;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-sm);
  background: var(--am-surface);
  color: inherit;
  text-align: left;
  cursor: pointer;
  transition: border-color var(--am-motion-fast), background-color var(--am-motion-fast);
}
.ann-queue-item:hover {
  background: var(--am-hover-surface);
}
.ann-queue-item.is-current {
  border-color: var(--am-brand-primary);
  background: var(--am-action-soft);
}
.ann-queue-item:focus-visible {
  outline: 2px solid var(--am-focus-ring);
  outline-offset: -2px;
}
.ann-queue-item__thumb {
  width: 58px;
  height: 44px;
  border-radius: 4px;
  overflow: hidden;
  background: var(--am-surface-muted);
}
.ann-queue-item__thumb :deep(img) {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}
.ann-queue-item__meta {
  min-width: 0;
  display: grid;
  gap: 2px;
  justify-items: start;
}
.ann-queue-item__name {
  width: 100%;
  font-size: 12px;
  font-weight: 500;
  color: var(--am-text-strong);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.ann-queue-item__dim {
  font-size: 11px;
  color: var(--am-text-muted);
}
.ann-queue__summary {
  border-top: 1px solid var(--am-border);
  padding-top: 8px;
  display: grid;
  gap: 6px;
}
.ann-queue__summary-toggle {
  display: flex;
  align-items: center;
  justify-content: space-between;
  border: 0;
  background: transparent;
  color: var(--am-text);
  font: inherit;
  font-size: 12px;
  font-weight: 600;
  padding: 2px 4px;
  cursor: pointer;
}
.ann-queue__breakdown {
  display: grid;
  gap: 3px;
  padding: 4px;
  font-size: 12px;
}
.ann-queue__breakdown-row {
  display: flex;
  justify-content: space-between;
  color: var(--am-text-muted);
  font-variant-numeric: tabular-nums;
}
.ann-queue__breakdown-row strong {
  color: var(--am-text-strong);
  font-weight: 500;
}

@container annotation-editor (width < 960px) {
  .ann-queue { padding: 8px; gap: 8px; }
  .ann-queue-item { grid-template-columns: 42px minmax(0, 1fr); gap: 5px; padding: 4px; }
  .ann-queue-item__thumb { width: 42px; height: 36px; }
}
</style>
