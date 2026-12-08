<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ArrowLeftRight, ChevronLeft, ChevronRight, X } from '@lucide/vue'
import Button from '@/shared/ui/components/Button.vue'
import Select from '@/shared/ui/components/Select.vue'
import StatusBadge from '@/shared/ui/data-display/StatusBadge.vue'
import EmptyState from '@/shared/ui/feedback/EmptyState.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import InlineMessage from '@/shared/ui/feedback/InlineMessage.vue'
import type { AnnotationJob } from '../services/annotation.service'
import * as baseApi from '../services/annotation.service'
import * as api from '../services/auto-annotation.service'
import { candidateAnchor, obbTransform, polygonPoints } from '../services/candidate-geometry'
import { useAnnotationText } from '../composables/useAnnotationText'

const props = defineProps<{
  job: AnnotationJob
  leftRunId: string
  rightRunId: string
}>()

const emit = defineEmits<{
  close: []
}>()

const { text } = useAnnotationText()

const loading = ref(true)
const error = ref('')
const data = ref<api.AutoAnnotationCompareResponse | null>(null)
const offset = ref(0)
const sampleIndex = ref(0)
const iouThreshold = ref(0.5)
const imageUrl = ref('')

const iouOptions = computed(() => [
  { value: '0.5', label: 'IoU ≥ 0.50' },
  { value: '0.75', label: 'IoU ≥ 0.75' },
])

let imageAbort: AbortController | undefined
let disposed = false

const currentSample = computed(() => data.value?.items[sampleIndex.value] ?? null)
const categoryMap = computed(
  () => new Map(props.job.rules.categories.map(cat => [cat.id, cat])),
)

function categoryColor(categoryId: number) {
  return categoryMap.value.get(categoryId)?.color || '#3b82f6'
}

function categoryName(categoryId: number, fallback: string) {
  return categoryMap.value.get(categoryId)?.name || fallback
}

function formatScore(score: number | null) {
  return score === null || score === undefined
    ? text('未提供分数', 'No score')
    : `${(score * 100).toFixed(1)}%`
}

function sourceSummary(run: api.AutoAnnotationRun) {
  const version =
    run.source.kind === 'workflow-app'
      ? run.source.display_version || run.source.workflow_app_version_id || '—'
      : run.source.model_version_id || '—'
  const threshold =
    run.score_threshold === null || run.score_threshold === undefined
      ? text('未限制阈值', 'No threshold')
      : `${text('阈值', 'Threshold')} ${run.score_threshold}`
  return `${run.source.name} (${version}) · ${threshold}`
}

function formatPct(value: number | null | undefined) {
  if (value === null || value === undefined || Number.isNaN(value)) return '—'
  return `${(value * 100).toFixed(1)}%`
}

async function loadComparison() {
  loading.value = true
  error.value = ''
  try {
    const res = await api.compareRuns(
      props.job.id,
      props.leftRunId,
      props.rightRunId,
      offset.value,
      20,
      ...(iouThreshold.value !== 0.5 ? [iouThreshold.value] : []),
    )
    if (disposed) return
    data.value = res
    sampleIndex.value = 0
  } catch (cause) {
    if (!disposed) error.value = (cause as Error).message
  } finally {
    if (!disposed) loading.value = false
  }
}

async function loadImage() {
  imageAbort?.abort()
  if (imageUrl.value) {
    URL.revokeObjectURL(imageUrl.value)
    imageUrl.value = ''
  }
  const target = currentSample.value
  if (!target) return
  const ctrl = new AbortController()
  imageAbort = ctrl
  try {
    const blob = await baseApi.getImage(props.job.id, target.sample_id, ctrl.signal)
    if (!ctrl.signal.aborted && !disposed) {
      imageUrl.value = URL.createObjectURL(blob)
    }
  } catch {
    if (!ctrl.signal.aborted && !disposed) imageUrl.value = ''
  }
}

function stepSample(delta: number) {
  const count = data.value?.items.length ?? 0
  if (!count) return
  const next = sampleIndex.value + delta
  if (next >= 0 && next < count) sampleIndex.value = next
}

watch([() => props.leftRunId, () => props.rightRunId, offset, iouThreshold], () => void loadComparison(), {
  immediate: true,
})
watch(() => currentSample.value?.sample_id, () => void loadImage(), { immediate: true })

onBeforeUnmount(() => {
  disposed = true
  imageAbort?.abort()
  if (imageUrl.value) URL.revokeObjectURL(imageUrl.value)
})
</script>

<template>
  <Teleport to="body">
    <div
      class="ann-compare-backdrop"
      role="dialog"
      aria-modal="true"
      :aria-label="text('试跑 A/B 对比', 'Trial A/B Comparison')"
      @click.self="emit('close')"
    >
      <section class="annotation-panel ann-compare-dialog">
        <header class="ann-compare-head">
          <div class="ann-row-actions">
            <ArrowLeftRight :size="16" />
            <strong>{{ text('自动标注试跑 A/B 视觉对比', 'Auto-label Trial A/B Visual Comparison') }}</strong>
            <span class="annotation-muted">
              {{ text('基于共有样本对齐参考集指标（若已复核）、候选分布与实测耗时', 'Compares reference metrics (if approved), candidate counts & latency') }}
            </span>
          </div>
          <Button size="sm" variant="ghost" :aria-label="text('关闭对比', 'Close')" @click="emit('close')">
            <X :size="16" />
          </Button>
        </header>

        <InlineError :message="error || null" />

        <EmptyState
          v-if="data && !data.items.length"
          :title="text('两次运行之间没有共同的样本可供对比', 'No overlapping samples between the two selected runs')"
        />

        <template v-else-if="data && currentSample">
          <div class="ann-compare-toolbar">
            <div class="ann-row-actions">
              <Button size="sm" variant="secondary" :disabled="sampleIndex <= 0" @click="stepSample(-1)">
                <ChevronLeft :size="14" />
                {{ text('上一张', 'Prev') }}
              </Button>
              <strong>{{ currentSample.file_name }}</strong>
              <span class="annotation-muted">{{ offset + sampleIndex + 1 }} / {{ data.total }}</span>
              <Button size="sm" variant="secondary" :disabled="sampleIndex >= data.items.length - 1" @click="stepSample(1)">
                {{ text('下一张', 'Next') }}
                <ChevronRight :size="14" />
              </Button>
            </div>
            <div class="ann-row-actions">
              <div v-if="job.task_type !== 'classification'" class="ann-compare-iou-select">
                <Select
                  :model-value="String(iouThreshold)"
                  floating
                  :options="iouOptions"
                  :aria-label="text('对比 IoU 阈值', 'Comparison IoU threshold')"
                  @update:model-value="iouThreshold = Number($event)"
                />
              </div>
              <template v-if="data.total > 20">
                <Button v-if="offset > 0" size="sm" variant="ghost" @click="offset = Math.max(0, offset - 20)">
                  {{ text('上一页', 'Prev page') }}
                </Button>
                <Button v-if="offset + 20 < data.total" size="sm" variant="ghost" @click="offset += 20">
                  {{ text('下一页', 'Next page') }}
                </Button>
              </template>
            </div>
          </div>

          <div
            v-if="data.left_metrics?.available && data.right_metrics?.available"
            class="ann-compare-metrics"
            :aria-label="text('参考集 A/B 量化对比', 'Reference metrics comparison')"
          >
            <div class="ann-compare-metric-box">
              <div class="ann-row-actions">
                <span class="annotation-badge">A</span>
                <StatusBadge
                  :tone="(data.left_metrics.f1 ?? -1) >= (data.right_metrics.f1 ?? -1) ? 'success' : 'neutral'"
                  :label="text(`基于 ${data.left_metrics.reference_sample_count} 张已复核样本`, `${data.left_metrics.reference_sample_count} approved`)"
                />
              </div>
              <div class="ann-compare-metric-nums">
                <span>P <strong>{{ formatPct(data.left_metrics.precision) }}</strong></span>
                <span>R <strong>{{ formatPct(data.left_metrics.recall) }}</strong></span>
                <span>F1 <strong>{{ formatPct(data.left_metrics.f1) }}</strong></span>
                <span v-if="job.task_type !== 'classification'">IoU <strong>{{ formatPct(data.left_metrics.mean_iou) }}</strong></span>
                <span>TP/FP/FN <strong>{{ data.left_metrics.tp }}/{{ data.left_metrics.fp }}/{{ data.left_metrics.fn }}</strong></span>
              </div>
            </div>
            <div class="ann-compare-metric-box">
              <div class="ann-row-actions">
                <span class="annotation-badge">B</span>
                <StatusBadge
                  :tone="(data.right_metrics.f1 ?? -1) >= (data.left_metrics.f1 ?? -1) ? 'success' : 'neutral'"
                  :label="text(`基于 ${data.right_metrics.reference_sample_count} 张已复核样本`, `${data.right_metrics.reference_sample_count} approved`)"
                />
              </div>
              <div class="ann-compare-metric-nums">
                <span>P <strong>{{ formatPct(data.right_metrics.precision) }}</strong></span>
                <span>R <strong>{{ formatPct(data.right_metrics.recall) }}</strong></span>
                <span>F1 <strong>{{ formatPct(data.right_metrics.f1) }}</strong></span>
                <span v-if="job.task_type !== 'classification'">IoU <strong>{{ formatPct(data.right_metrics.mean_iou) }}</strong></span>
                <span>TP/FP/FN <strong>{{ data.right_metrics.tp }}/{{ data.right_metrics.fp }}/{{ data.right_metrics.fn }}</strong></span>
              </div>
            </div>
          </div>
          <InlineMessage
            v-else-if="data.left_metrics && !data.left_metrics.available"
            tone="info"
            :message="text('共有样本中暂无已复核样本，暂不计算准确率与均值 IoU，仅展示候选数量、分布与实测耗时。', 'No approved samples overlap; showing candidate counts & latency only.')"
          />

          <div class="ann-compare-panes">
            <article
              v-for="side in [
                { key: 'left', tag: 'A', run: data.left_run, data: currentSample.left },
                { key: 'right', tag: 'B', run: data.right_run, data: currentSample.right },
              ]"
              :key="side.key"
              class="ann-compare-pane"
            >
              <div class="ann-compare-pane__meta">
                <div>
                  <span class="annotation-badge">{{ side.tag }}</span>
                  <strong>{{ sourceSummary(side.run) }}</strong>
                </div>
                <div class="ann-row-actions annotation-muted" style="font-size: 12px">
                  <span>{{ text('候选', 'Candidates') }}: <strong>{{ side.data.candidates.length }}</strong></span>
                  <span>{{ text('耗时', 'Latency') }}: <strong>{{ side.data.elapsed_ms !== null ? `${side.data.elapsed_ms} ms` : '—' }}</strong></span>
                </div>
              </div>

              <InlineError :message="side.data.error" />

              <div class="ann-compare-stage">
                <div v-if="imageUrl" class="ann-compare-canvas">
                  <img :src="imageUrl" :alt="currentSample.file_name" />
                  <svg
                    v-if="job.task_type !== 'classification'"
                    :viewBox="`0 0 ${currentSample.width} ${currentSample.height}`"
                    class="ann-compare-svg"
                  >
                    <g v-for="cand in side.data.candidates" :key="cand.id">
                      <template v-if="cand.object.polygons?.length">
                        <polygon
                          v-for="(poly, idx) in cand.object.polygons"
                          :key="`${cand.id}-${idx}`"
                          :points="polygonPoints(poly)"
                          fill="rgb(59 130 246 / 0.14)"
                          :stroke="categoryColor(cand.object.category_id)"
                          stroke-width="2"
                          stroke-dasharray="6 4"
                          vector-effect="non-scaling-stroke"
                        />
                      </template>
                      <rect
                        v-else-if="cand.object.bbox"
                        :x="cand.object.bbox[0]"
                        :y="cand.object.bbox[1]"
                        :width="cand.object.bbox[2]"
                        :height="cand.object.bbox[3]"
                        :transform="obbTransform(cand.object)"
                        fill="transparent"
                        :stroke="categoryColor(cand.object.category_id)"
                        stroke-width="2"
                        stroke-dasharray="6 4"
                        vector-effect="non-scaling-stroke"
                      />
                      <template v-if="job.task_type === 'pose' && cand.object.keypoints?.length">
                        <line
                          v-for="([a, b], edgeIdx) in job.rules.skeleton"
                          :key="`${cand.id}-edge-${edgeIdx}`"
                          v-show="cand.object.keypoints[a]?.[2] && cand.object.keypoints[b]?.[2]"
                          :x1="cand.object.keypoints[a]?.[0] ?? 0"
                          :y1="cand.object.keypoints[a]?.[1] ?? 0"
                          :x2="cand.object.keypoints[b]?.[0] ?? 0"
                          :y2="cand.object.keypoints[b]?.[1] ?? 0"
                          :stroke="categoryColor(cand.object.category_id)"
                          stroke-width="1.5"
                          vector-effect="non-scaling-stroke"
                        />
                        <circle
                          v-for="([kx, ky, kv], kpIdx) in cand.object.keypoints"
                          :key="`${cand.id}-kp-${kpIdx}`"
                          v-show="kv > 0"
                          :cx="kx"
                          :cy="ky"
                          r="4"
                          :fill="kv === 2 ? categoryColor(cand.object.category_id) : 'transparent'"
                          :stroke="categoryColor(cand.object.category_id)"
                          stroke-width="2"
                          vector-effect="non-scaling-stroke"
                        />
                      </template>
                      <text
                        v-if="candidateAnchor(cand.object)"
                        :x="candidateAnchor(cand.object)![0] + 4"
                        :y="Math.max(14, candidateAnchor(cand.object)![1] - 4)"
                        :fill="categoryColor(cand.object.category_id)"
                        font-size="13"
                        font-weight="600"
                      >
                        {{ categoryName(cand.object.category_id, cand.model_label) }} · {{ formatScore(cand.score) }}
                      </text>
                    </g>
                  </svg>
                </div>
                <div v-else class="annotation-muted">{{ loading ? text('加载中…', 'Loading…') : text('暂无图像', 'No image') }}</div>
              </div>

              <div class="ann-compare-list">
                <StatusBadge
                  v-for="cand in side.data.candidates"
                  :key="cand.id"
                  tone="neutral"
                  :label="`${categoryName(cand.object.category_id, cand.model_label)} · ${formatScore(cand.score)}`"
                />
                <span v-if="!side.data.candidates.length" class="annotation-muted">{{ text('零候选', 'Zero candidates') }}</span>
              </div>
            </article>
          </div>
        </template>
      </section>
    </div>
  </Teleport>
</template>

<style scoped>
.ann-compare-backdrop {
  position: fixed;
  inset: 0;
  z-index: 900;
  background: rgb(15 23 42 / 0.65);
  display: grid;
  place-items: center;
  padding: 20px;
}
.ann-compare-dialog {
  width: min(1240px, 100%);
  max-height: calc(100vh - 40px);
  overflow: auto;
  display: grid;
  gap: 12px;
}
.ann-compare-head,
.ann-compare-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
}
.ann-compare-iou-select {
  min-width: 132px;
}
.ann-compare-metrics {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}
.ann-compare-metric-box {
  display: grid;
  gap: 6px;
  padding: 10px 12px;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-sm);
  background: var(--am-surface-soft);
}
.ann-compare-metric-nums {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 14px;
  font-size: 12px;
  color: var(--am-text-muted);
  font-variant-numeric: tabular-nums;
}
.ann-compare-metric-nums strong {
  color: var(--am-text-strong);
}
.ann-compare-panes {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 14px;
}
.ann-compare-pane {
  border: 1px solid var(--am-border);
  border-radius: 8px;
  padding: 12px;
  display: grid;
  grid-template-rows: auto;
  align-content: start;
  gap: 10px;
  background: var(--am-surface-muted);
}
.ann-compare-pane__meta {
  display: grid;
  align-content: start;
  gap: 4px;
  min-height: 44px;
}
.ann-compare-stage {
  background: #14171c;
  border-radius: 6px;
  height: 360px;
  display: grid;
  place-items: center;
  padding: 8px;
  overflow: hidden;
}
.ann-compare-canvas {
  position: relative;
  display: inline-block;
  max-width: 100%;
  max-height: 344px;
}
.ann-compare-canvas img {
  display: block;
  max-width: 100%;
  max-height: 344px;
}
.ann-compare-svg {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  pointer-events: none;
}
.ann-compare-list {
  display: flex;
  flex-wrap: wrap;
  align-content: flex-start;
  max-height: 152px;
  overflow: auto;
  gap: 6px;
  font-size: 12px;
}
@media (max-width: 960px) {
  .ann-compare-metrics,
  .ann-compare-panes {
    grid-template-columns: 1fr;
  }
}
</style>
