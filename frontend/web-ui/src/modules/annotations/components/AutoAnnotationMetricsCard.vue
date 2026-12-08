<script setup lang="ts">
import { computed } from 'vue'
import Select from '@/shared/ui/components/Select.vue'
import ResourceTable from '@/shared/ui/data-display/ResourceTable.vue'
import StatusBadge from '@/shared/ui/data-display/StatusBadge.vue'
import InlineMessage from '@/shared/ui/feedback/InlineMessage.vue'
import { useAnnotationText } from '../composables/useAnnotationText'
import type { AutoAnnotationReferenceMetrics } from '../services/auto-annotation.service'

const props = withDefaults(
  defineProps<{
    metrics: AutoAnnotationReferenceMetrics | null
    loading?: boolean
    iouThreshold?: number
    showIouSelector?: boolean
  }>(),
  {
    loading: false,
    iouThreshold: 0.5,
    showIouSelector: true,
  },
)

const emit = defineEmits<{
  'update:iouThreshold': [value: number]
}>()

const { text } = useAnnotationText()

const iouOptions = computed(() => [
  { value: '0.5', label: 'IoU ≥ 0.50' },
  { value: '0.75', label: 'IoU ≥ 0.75' },
])

function formatPct(value: number | null) {
  if (value === null || value === undefined || Number.isNaN(value)) return '—'
  return `${(value * 100).toFixed(1)}%`
}
</script>

<template>
  <section
    v-if="metrics"
    class="annotation-panel ann-metrics-card"
    :aria-label="text('参考集量化评估', 'Reference set evaluation')"
  >
    <header class="ann-metrics-card__head">
      <div class="ann-row-actions">
        <strong>{{ text('参考集量化评估', 'Reference Evaluation') }}</strong>
        <StatusBadge
          :tone="metrics.available ? 'info' : 'neutral'"
          :label="
            metrics.available
              ? text(`基于 ${metrics.reference_sample_count} 张已复核参考样本`, `${metrics.reference_sample_count} approved samples`)
              : text('暂无参考样本', 'No reference samples')
          "
        />
        <span v-if="metrics.available && metrics.geometry_mode === 'polygon_bbox'" class="annotation-muted">
          {{ text('按外接框口径匹配', 'Polygon bbox IoU') }}
        </span>
      </div>

      <div v-if="showIouSelector && metrics.task_type !== 'classification'" class="ann-metrics-card__controls">
        <Select
          :model-value="String(iouThreshold)"
          floating
          :disabled="loading"
          :options="iouOptions"
          :aria-label="text('评估 IoU 阈值', 'Evaluation IoU threshold')"
          @update:model-value="emit('update:iouThreshold', Number($event))"
        />
      </div>
    </header>

    <InlineMessage
      v-if="!metrics.available"
      tone="info"
      :message="
        text(
          '当前运行覆盖样本中暂无已复核样本，无法计算 Precision / Recall / IoU；仅展示候选分布，请先复核部分样本作为参考集。',
          'No approved reference samples overlap this run yet; precision/recall/IoU require approved reference samples.',
        )
      "
    />

    <template v-else>
      <div class="ann-metrics-kpis">
        <div class="ann-stat-cell">
          <small>{{ text('精确率 (Precision)', 'Precision') }}</small>
          <strong>{{ formatPct(metrics.precision) }}</strong>
        </div>
        <div class="ann-stat-cell">
          <small>{{ text('召回率 (Recall)', 'Recall') }}</small>
          <strong>{{ formatPct(metrics.recall) }}</strong>
        </div>
        <div class="ann-stat-cell">
          <small>F1</small>
          <strong>{{ formatPct(metrics.f1) }}</strong>
        </div>
        <div class="ann-stat-cell">
          <small>{{ metrics.task_type === 'classification' ? text('匹配命中 (TP)', 'Matched (TP)') : text('均值 IoU', 'Mean IoU') }}</small>
          <strong>
            {{ metrics.task_type === 'classification' ? `${metrics.tp} / ${metrics.gt_count}` : formatPct(metrics.mean_iou) }}
          </strong>
        </div>
        <div class="ann-stat-cell">
          <small>TP / FP / FN</small>
          <strong>{{ metrics.tp }} / {{ metrics.fp }} / {{ metrics.fn }}</strong>
        </div>
      </div>

      <ResourceTable
        v-if="metrics.per_class.length"
        embedded
        class="ann-table-wrap ann-table"
        :label="text('按类别量化指标', 'Per-class reference metrics')"
      >
        <thead>
          <tr>
            <th>{{ text('类别', 'Class') }}</th>
            <th>{{ text('真值', 'GT') }}</th>
            <th>{{ text('候选', 'Pred') }}</th>
            <th>TP / FP / FN</th>
            <th>Precision</th>
            <th>Recall</th>
            <th>F1</th>
            <th v-if="metrics.task_type !== 'classification'">{{ text('均值 IoU', 'Mean IoU') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in metrics.per_class" :key="row.category_id">
            <td>
              <span class="ann-class-tag">
                <i class="ann-color-dot" :style="{ background: row.color }" />
                <span>{{ row.category_name }}</span>
              </span>
            </td>
            <td class="ann-num">{{ row.gt_count }}</td>
            <td class="ann-num">{{ row.pred_count }}</td>
            <td class="ann-num">{{ row.tp }} / {{ row.fp }} / {{ row.fn }}</td>
            <td class="ann-num">{{ formatPct(row.precision) }}</td>
            <td class="ann-num">{{ formatPct(row.recall) }}</td>
            <td class="ann-num">{{ formatPct(row.f1) }}</td>
            <td v-if="metrics.task_type !== 'classification'" class="ann-num">{{ formatPct(row.mean_iou) }}</td>
          </tr>
        </tbody>
      </ResourceTable>
    </template>
  </section>
</template>

<style scoped>
.ann-metrics-card {
  display: grid;
  gap: 12px;
}
.ann-metrics-card__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 12px;
}
.ann-metrics-card__controls {
  min-width: 140px;
}
.ann-metrics-kpis {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
  gap: 10px;
}
.ann-stat-cell {
  display: grid;
  gap: 4px;
  padding: 10px 12px;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-sm);
  background: var(--am-surface-soft);
}
.ann-stat-cell small {
  font-size: 12px;
  color: var(--am-text-muted);
}
.ann-stat-cell strong {
  font-size: 16px;
  color: var(--am-text-strong);
  font-variant-numeric: tabular-nums;
}
.ann-class-tag {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.ann-color-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  flex-shrink: 0;
}
</style>
