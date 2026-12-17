<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { RefreshCw } from '@lucide/vue'
import Button from '@/shared/ui/components/Button.vue'
import SideDrawer from '@/shared/ui/components/SideDrawer.vue'
import StatusBadge from '@/shared/ui/data-display/StatusBadge.vue'
import EmptyState from '@/shared/ui/feedback/EmptyState.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import InlineMessage from '@/shared/ui/feedback/InlineMessage.vue'
import { useAnnotationText } from '../composables/useAnnotationText'
import * as api from '../services/annotation.service'
import type { AutoAnnotationPreviewItem, AutoAnnotationPreviewResponse } from '../services/auto-annotation.service'
import { candidateAnchor, obbTransform, polygonPoints } from '../services/candidate-geometry'

const props = defineProps<{
  open: boolean
  jobId: string
  categories: api.Category[]
  loading: boolean
  error: string
  preview: AutoAnnotationPreviewResponse | null
}>()

const emit = defineEmits<{ close: []; retry: [] }>()

const { text } = useAnnotationText()
const imageUrls = ref<Record<string, string>>({})
let imageLoadAbort: AbortController | null = null

const categoryMap = computed(() => new Map(props.categories.map(c => [c.id, c])))

function revokeAllUrls() {
  for (const url of Object.values(imageUrls.value)) {
    URL.revokeObjectURL(url)
  }
  imageUrls.value = {}
}

async function loadPreviewImages() {
  imageLoadAbort?.abort()
  revokeAllUrls()
  if (!props.open || !props.preview?.items.length) return

  const controller = new AbortController()
  imageLoadAbort = controller

  await Promise.all(
    props.preview.items.map(async item => {
      try {
        const blob = await api.getImage(props.jobId, item.sample_id, controller.signal)
        if (controller.signal.aborted) return
        imageUrls.value = {
          ...imageUrls.value,
          [item.sample_id]: URL.createObjectURL(blob),
        }
      } catch {
        // 忽略中断或单图拉取失败
      }
    }),
  )
}

watch(
  () => [props.open, props.preview],
  () => {
    void loadPreviewImages()
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  imageLoadAbort?.abort()
  revokeAllUrls()
})

function colorFor(categoryId: number) {
  return categoryMap.value.get(categoryId)?.color || '#3385ff'
}

function labelFor(item: AutoAnnotationPreviewItem, obj: api.AnnotationObject, idx: number) {
  const name = categoryMap.value.get(obj.category_id)?.name || `#${obj.category_id}`
  const score = typeof item.scores[idx] === 'number' ? ` ${Math.round(item.scores[idx]! * 100)}%` : ''
  return `${name}${score}`
}
</script>

<template>
  <SideDrawer
    :open="open"
    :title="text('5 张样本预测效果预览（不落库）', '5-Sample Prediction Preview (Read-Only)')"
    :close-label="text('关闭', 'Close')"
    size="default"
    plain
    :busy="loading"
    @close="emit('close')"
  >
    <div class="ann-preview-body">
      <InlineMessage tone="info">
        {{
          text(
            '此预览仅将当前阈值与提示词配置试跑在最多 5 张样本上，不会修改任何样本标注状态，调整参数后可点击下方重试。',
            'Runs synchronously on up to 5 samples with current thresholds/prompts without saving to any sample.',
          )
        }}
      </InlineMessage>

      <InlineError v-if="error" :message="error" />

      <template v-if="preview?.warnings?.length">
        <InlineMessage v-for="warn in preview.warnings" :key="warn" tone="warning">
          {{ warn }}
        </InlineMessage>
      </template>

      <p v-if="loading && !preview" class="annotation-muted" role="status">
        {{ text('正在抽样运行模型推理，请稍候…', 'Running preview inference on 5 samples…') }}
      </p>

      <div v-else-if="preview?.items.length" class="ann-preview-grid">
        <article v-for="item in preview.items" :key="item.sample_id" class="ann-preview-card">
          <header class="ann-preview-card__head">
            <strong class="ann-ellipsis" :title="item.file_name">{{ item.file_name }}</strong>
            <div class="ann-row-actions">
              <StatusBadge
                v-if="!item.error && (item.verdict === 'anomaly' || item.verdict === 'normal')"
                :tone="item.verdict === 'anomaly' ? 'warning' : 'neutral'"
                :label="
                  item.verdict === 'anomaly'
                    ? text(
                        `判定 异常${typeof item.anomaly_score === 'number' ? ` · ${item.anomaly_score.toFixed(2)}` : ''}`,
                        `Anomaly${typeof item.anomaly_score === 'number' ? ` · ${item.anomaly_score.toFixed(2)}` : ''}`,
                      )
                    : text(
                        `判定 正常${typeof item.anomaly_score === 'number' ? ` · ${item.anomaly_score.toFixed(2)}` : ''}`,
                        `Normal${typeof item.anomaly_score === 'number' ? ` · ${item.anomaly_score.toFixed(2)}` : ''}`,
                      )
                "
              />
              <StatusBadge
                :tone="item.error ? 'danger' : item.objects.length ? 'success' : 'neutral'"
                :label="
                  item.error
                    ? text('推理失败', 'Error')
                    : text(`${item.objects.length} 个目标`, `${item.objects.length} objs`)
                "
              />
              <small v-if="item.elapsed_ms" class="annotation-muted">{{ Math.round(item.elapsed_ms) }} ms</small>
            </div>
          </header>

          <p v-if="item.error" class="ann-preview-card__err">{{ item.error }}</p>

          <div class="ann-preview-stage">
            <img
              v-if="imageUrls[item.sample_id]"
              :src="imageUrls[item.sample_id]"
              :alt="item.file_name"
              loading="lazy"
            />
            <span v-else class="annotation-muted">{{ text('加载原图…', 'Loading image…') }}</span>

            <svg
              v-if="item.width > 0 && item.height > 0 && imageUrls[item.sample_id]"
              class="ann-preview-overlay"
              :viewBox="`0 0 ${item.width} ${item.height}`"
              preserveAspectRatio="xMidYMid meet"
            >
              <g v-for="(obj, idx) in item.objects" :key="obj.id || idx">
                <polygon
                  v-for="(poly, pIdx) in obj.polygons || []"
                  :key="`p-${pIdx}`"
                  :points="polygonPoints(poly)"
                  :stroke="colorFor(obj.category_id)"
                  :fill="colorFor(obj.category_id)"
                  fill-opacity="0.18"
                  stroke-width="2.5"
                />
                <rect
                  v-if="obj.bbox && !(obj.polygons && obj.polygons.length)"
                  :x="obj.bbox[0]"
                  :y="obj.bbox[1]"
                  :width="obj.bbox[2]"
                  :height="obj.bbox[3]"
                  :transform="obbTransform(obj)"
                  :stroke="colorFor(obj.category_id)"
                  :fill="colorFor(obj.category_id)"
                  fill-opacity="0.14"
                  stroke-width="2.5"
                />
                <template v-if="obj.keypoints?.length">
                  <template v-for="(kp, kIdx) in obj.keypoints" :key="`kp-${kIdx}`">
                    <circle
                      v-if="kp[2] > 0"
                      :cx="kp[0]"
                      :cy="kp[1]"
                      r="4"
                      :fill="colorFor(obj.category_id)"
                    />
                  </template>
                </template>
                <text
                  v-if="candidateAnchor(obj)"
                  :x="candidateAnchor(obj)![0]"
                  :y="Math.max(14, candidateAnchor(obj)![1] - 4)"
                  :fill="colorFor(obj.category_id)"
                  font-size="14"
                  font-weight="600"
                  paint-order="stroke"
                  stroke="#0f172a"
                  stroke-width="3"
                >
                  {{ labelFor(item, obj, idx) }}
                </text>
              </g>
            </svg>
          </div>
        </article>
      </div>

      <EmptyState
        v-else-if="!loading && !error"
        :title="text('没有可预览的样本', 'No samples available for preview')"
      />
    </div>

    <template #footer>
      <Button variant="secondary" :disabled="loading" @click="emit('retry')">
        <RefreshCw :size="15" />
        {{ loading ? text('推理中…', 'Running…') : text('重新预览', 'Re-run Preview') }}
      </Button>
      <Button variant="primary" @click="emit('close')">
        {{ text('完成调参', 'Close') }}
      </Button>
    </template>
  </SideDrawer>
</template>

<style scoped>
.ann-preview-body {
  display: grid;
  gap: 14px;
}
.ann-preview-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(280px, 1fr));
  gap: 12px;
}
.ann-preview-card {
  display: grid;
  gap: 8px;
  padding: 10px;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-md, 8px);
  background: var(--am-surface-elevated, var(--am-surface));
}
.ann-preview-card__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.ann-preview-card__err {
  margin: 0;
  font-size: 12px;
  color: var(--am-danger-text);
}
.ann-preview-stage {
  position: relative;
  display: flex;
  align-items: center;
  justify-content: center;
  aspect-ratio: 4 / 3;
  overflow: hidden;
  border-radius: 6px;
  background: var(--am-surface-sunken, #111827);
}
.ann-preview-stage img {
  width: 100%;
  height: 100%;
  object-fit: contain;
  display: block;
}
.ann-preview-overlay {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  pointer-events: none;
}
</style>
