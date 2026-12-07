<script setup lang="ts">
import { computed, ref } from 'vue'
import { ChevronDown, ChevronRight, ChevronsLeft, ChevronsRight } from '@lucide/vue'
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
  collapsed: boolean
  statusFilter: string
  reviewMode: boolean
}>()

const emit = defineEmits<{
  'update:collapsed': [value: boolean]
  'update:statusFilter': [value: string]
  selectSample: [sampleId: string]
}>()

const { text, status } = useAnnotationText()
const countsExpanded = ref(false)

const filterOptions = computed(() => [
  { value: '', label: text('全部状态', 'All statuses') },
  ...['unannotated', 'draft', 'pending_review', 'approved', 'returned', 'skipped'].map(s => ({
    value: s,
    label: status(s),
  })),
])

const totalInJob = computed(() =>
  Object.values(props.job.counts).reduce((acc, count) => acc + count, 0),
)

const breakdownKeys = ['unannotated', 'draft', 'pending_review', 'approved', 'returned', 'skipped'] as const

function statusTone(value: string): StatusBadgeTone {
  if (value === 'approved') return 'success'
  if (value === 'pending_review') return 'info'
  if (value === 'draft' || value === 'returned') return 'warning'
  if (value === 'preparation_failed' || value === 'preparation_timed_out') return 'danger'
  return 'neutral'
}
</script>

<template>
  <aside v-if="collapsed" class="ann-queue-collapsed annotation-panel">
    <button
      type="button"
      class="ann-queue-expand-btn"
      :title="text('展开样本队列 ([)', 'Expand sample queue ([)')"
      :aria-label="text('展开样本队列', 'Expand sample queue')"
      @click="emit('update:collapsed', false)"
    >
      <ChevronsRight :size="16" />
      <span class="ann-queue-collapsed__label">{{ text('样本', 'Samples') }}</span>
      <small>{{ total }}</small>
    </button>
  </aside>

  <aside v-else class="ann-queue annotation-panel">
    <header class="ann-queue__header">
      <strong>{{ text('样本队列', 'Queue') }} ({{ total }})</strong>
      <button
        type="button"
        class="ann-icon-btn"
        :title="text('折叠样本队列 ([)', 'Collapse queue ([)')"
        :aria-label="text('折叠样本队列', 'Collapse queue')"
        @click="emit('update:collapsed', true)"
      >
        <ChevronsLeft :size="16" />
      </button>
    </header>

    <div class="ann-queue__filter">
      <Select
        :model-value="statusFilter"
        floating
        :disabled="reviewMode"
        :aria-label="text('队列状态筛选', 'Queue status filter')"
        :options="filterOptions"
        @update:model-value="emit('update:statusFilter', String($event))"
      />
    </div>

    <div class="ann-queue__list">
      <button
        v-for="item in samples"
        :key="item.id"
        type="button"
        class="ann-queue-item"
        :class="{ 'is-current': item.id === currentSampleId }"
        @click="emit('selectSample', item.id)"
      >
        <div class="ann-queue-item__thumb">
          <AnnotationImage :job="job.id" :sample="item.id" :alt="item.file_name" />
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
            <small v-if="key === 'approved' && (job.approved_negative_count ?? 0) > 0">
              ({{ text(`无目标 ${job.approved_negative_count}`, `${job.approved_negative_count} neg`) }})
            </small>
          </strong>
        </div>
      </div>
    </footer>
  </aside>
</template>

<style scoped>
.ann-queue-collapsed {
  display: flex;
  flex-direction: column;
  align-items: center;
  padding: 8px 4px;
  width: 42px;
}
.ann-queue-expand-btn {
  display: grid;
  justify-items: center;
  gap: 6px;
  padding: 8px 4px;
  border: 0;
  border-radius: var(--am-radius-sm);
  background: transparent;
  color: var(--am-text);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
}
.ann-queue-expand-btn:hover {
  background: var(--am-hover-surface);
}
.ann-queue-collapsed__label {
  writing-mode: vertical-rl;
  letter-spacing: 1px;
}
.ann-queue {
  display: grid;
  grid-template-rows: auto auto minmax(0, 1fr) auto;
  gap: 10px;
  padding: 10px;
  min-height: 0;
  overflow: hidden;
}
.ann-queue__header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  font-size: 13px;
  color: var(--am-text-strong);
}
.ann-icon-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 26px;
  height: 26px;
  border: 0;
  border-radius: 5px;
  background: transparent;
  color: var(--am-text-muted);
  cursor: pointer;
}
.ann-icon-btn:hover {
  background: var(--am-hover-surface);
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
  padding-right: 2px;
}
.ann-queue-item {
  display: grid;
  grid-template-columns: 58px minmax(0, 1fr);
  gap: 8px;
  align-items: center;
  width: 100%;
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
</style>
