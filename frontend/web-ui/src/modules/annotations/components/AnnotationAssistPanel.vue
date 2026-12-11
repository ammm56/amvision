<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import {
  Check,
  CheckCircle2,
  Cpu,
  Crosshair,
  Download,
  ExternalLink,
  Film,
  Info,
  Play,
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
import type { AnnotationJob, AnnotationObject, AnnotationSample, WorkflowPreset } from '../services/annotation.service'
import type {
  AssistWorkflowSource,
  AutoAnnotationSource,
  InteractivePromptPoint,
  PropagationWorkflowSource,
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
  interactivePresets?: WorkflowPreset[]
  importingPresetId?: string
  propagationSources?: PropagationWorkflowSource[]
  selectedPropagationRuntimeId?: string
  propagateBusy?: boolean
  propagateError?: string
  propagateResult?: VideoPropagateResponse | null
}>()

const emit = defineEmits<{
  'update:selectedAssistRuntimeId': [value: string]
  'update:selectedPropagationRuntimeId': [value: string]
  quickPredict: [deploymentInstanceId: string]
  refreshQuickSources: []
  refreshAssistSources: []
  startAssist: [mode: 'point' | 'box']
  stopAssist: []
  setPromptMode: [mode: 'point' | 'box']
  clearPrompts: []
  acceptPreview: []
  cancelPreview: []
  importPreset: [preset: WorkflowPreset]
  refreshPropagationSources: []
  propagateKeyframe: [payload: { direction: 'forward' | 'backward'; windowSize: number }]
}>()

const router = useRouter()
const { text } = useAnnotationText()

const quickDeploymentId = ref('')

// 展示全部兼容的项目模型部署（运行中排在前面，同步/异步均支持）
const allQuickSources = computed(() =>
  [...props.quickSources.filter(item => item.deployment_instance_id)].sort((a, b) => {
    if (a.ready !== b.ready) return a.ready ? -1 : 1
    return a.name.localeCompare(b.name)
  }),
)

const selectedQuickSource = computed(
  () => allQuickSources.value.find(item => item.deployment_instance_id === quickDeploymentId.value) ?? null,
)

watch(
  allQuickSources,
  list => {
    const exists = list.some(item => item.deployment_instance_id === quickDeploymentId.value)
    if (!exists) {
      const preferred = list.find(item => item.ready) ?? list[0]
      quickDeploymentId.value = preferred?.deployment_instance_id ?? ''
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
const assistPresetItems = computed(() =>
  (props.interactivePresets ?? []).filter(
    preset => preset.mode === 'interactive' && !preset.preset_id.includes('propagate'),
  ),
)
const propagationPresetItems = computed(() =>
  (props.interactivePresets ?? []).filter(preset => preset.preset_id.includes('propagate')),
)

const propagationDirection = ref<'forward' | 'backward'>('forward')
const propagationWindowSize = ref(8)
const seedObjectCount = computed(() => props.draftObjectCount ?? props.sample.draft.objects.length)

function formatChannelTag(src: AutoAnnotationSource) {
  if (!src.ready) return text('未启动', 'Stopped')
  const modes = src.available_modes ?? []
  const hasSync = modes.includes('sync') || Boolean(src.sync_ready)
  const hasAsync = modes.includes('async') || Boolean(src.async_ready)
  if (hasSync && hasAsync) return text('同步/异步', 'Sync/Async')
  if (hasSync) return text('同步', 'Sync')
  if (hasAsync) return text('异步', 'Async')
  return text('运行中', 'Running')
}

function formatQuickOptionLabel(src: AutoAnnotationSource) {
  const channel = formatChannelTag(src)
  if (src.ready && src.device) {
    return `${src.name} (${channel} · ${src.device})`
  }
  return `${src.name} (${channel})`
}

function formatScore(score: number | null | undefined) {
  if (score === null || score === undefined) return text('未提供分数', 'No score')
  return `${Math.round(score * 100)}%`
}

function goDeployments() {
  void router.push('/deployments')
}

function goApplications(applicationId?: string) {
  if (applicationId) {
    void router.push(`/workflows/apps/${encodeURIComponent(applicationId)}`)
    return
  }
  void router.push('/workflows/apps')
}
</script>

<template>
  <div class="ann-assist-panel">
    <!-- 区块 1：本项目已部署模型单图一键预测 -->
    <section v-if="canRunAutoLabel && !readOnly" class="ann-panel-block">
      <div class="ann-assist-head">
        <div class="ann-assist-head__title">
          <Cpu :size="13" class="ann-head-icon" />
          <strong class="ann-ellipsis">{{ text('已部署模型 · 单图预测', 'Deployments · Quick Predict') }}</strong>
          <span
            class="ann-help-icon"
            :title="
              text(
                '选择当前项目已部署的同任务类型模型（同步或异步运行中均可），一键预测当前图片并将结果直接写入画布微调。',
                'Select any compatible running project deployment (sync or async) to predict and write objects to canvas.',
              )
            "
          >
            <Info :size="13" />
          </span>
        </div>
        <div class="ann-assist-head__actions">
          <Button
            icon-only
            size="sm"
            variant="ghost"
            :disabled="quickBusy"
            :title="text('刷新项目模型部署列表', 'Refresh deployments')"
            :aria-label="text('刷新项目模型部署', 'Refresh deployments')"
            @click="emit('refreshQuickSources')"
          >
            <RefreshCw :size="13" />
          </Button>
          <Button
            icon-only
            size="sm"
            variant="ghost"
            :title="text('前往模型部署页启停或新建部署', 'Open Deployments page')"
            :aria-label="text('前往模型部署页', 'Open Deployments')"
            @click="goDeployments"
          >
            <ExternalLink :size="13" />
          </Button>
        </div>
      </div>

      <template v-if="allQuickSources.length">
        <div class="ann-quick-box">
          <Select
            v-model="quickDeploymentId"
            floating
            :disabled="quickBusy"
            :aria-label="text('单图预测部署', 'Quick predict deployment')"
            :options="
              allQuickSources.map(src => ({
                value: src.deployment_instance_id!,
                label: formatQuickOptionLabel(src),
                description: [src.backend, src.device].filter(Boolean).join(' · '),
              }))
            "
          />
          <Button
            size="sm"
            variant="secondary"
            :disabled="quickBusy || !selectedQuickSource?.ready"
            :title="
              selectedQuickSource && !selectedQuickSource.ready
                ? text(
                    '当前部署未启动，请点击右上角图标前往部署页启动同步或异步通道',
                    'Selected deployment is stopped; start sync or async channel in Deployments first',
                  )
                : text('调用所选部署预测当前图片并写入画布', 'Predict current image and add objects to canvas')
            "
            @click="emit('quickPredict', quickDeploymentId)"
          >
            <Sparkles :size="13" />
            {{ quickBusy ? text('预测写入中…', 'Predicting…') : text('一键预测并写入画布', 'Predict & write to canvas') }}
          </Button>
        </div>
      </template>
      <div v-else class="ann-empty-inline">
        <span class="annotation-muted">{{ text('暂无兼容模型部署', 'No compatible deployments') }}</span>
        <span
          class="ann-help-icon"
          :title="
            text(
              '当前项目暂无匹配此任务类型的模型部署，可点击右上角图标前往部署页创建并启动同步或异步部署。',
              'No active deployment matches this task type. Open Deployments via top-right icon to create and start one.',
            )
          "
        >
          <Info :size="13" />
        </span>
      </div>
    </section>

    <!-- 区块 2：本地 Workflow 点/框交互辅助 -->
    <section v-if="interactiveSupported && !readOnly" class="ann-panel-block ann-assist-interactive">
      <div class="ann-assist-head">
        <div class="ann-assist-head__title">
          <Crosshair :size="13" class="ann-head-icon" />
          <strong class="ann-ellipsis">{{ text('点 / 框交互辅助', 'Point / Box Assist') }}</strong>
          <span
            class="ann-help-icon"
            :title="
              text(
                '通过本地 Workflow 节点应用（如 SAM3）执行实时点选或框选分割。支持先一键导入预设（自动发布 v1），再前往应用页启动后使用。',
                'Interactive point/box segmentation via local Workflow apps (e.g. SAM3). Import preset (auto-publishes v1) and start in Apps.',
              )
            "
          >
            <Info :size="13" />
          </span>
        </div>
        <div class="ann-assist-head__actions">
          <Button
            icon-only
            size="sm"
            variant="ghost"
            :title="text('刷新交互式辅助应用状态', 'Refresh interactive assist apps')"
            :aria-label="text('刷新交互式辅助应用', 'Refresh assist apps')"
            @click="emit('refreshAssistSources')"
          >
            <RefreshCw :size="13" />
          </Button>
          <Button
            icon-only
            size="sm"
            variant="ghost"
            :title="text('前往 Workflow 应用页启动或编排节点应用', 'Open Workflow Apps page')"
            :aria-label="text('前往交互辅助应用页面', 'Open Workflow Apps')"
            @click="goApplications()"
          >
            <ExternalLink :size="13" />
          </Button>
        </div>
      </div>

      <div v-if="assistPresetItems.length" class="ann-preset-inline-list">
        <div v-for="preset in assistPresetItems" :key="preset.preset_id" class="ann-preset-compact-row">
          <span class="ann-ellipsis" :title="`${preset.name}：${preset.description}`">{{ preset.name }}</span>
          <Button
            v-if="!preset.imported || !preset.published"
            icon-only
            size="sm"
            variant="secondary"
            :disabled="importingPresetId === preset.preset_id"
            :title="
              preset.imported
                ? text(`补发默认版本 v1 后即可直接启动：${preset.description}`, `Publish default v1: ${preset.description}`)
                : text(`一键导入预设并自动发布默认版本 v1：${preset.description}`, `Import preset & auto-publish v1: ${preset.description}`)
            "
            :aria-label="
              preset.imported
                ? `${text('补发默认版本', 'Publish v1')} ${preset.name}`
                : `${text('一键导入预设', 'Import Preset')} ${preset.name}`
            "
            @click="emit('importPreset', preset)"
          >
            <Download :size="13" />
          </Button>
          <Button
            v-else-if="!preset.runtime_ready"
            icon-only
            size="sm"
            variant="ghost"
            :title="text('已导入并发布默认版本 v1，点击前往应用页直接启动', 'v1 published — click to open app and start')"
            :aria-label="`${text('去启动', 'Start')} ${preset.name}`"
            @click="goApplications(preset.application_id)"
          >
            <Play :size="13" />
          </Button>
          <span
            v-else
            class="ann-preset-ready-icon"
            :title="text('应用运行中，可在下方直接选择开始交互标注', 'Running and ready for interactive assist')"
          >
            <CheckCircle2 :size="14" />
          </span>
        </div>
      </div>

      <div v-if="!assistSources.length" class="ann-empty-inline">
        <span class="annotation-muted">{{ text('暂无运行中应用', 'No running assist app') }}</span>
        <span
          class="ann-help-icon"
          :title="
            text(
              '可点击上方预设右侧图标导入（自动发布 v1）并前往应用页启动，启动完成后点击右上角刷新图标。',
              'Click the preset icon above to import (auto-publishes v1), start it in Workflow Apps, then click refresh.',
            )
          "
        >
          <Info :size="13" />
        </span>
      </div>

      <template v-else>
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
            {{ selectedAssistSource.display_version || text('已发布', 'Published') }}
          </span>
        </div>

        <div class="ann-row-actions">
          <Button
            v-if="assistMode === 'off'"
            size="sm"
            variant="primary"
            :disabled="!selectedAssistSource?.ready"
            :title="
              selectedAssistSource && !selectedAssistSource.ready
                ? text('该应用未启动，请点击右上角图标前往应用页手动启动', 'App is stopped; start it in Workflow Apps first')
                : text('进入交互标注模式：左键前景点 / 右键背景点，或切换框选模式', 'Start interactive point/box prompting')
            "
            @click="emit('startAssist', 'point')"
          >
            <Sparkles :size="13" />
            {{ text('开始点选/框选交互', 'Start assist') }}
          </Button>
          <template v-else>
            <Button
              size="sm"
              :variant="assistMode === 'point' ? 'primary' : 'secondary'"
              :disabled="assistBusy"
              :title="text('点选模式：左键前景点，右键或 Alt+左键背景排除点', 'Point mode: left-click foreground, right-click or Alt+click background')"
              @click="emit('setPromptMode', 'point')"
            >
              <Crosshair :size="13" />
              {{ text('点选', 'Points') }}
            </Button>
            <Button
              size="sm"
              :variant="assistMode === 'box' ? 'primary' : 'secondary'"
              :disabled="assistBusy"
              :title="text('框选模式：按住左键拖拽框选目标区域', 'Box mode: drag a prompt box around the target')"
              @click="emit('setPromptMode', 'box')"
            >
              <Square :size="13" />
              {{ text('框选', 'Box') }}
            </Button>
            <Button
              icon-only
              size="sm"
              variant="ghost"
              :title="text('退出交互辅助模式', 'Exit assist mode')"
              :aria-label="text('退出交互', 'Exit assist')"
              @click="emit('stopAssist')"
            >
              <X :size="13" />
            </Button>
          </template>
        </div>

        <div v-if="assistMode !== 'off'" class="ann-assist-active-box">
          <div class="ann-assist-prompt-bar">
            <span class="annotation-muted ann-ellipsis">
              <template v-if="assistBusy">
                {{ text('交互预测中…', 'Predicting…') }}
              </template>
              <template v-else-if="assistPoints.length">
                {{ text(`已选 ${assistPoints.length} 个点`, `${assistPoints.length} pts`) }}
              </template>
              <template v-else-if="assistBox">
                {{ text('已选 1 个框', '1 box') }}
              </template>
              <template v-else>
                {{ assistMode === 'point' ? text('点击画布添加提示点', 'Click canvas to prompt') : text('拖拽框选目标区域', 'Drag box on canvas') }}
              </template>
            </span>
            <div class="ann-assist-head__actions">
              <span
                class="ann-help-icon"
                :title="
                  assistMode === 'point'
                    ? text(
                        '左键在画布点击前景点，右键或 Alt+左键添加背景排除点；按 Enter 写入画布，Esc 取消预览。',
                        'Left-click foreground point; right-click or Alt+click background point. Enter to apply, Esc to cancel.',
                      )
                    : text(
                        '在画布上按住左键拖拽框选目标区域；按 Enter 写入画布，Esc 取消预览。',
                        'Drag a prompt box around the target on canvas. Enter to apply, Esc to cancel.',
                      )
                "
              >
                <Info :size="13" />
              </span>
              <Button
                v-if="assistPoints.length || assistBox"
                icon-only
                size="sm"
                variant="ghost"
                :disabled="assistBusy"
                :title="text('清除当前点/框提示', 'Clear prompts')"
                :aria-label="text('清除提示', 'Clear prompts')"
                @click="emit('clearPrompts')"
              >
                <Trash2 :size="13" />
              </Button>
            </div>
          </div>

          <div v-if="previewObjects.length" class="ann-assist-preview-card">
            <div class="ann-assist-head">
              <strong>{{ text(`预测结果 (${previewObjects.length})`, `Preview (${previewObjects.length})`) }}</strong>
              <small class="annotation-muted">{{ formatScore(previewScores[0]) }}</small>
            </div>
            <small v-for="obj in previewObjects.filter(o => o.polygons?.length)" :key="obj.id">
              {{ text('外轮廓','Contours') }} {{ obj.polygons.length }} · {{ text('孔洞','Holes') }} {{ obj.holes?.length ?? 0 }}
            </small>
            <p v-for="warn in previewWarnings" :key="warn" class="annotation-muted" style="margin: 0">
              {{ warn }}
            </p>
            <div class="ann-row-actions">
              <Button size="sm" variant="primary" @click="emit('acceptPreview')">
                <Check :size="13" />
                {{ text('采纳到草稿', 'Accept into draft') }}
              </Button>
              <Button size="sm" variant="ghost" @click="emit('cancelPreview')">
                {{ text('放弃', 'Discard') }}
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

    <!-- 同源帧传播仅对具备序列来源的应用提供入口。 -->
    <section v-if="safePropagationSources.length && interactiveSupported && !readOnly" class="ann-panel-block ann-assist-interactive">
      <div class="ann-assist-head">
        <div class="ann-assist-head__title">
          <Film :size="13" class="ann-head-icon" />
          <strong class="ann-ellipsis">{{ text('视频跨帧传播', 'Video Propagation') }}</strong>
          <span
            class="ann-help-icon"
            :title="
              text(
                '基于当前关键帧已标注的目标框或多边形，通过 SAM3 视频传播应用向相邻未标注连续帧自动传播标注并直接写入。',
                'Propagate labeled objects from this keyframe to adjacent unannotated frames via a SAM3 video workflow app.',
              )
            "
          >
            <Info :size="13" />
          </span>
        </div>
        <div class="ann-assist-head__actions">
          <Button
            icon-only
            size="sm"
            variant="ghost"
            :disabled="Boolean(propagateBusy)"
            :title="text('刷新视频跨帧传播应用状态', 'Refresh video propagation apps')"
            :aria-label="text('刷新视频传播应用', 'Refresh propagation apps')"
            @click="emit('refreshPropagationSources')"
          >
            <RefreshCw :size="13" />
          </Button>
          <Button
            icon-only
            size="sm"
            variant="ghost"
            :title="text('前往 Workflow 应用页启动或编排视频传播应用', 'Open Workflow Apps page')"
            :aria-label="text('前往视频传播应用页面', 'Open Workflow Apps')"
            @click="goApplications()"
          >
            <ExternalLink :size="13" />
          </Button>
        </div>
      </div>

      <div v-if="propagationPresetItems.length" class="ann-preset-inline-list">
        <div v-for="preset in propagationPresetItems" :key="preset.preset_id" class="ann-preset-compact-row">
          <span class="ann-ellipsis" :title="`${preset.name}：${preset.description}`">{{ preset.name }}</span>
          <Button
            v-if="!preset.imported || !preset.published"
            icon-only
            size="sm"
            variant="secondary"
            :disabled="importingPresetId === preset.preset_id"
            :title="
              preset.imported
                ? text(`补发默认版本 v1 后即可直接启动：${preset.description}`, `Publish default v1: ${preset.description}`)
                : text(`一键导入预设并自动发布默认版本 v1：${preset.description}`, `Import preset & auto-publish v1: ${preset.description}`)
            "
            :aria-label="
              preset.imported
                ? `${text('补发默认版本', 'Publish v1')} ${preset.name}`
                : `${text('一键导入预设', 'Import Preset')} ${preset.name}`
            "
            @click="emit('importPreset', preset)"
          >
            <Download :size="13" />
          </Button>
          <Button
            v-else-if="!preset.runtime_ready"
            icon-only
            size="sm"
            variant="ghost"
            :title="text('已导入并发布默认版本 v1，点击前往应用页直接启动', 'v1 published — click to open app and start')"
            :aria-label="`${text('去启动', 'Start')} ${preset.name}`"
            @click="goApplications(preset.application_id)"
          >
            <Play :size="13" />
          </Button>
          <span
            v-else
            class="ann-preset-ready-icon"
            :title="text('应用运行中，可在下方直接发起跨帧传播', 'Running and ready for propagation')"
          >
            <CheckCircle2 :size="14" />
          </span>
        </div>
      </div>

      <div v-if="!safePropagationSources.length" class="ann-empty-inline">
        <span class="annotation-muted">{{ text('暂无运行中应用', 'No running propagation app') }}</span>
        <span
          class="ann-help-icon"
          :title="
            text(
              '可点击上方 SAM3 预设右侧图标一键导入（自动发布 v1）并前往应用页启动，完成后点击右上角刷新图标。',
              'Import the SAM3 preset above (auto-publishes v1), start it in Workflow Apps, then click refresh.',
            )
          "
        >
          <Info :size="13" />
        </span>
      </div>

      <template v-else>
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
            {{ selectedPropagationSource.display_version || text('已发布', 'Published') }}
          </span>
        </div>

        <div class="ann-prop-controls">
          <Select
            :model-value="propagationDirection"
            floating
            :disabled="Boolean(propagateBusy)"
            :aria-label="text('传播方向', 'Propagation direction')"
            :options="[
              { value: 'forward', label: text('向后传播', 'Forward') },
              { value: 'backward', label: text('向前传播', 'Backward') },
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
            :title="
              !selectedPropagationSource?.ready
                ? text('该应用当前未启动，请先前往应用页手动启动', 'App is stopped; start it in Workflow Apps first')
                : !seedObjectCount
                  ? text('请先在当前关键帧标注至少 1 个目标框或多边形', 'Label at least 1 object on this keyframe first')
                  : text(
                      `以当前关键帧的 ${seedObjectCount} 个目标为种子，传播并直接写入未标注相邻帧`,
                      `Propagate ${seedObjectCount} keyframe object(s) onto adjacent unannotated frames`,
                    )
            "
            @click="
              emit('propagateKeyframe', {
                direction: propagationDirection,
                windowSize: propagationWindowSize,
              })
            "
          >
            <Film :size="13" />
            {{
              propagateBusy
                ? text('跨帧传播中…', 'Propagating…')
                : text(`从当前帧传播 (${seedObjectCount})`, `Propagate (${seedObjectCount})`)
            }}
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
          tone="success"
          :message="
            text(
              `已向${propagateResult.direction === 'forward' ? '后续' : '前置'} ${propagateResult.propagated_frames} 帧扫描并写入 ${propagateResult.applied_frames} 帧（共 ${propagateResult.object_count} 个对象，耗时 ${propagateResult.elapsed_ms} ms）`,
              `Propagated to ${propagateResult.applied_frames}/${propagateResult.propagated_frames} ${propagateResult.direction} frame(s) (${propagateResult.object_count} objects, ${propagateResult.elapsed_ms} ms)`,
            )
          "
        />
      </template>
    </section>
  </div>
</template>

<style scoped>
.ann-assist-panel {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 14px;
  min-width: 0;
  max-width: 100%;
}
.ann-assist-panel > section {
  min-width: 0;
  max-width: 100%;
}
.ann-assist-interactive {
  border-top: 1px solid var(--am-border);
  padding-top: 12px;
}
.ann-assist-head {
  display: flex;
  flex-wrap: nowrap;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  min-width: 0;
}
.ann-assist-head__title {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  min-width: 0;
  flex: 1 1 auto;
  font-size: 13px;
  color: var(--am-text-strong);
}
.ann-head-icon {
  flex-shrink: 0;
  color: var(--am-text-muted);
}
.ann-assist-head__actions {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  flex-shrink: 0;
}
.ann-help-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  color: var(--am-text-muted);
  cursor: help;
  flex-shrink: 0;
  transition: color 0.15s ease;
}
.ann-help-icon:hover {
  color: var(--am-brand-primary);
}
.ann-empty-inline {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  padding: 6px 8px;
  border-radius: var(--am-radius-sm);
  background: var(--am-surface-soft);
  font-size: 12px;
}
.ann-quick-box,
.ann-assist-active-box {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 8px;
  padding: 8px;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-sm);
  background: var(--am-surface-soft);
  min-width: 0;
}
.ann-quick-box :deep(.ui-select),
.ann-assist-panel :deep(.ui-select) {
  min-width: 0;
  width: 100%;
}
.ann-preset-inline-list {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 6px;
  min-width: 0;
}
.ann-preset-compact-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  align-items: center;
  gap: 6px;
  padding: 5px 6px 5px 8px;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-sm);
  background: var(--am-surface-soft);
  font-size: 12px;
  min-width: 0;
}
.ann-preset-ready-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  color: var(--am-status-success, #16a34a);
  cursor: default;
}
.ann-assist-status-strip {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  font-size: 12px;
}
.ann-assist-prompt-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  min-width: 0;
  font-size: 12px;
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
  grid-template-columns: minmax(0, 1fr) 86px;
  gap: 6px;
  align-items: center;
}
</style>
