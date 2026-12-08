<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import {
  Check,
  Crosshair,
  ExternalLink,
  Film,
  RefreshCw,
  Sparkles,
  Square,
  Trash2,
  X,
} from '@lucide/vue'
import Button from '@/shared/ui/components/Button.vue'
import Select from '@/shared/ui/components/Select.vue'
import StatusBadge from '@/shared/ui/data-display/StatusBadge.vue'
import InlineMessage from '@/shared/ui/feedback/InlineMessage.vue'
import type { AnnotationJob, AnnotationObject, AnnotationSample } from '../services/annotation.service'
import type {
  AssistWorkflowSource,
  AutoAnnotationSource,
  InteractivePromptPoint,
  PropagationWorkflowSource,
  SampleCandidateGroup,
  VideoPropagateResponse,
} from '../services/auto-annotation.service'
import {
  formatWorkflowModelSessionBadge,
  isCpuWorkflowSession,
} from '../services/auto-annotation.service'
import { useAnnotationText } from '../composables/useAnnotationText'

const props = defineProps<{
  job: AnnotationJob
  sample: AnnotationSample
  readOnly: boolean
  candidateGroups: SampleCandidateGroup[]
  candidatesLoading: boolean
  deciding: boolean
  showPendingOnCanvas: boolean
  quickSources: AutoAnnotationSource[]
  quickBusy: boolean
  interactiveSupported: boolean
  assistSources: AssistWorkflowSource[]
  selectedAssistRuntimeId: string
  assistMode: 'off' | 'point' | 'box'
  assistBusy: boolean
  assistError: string
  assistPoints: InteractivePromptPoint[]
  assistBox: [number, number, number, number] | null
  previewObjects: AnnotationObject[]
  previewScores: (number | null)[]
  previewWarnings: string[]
  canRunAutoLabel: boolean
  draftObjectCount?: number
  propagationSources?: PropagationWorkflowSource[]
  selectedPropagationRuntimeId?: string
  propagateBusy?: boolean
  propagateError?: string
  propagateResult?: VideoPropagateResponse | null
}>()

const emit = defineEmits<{
  'update:showPendingOnCanvas': [value: boolean]
  'update:selectedAssistRuntimeId': [value: string]
  'update:selectedPropagationRuntimeId': [value: string]
  refreshCandidates: []
  decideCandidate: [runId: string, candidateIds: string[], action: 'accept' | 'reject']
  quickPredict: [deploymentInstanceId: string]
  refreshAssistSources: []
  startAssist: [mode: 'point' | 'box']
  stopAssist: []
  setPromptMode: [mode: 'point' | 'box']
  clearPrompts: []
  acceptPreview: []
  cancelPreview: []
  refreshPropagationSources: []
  propagateKeyframe: [payload: { direction: 'forward' | 'backward'; windowSize: number }]
}>()

const router = useRouter()
const { text } = useAnnotationText()

const quickOpen = ref(false)
const quickDeploymentId = ref('')

const readyQuickSources = computed(() =>
  props.quickSources.filter(item => item.ready && item.deployment_instance_id),
)

watch(
  readyQuickSources,
  list => {
    if (!quickDeploymentId.value && list[0]?.deployment_instance_id) {
      quickDeploymentId.value = list[0].deployment_instance_id
    }
  },
  { immediate: true },
)

const selectedAssistSource = computed(() =>
  props.assistSources.find(item => item.workflow_runtime_id === props.selectedAssistRuntimeId) ?? null,
)
const safePropagationSources = computed(() => props.propagationSources ?? [])
const selectedPropagationSource = computed(
  () =>
    safePropagationSources.value.find(
      item => item.workflow_runtime_id === (props.selectedPropagationRuntimeId ?? ''),
    ) ?? null,
)
const propagationDirection = ref<'forward' | 'backward'>('forward')
const propagationWindowSize = ref(8)
const seedObjectCount = computed(() => props.draftObjectCount ?? props.sample.draft.objects.length)

const categoryById = computed(() => {
  const map = new Map<number, { name: string; color: string }>()
  for (const cat of props.job.rules.categories) {
    map.set(cat.id, { name: cat.name, color: cat.color })
  }
  return map
})

function formatScore(score: number | null | undefined) {
  if (score === null || score === undefined) return text('未提供分数', 'No score')
  return `${Math.round(score * 100)}%`
}

function goApplications() {
  void router.push('/workflows/apps')
}

function goPropagationReview(runId: string) {
  void router.push(`/annotations/${props.job.id}/auto-label/runs/${runId}/review`)
}
</script>

<template>
  <div class="ann-assist-panel">
    <!-- 区块 1：当前样本待审候选（来自自动标注试跑/批量运行） -->
    <section class="ann-panel-block">
      <div class="ann-panel-heading">
        <strong>{{ text('待审 AI 候选', 'Pending AI candidates') }}</strong>
        <div class="ann-row-actions">
          <button
            type="button"
            class="ann-icon-btn"
            :disabled="candidatesLoading"
            :title="text('刷新候选', 'Refresh candidates')"
            :aria-label="text('刷新候选', 'Refresh candidates')"
            @click="emit('refreshCandidates')"
          >
            <RefreshCw :size="13" />
          </button>
          <Button
            v-if="canRunAutoLabel && !readOnly && readyQuickSources.length"
            size="sm"
            variant="ghost"
            :disabled="quickBusy"
            @click="quickOpen = !quickOpen"
          >
            <Sparkles :size="13" />
            {{ text('单图预标', 'Quick predict') }}
          </Button>
        </div>
      </div>

      <div v-if="quickOpen && !readOnly && readyQuickSources.length" class="ann-quick-box">
        <Select
          v-model="quickDeploymentId"
          floating
          :aria-label="text('选择单图预标部署', 'Quick predict source')"
          :options="readyQuickSources.map(s => ({ value: s.deployment_instance_id!, label: s.name }))"
        />
        <div class="ann-row-actions">
          <Button
            size="sm"
            variant="primary"
            :disabled="!quickDeploymentId || quickBusy"
            @click="emit('quickPredict', quickDeploymentId)"
          >
            {{ quickBusy ? text('预标运行中…', 'Running…') : text('运行单图预标', 'Run on image') }}
          </Button>
          <Button size="sm" variant="ghost" @click="quickOpen = false">
            {{ text('收起', 'Close') }}
          </Button>
        </div>
      </div>

      <label v-if="candidateGroups.length" class="ann-inline-toggle">
        <input
          type="checkbox"
          :checked="showPendingOnCanvas"
          @change="emit('update:showPendingOnCanvas', ($event.target as HTMLInputElement).checked)"
        />
        <span>{{ text('在画布叠加待审候选', 'Overlay candidates on canvas') }}</span>
      </label>

      <p v-if="candidatesLoading" class="annotation-muted">{{ text('正在读取候选…', 'Loading candidates…') }}</p>
      <p v-else-if="!candidateGroups.length" class="annotation-muted">
        {{ text('当前样本暂无自动标注待审候选。', 'No pending AI candidates for this sample.') }}
      </p>

      <div v-else class="ann-cand-groups">
        <div v-for="group in candidateGroups" :key="group.run_id" class="ann-cand-group">
          <div class="ann-cand-group__head">
            <span class="ann-ellipsis" :title="group.source_name">
              <strong>{{ group.source_name }}</strong>
            </span>
            <span v-if="group.stale" class="ann-check-pill is-warn">{{ text('已过期', 'Stale') }}</span>
          </div>

          <div
            v-if="!readOnly && !group.stale && group.pending_count > 0"
            class="ann-cand-group__bulk"
          >
            <Button
              size="sm"
              variant="secondary"
              :disabled="deciding"
              @click="
                emit(
                  'decideCandidate',
                  group.run_id,
                  group.candidates.filter(c => c.state === 'pending').map(c => c.id),
                  'accept',
                )
              "
            >
              <Check :size="12" />
              {{ text('全部接受', 'Accept all') }}
            </Button>
            <Button
              size="sm"
              variant="ghost"
              :disabled="deciding"
              @click="
                emit(
                  'decideCandidate',
                  group.run_id,
                  group.candidates.filter(c => c.state === 'pending').map(c => c.id),
                  'reject',
                )
              "
            >
              <X :size="12" />
              {{ text('全部拒绝', 'Reject all') }}
            </Button>
          </div>

          <div class="ann-cand-list">
            <div v-for="cand in group.candidates" :key="cand.id" class="ann-cand-row">
              <span class="ann-cand-row__main">
                <i
                  class="ann-color-dot"
                  :style="{ background: categoryById.get(cand.object.category_id)?.color || '#3385ff' }"
                />
                <span class="ann-ellipsis">
                  {{ categoryById.get(cand.object.category_id)?.name || cand.model_label }}
                </span>
                <small class="annotation-muted">{{ formatScore(cand.score) }}</small>
              </span>

              <span v-if="cand.state === 'accepted'" class="ann-cand-tag is-ok">{{ text('已采纳', 'Accepted') }}</span>
              <span v-else-if="cand.state === 'rejected'" class="ann-cand-tag">{{ text('已拒绝', 'Rejected') }}</span>
              <span v-else-if="cand.state === 'stale'" class="ann-cand-tag is-warn">{{ text('已过期', 'Stale') }}</span>
              <span v-else-if="!readOnly" class="ann-row-actions">
                <button
                  type="button"
                  class="ann-icon-btn"
                  :disabled="deciding"
                  :title="text('接受写入草稿', 'Accept into draft')"
                  :aria-label="text('接受写入草稿', 'Accept candidate')"
                  @click="emit('decideCandidate', group.run_id, [cand.id], 'accept')"
                >
                  <Check :size="13" />
                </button>
                <button
                  type="button"
                  class="ann-icon-btn is-danger"
                  :disabled="deciding"
                  :title="text('拒绝候选', 'Reject candidate')"
                  :aria-label="text('拒绝候选', 'Reject candidate')"
                  @click="emit('decideCandidate', group.run_id, [cand.id], 'reject')"
                >
                  <X :size="13" />
                </button>
              </span>
            </div>
          </div>
        </div>
      </div>
    </section>

    <!-- 区块 2：交互式点选 / 框选 AI 辅助（仅目标检测与实例分割） -->
    <section v-if="interactiveSupported && !readOnly" class="ann-panel-block ann-assist-interactive">
      <div class="ann-panel-heading">
        <strong>{{ text('交互式 AI 辅助', 'Interactive AI assist') }}</strong>
        <button type="button" class="ann-link-btn" @click="goApplications">
          <ExternalLink :size="12" />
          {{ text('前往应用', 'Applications') }}
        </button>
      </div>

      <template v-if="!assistSources.length">
        <p class="annotation-muted">
          {{
            text(
              '暂无可交互辅助应用。可在应用页面将本地视觉分割/定位应用配置并手动启动后返回此处刷新。',
              'No interactive assist app found. Start a compatible local app on Applications and refresh.',
            )
          }}
        </p>
        <div class="ann-row-actions">
          <Button size="sm" variant="secondary" @click="goApplications">
            {{ text('前往应用', 'Go to applications') }}
          </Button>
          <Button size="sm" variant="ghost" @click="emit('refreshAssistSources')">
            <RefreshCw :size="13" />
            {{ text('刷新', 'Refresh') }}
          </Button>
        </div>
      </template>

      <template v-else>
        <div class="ann-assist-source-row">
          <Select
            :model-value="selectedAssistRuntimeId"
            floating
            :disabled="assistMode !== 'off'"
            :aria-label="text('交互式辅助应用', 'Interactive assist source')"
            :options="
              assistSources.map(src => ({
                value: src.workflow_runtime_id,
                label: `${src.name} (${src.ready ? text('运行中', 'Running') : text('未启动', 'Stopped')})`,
              }))
            "
            @update:model-value="emit('update:selectedAssistRuntimeId', String($event))"
          />
          <button
            type="button"
            class="ann-icon-btn"
            :title="text('刷新应用状态', 'Refresh app state')"
            :aria-label="text('刷新应用状态', 'Refresh app state')"
            @click="emit('refreshAssistSources')"
          >
            <RefreshCw :size="13" />
          </button>
        </div>

        <div v-if="selectedAssistSource" class="ann-assist-status-strip">
          <StatusBadge
            with-dot
            :tone="selectedAssistSource.ready ? 'success' : 'danger'"
            :label="selectedAssistSource.ready ? text('运行中', 'Running') : text('未启动', 'Stopped')"
          />
          <StatusBadge
            v-for="sess in selectedAssistSource.model_sessions ?? []"
            :key="`${sess.loader_node_id}:${sess.model_asset_id}`"
            :tone="isCpuWorkflowSession(sess) ? 'warning' : 'info'"
            :label="formatWorkflowModelSessionBadge(sess)"
          />
          <span class="annotation-muted ann-ellipsis">
            {{ selectedAssistSource.display_version || text('已发布版本', 'Published') }}
          </span>
        </div>

        <div
          v-if="selectedAssistSource && !selectedAssistSource.ready"
          class="ann-skip-callout"
          style="font-size: 12px"
        >
          {{
            text(
              '该应用当前未启动。系统不会自动启停应用，请前往应用页面手动启动后再开始辅助。',
              'App is stopped. Start it manually on the Applications page before using assist.',
            )
          }}
        </div>

        <div class="ann-row-actions">
          <Button
            v-if="assistMode === 'off'"
            size="sm"
            variant="primary"
            :disabled="!selectedAssistSource?.ready"
            @click="emit('startAssist', 'point')"
          >
            <Sparkles :size="13" />
            {{ text('开始点选/框选辅助', 'Start assist') }}
          </Button>
          <template v-else>
            <Button
              size="sm"
              :variant="assistMode === 'point' ? 'primary' : 'secondary'"
              :disabled="assistBusy"
              @click="emit('setPromptMode', 'point')"
            >
              <Crosshair :size="13" />
              {{ text('点选', 'Points') }}
            </Button>
            <Button
              size="sm"
              :variant="assistMode === 'box' ? 'primary' : 'secondary'"
              :disabled="assistBusy"
              @click="emit('setPromptMode', 'box')"
            >
              <Square :size="13" />
              {{ text('框选', 'Box') }}
            </Button>
            <Button size="sm" variant="secondary" @click="emit('stopAssist')">
              {{ text('结束辅助', 'Exit assist') }}
            </Button>
          </template>
        </div>

        <div v-if="assistMode !== 'off'" class="ann-assist-active-box">
          <p class="annotation-muted" style="margin: 0">
            {{
              assistMode === 'point'
                ? text(
                    '左键在画布点击前景点，右键或 Alt+左键添加背景排除点。',
                    'Left-click foreground point; right-click or Alt+click background point.',
                  )
                : text('在画布上按住左键拖拽框选目标区域。', 'Drag a prompt box around the target on canvas.')
            }}
          </p>

          <div v-if="assistPoints.length || assistBox" class="ann-assist-prompt-bar">
            <span class="annotation-muted">
              <template v-if="assistPoints.length">
                {{ text(`已选 ${assistPoints.length} 个点提示`, `${assistPoints.length} points`) }}
              </template>
              <template v-else-if="assistBox">
                {{ text('已绘制 1 个框提示', '1 prompt box') }}
              </template>
            </span>
            <Button size="sm" variant="ghost" :disabled="assistBusy" @click="emit('clearPrompts')">
              <Trash2 :size="12" />
              {{ text('清除提示', 'Clear') }}
            </Button>
          </div>

          <div v-if="assistBusy" class="annotation-muted" role="status">
            {{ text('正在请求交互式预览…', 'Generating preview…') }}
          </div>

          <div v-if="previewObjects.length" class="ann-assist-preview-card">
            <div class="ann-panel-heading">
              <strong>{{ text(`预览结果 (${previewObjects.length})`, `Preview (${previewObjects.length})`) }}</strong>
              <small class="annotation-muted">{{ formatScore(previewScores[0]) }}</small>
            </div>
            <p v-for="warn in previewWarnings" :key="warn" class="annotation-muted" style="margin: 0">
              {{ warn }}
            </p>
            <div class="ann-row-actions">
              <Button size="sm" variant="primary" @click="emit('acceptPreview')">
                <Check :size="13" />
                {{ text('接受写入草稿 (Enter)', 'Accept (Enter)') }}
              </Button>
              <Button size="sm" variant="ghost" @click="emit('cancelPreview')">
                {{ text('取消 (Esc)', 'Cancel (Esc)') }}
              </Button>
            </div>
          </div>
        </div>

        <InlineMessage v-if="assistError" tone="danger" :message="assistError">
          <template #actions>
            <Button size="sm" variant="ghost" @click="emit('refreshAssistSources')">
              {{ text('刷新状态', 'Refresh') }}
            </Button>
          </template>
        </InlineMessage>
      </template>
    </section>

    <!-- 区块 3：视频关键帧 + SAM3 跨帧掩膜传播 -->
    <section v-if="interactiveSupported && !readOnly" class="ann-panel-block ann-assist-interactive">
      <div class="ann-panel-heading">
        <strong>{{ text('视频跨帧传播（SAM3）', 'Video propagation (SAM3)') }}</strong>
        <button type="button" class="ann-link-btn" @click="goApplications">
          <ExternalLink :size="12" />
          {{ text('前往应用', 'Applications') }}
        </button>
      </div>

      <template v-if="!safePropagationSources.length">
        <p class="annotation-muted">
          {{
            text(
              '暂无可用的 SAM3 视频传播应用。可在应用页面发布并启动视频传播应用后返回此处刷新。',
              'No SAM3 video propagation app found. Publish and start one on Applications, then refresh.',
            )
          }}
        </p>
        <div class="ann-row-actions">
          <Button size="sm" variant="secondary" @click="goApplications">
            {{ text('前往应用', 'Go to applications') }}
          </Button>
          <Button size="sm" variant="ghost" @click="emit('refreshPropagationSources')">
            <RefreshCw :size="13" />
            {{ text('刷新', 'Refresh') }}
          </Button>
        </div>
      </template>

      <template v-else>
        <div class="ann-assist-source-row">
          <Select
            :model-value="selectedPropagationRuntimeId ?? ''"
            floating
            :disabled="Boolean(propagateBusy)"
            :aria-label="text('视频传播应用', 'Video propagation source')"
            :options="
              safePropagationSources.map(src => ({
                value: src.workflow_runtime_id,
                label: `${src.name} (${src.ready ? text('运行中', 'Running') : text('未启动', 'Stopped')})`,
              }))
            "
            @update:model-value="emit('update:selectedPropagationRuntimeId', String($event))"
          />
          <button
            type="button"
            class="ann-icon-btn"
            :disabled="Boolean(propagateBusy)"
            :title="text('刷新应用状态', 'Refresh app state')"
            :aria-label="text('刷新应用状态', 'Refresh app state')"
            @click="emit('refreshPropagationSources')"
          >
            <RefreshCw :size="13" />
          </button>
        </div>

        <div v-if="selectedPropagationSource" class="ann-assist-status-strip">
          <StatusBadge
            with-dot
            :tone="selectedPropagationSource.ready ? 'success' : 'danger'"
            :label="selectedPropagationSource.ready ? text('运行中', 'Running') : text('未启动', 'Stopped')"
          />
          <StatusBadge
            v-for="sess in selectedPropagationSource.model_sessions ?? []"
            :key="`${sess.loader_node_id}:${sess.model_asset_id}`"
            :tone="isCpuWorkflowSession(sess) ? 'warning' : 'info'"
            :label="formatWorkflowModelSessionBadge(sess)"
          />
          <span class="annotation-muted ann-ellipsis">
            {{ selectedPropagationSource.display_version || text('已发布版本', 'Published') }}
          </span>
        </div>

        <div
          v-if="selectedPropagationSource && !selectedPropagationSource.ready"
          class="ann-skip-callout"
          style="font-size: 12px"
        >
          {{
            text(
              '该应用当前未启动。请先在应用页面手动启动后再发起跨帧传播。',
              'App is stopped. Start it manually on Applications before propagating.',
            )
          }}
        </div>

        <div class="ann-prop-controls">
          <Select
            :model-value="propagationDirection"
            floating
            :disabled="Boolean(propagateBusy)"
            :aria-label="text('传播方向', 'Propagation direction')"
            :options="[
              { value: 'forward', label: text('向后传播（后续帧）', 'Forward (next frames)') },
              { value: 'backward', label: text('向前传播（前置帧）', 'Backward (previous frames)') },
            ]"
            @update:model-value="propagationDirection = $event === 'backward' ? 'backward' : 'forward'"
          />
          <Select
            :model-value="String(propagationWindowSize)"
            floating
            :disabled="Boolean(propagateBusy)"
            :aria-label="text('传播帧窗口', 'Propagation window')"
            :options="[
              { value: '4', label: text('4 帧', '4 frames') },
              { value: '8', label: text('8 帧', '8 frames') },
              { value: '12', label: text('12 帧', '12 frames') },
              { value: '16', label: text('16 帧', '16 frames') },
            ]"
            @update:model-value="propagationWindowSize = Number($event) || 8"
          />
        </div>

        <p class="annotation-muted" style="margin: 0">
          {{
            seedObjectCount
              ? text(
                  `当前关键帧已标注 ${seedObjectCount} 个对象，将传播至相邻帧候选区（不改既有草稿）。`,
                  `${seedObjectCount} object(s) on this keyframe will propagate into pending candidates.`,
                )
              : text(
                  '请先在当前帧标注至少 1 个目标框或多边形，再发起跨帧传播。',
                  'Label at least 1 box or polygon on this keyframe before propagating.',
                )
          }}
        </p>

        <div class="ann-row-actions">
          <Button
            size="sm"
            variant="primary"
            :disabled="
              !selectedPropagationSource?.ready ||
              Boolean(propagateBusy) ||
              !seedObjectCount ||
              !canRunAutoLabel
            "
            @click="
              emit('propagateKeyframe', {
                direction: propagationDirection,
                windowSize: propagationWindowSize,
              })
            "
          >
            <Film :size="13" />
            {{ propagateBusy ? text('跨帧传播中…', 'Propagating…') : text('从当前帧传播候选', 'Propagate keyframe') }}
          </Button>
        </div>

        <InlineMessage v-if="propagateError" tone="danger" :message="propagateError">
          <template #actions>
            <Button size="sm" variant="ghost" @click="emit('refreshPropagationSources')">
              {{ text('刷新状态', 'Refresh') }}
            </Button>
          </template>
        </InlineMessage>

        <InlineMessage
          v-if="propagateResult"
          tone="info"
          :message="
            text(
              `已向${propagateResult.direction === 'forward' ? '后续' : '前置'} ${propagateResult.propagated_frames} 帧生成 ${propagateResult.candidate_count} 条待审候选（${propagateResult.elapsed_ms} ms）`,
              `Generated ${propagateResult.candidate_count} pending candidates across ${propagateResult.propagated_frames} ${propagateResult.direction} frame(s) (${propagateResult.elapsed_ms} ms)`,
            )
          "
        >
          <template #actions>
            <Button
              size="sm"
              variant="primary"
              @click="goPropagationReview(propagateResult.run_id)"
            >
              {{ text('逐帧审阅', 'Review frames') }}
            </Button>
          </template>
        </InlineMessage>
      </template>
    </section>
  </div>
</template>

<style scoped>
.ann-assist-panel {
  display: grid;
  gap: 14px;
  min-width: 0;
}
.ann-assist-interactive {
  border-top: 1px solid var(--am-border);
  padding-top: 12px;
}
.ann-inline-toggle {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  cursor: pointer;
}
.ann-quick-box,
.ann-assist-active-box {
  display: grid;
  gap: 8px;
  padding: 8px;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-sm);
  background: var(--am-surface-soft);
}
.ann-cand-groups {
  display: grid;
  gap: 10px;
}
.ann-cand-group {
  display: grid;
  gap: 6px;
  padding: 8px;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-sm);
  background: var(--am-surface-soft);
}
.ann-cand-group__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  font-size: 12px;
}
.ann-cand-group__bulk {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.ann-cand-list {
  display: grid;
  gap: 4px;
}
.ann-cand-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  padding: 3px 4px;
  border-radius: 4px;
  font-size: 12px;
}
.ann-cand-row:hover {
  background: var(--am-hover-surface);
}
.ann-cand-row__main {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  flex: 1 1 auto;
}
.ann-cand-tag {
  font-size: 11px;
  color: var(--am-text-muted);
  white-space: nowrap;
}
.ann-cand-tag.is-ok {
  color: #0d9468;
}
.ann-cand-tag.is-warn {
  color: #b4690e;
}
.ann-assist-source-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  align-items: center;
  gap: 6px;
}
.ann-assist-status-strip {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  justify-content: space-between;
  gap: 6px 8px;
  font-size: 12px;
}
.ann-assist-prompt-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.ann-assist-preview-card {
  display: grid;
  gap: 6px;
  padding: 8px;
  border: 1px dashed var(--am-brand-primary);
  border-radius: var(--am-radius-sm);
  background: color-mix(in srgb, var(--am-brand-primary) 8%, var(--am-surface));
}
.ann-prop-controls {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 96px;
  gap: 6px;
  align-items: center;
}
</style>
