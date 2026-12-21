<template>
  <section class="extension-panel" :aria-busy="loading">
    <InlineError v-if="error" :message="error" />
    <span v-else-if="loading && !task" role="status">{{ t('common.loadingPage') }}</span>
    <TaskProgress
      v-else-if="task"
      :label="task.task_id"
      :percent="getTaskProgressPercent(task)"
      :failed="isFailedTaskState(task.state || task.status)"
    />
    <WorkflowDeploymentInstancePickerDialog
      v-else-if="capability === 'deployments.select'"
      inline open :loading="loading" :error-message="null" :task-type="taskType"
      :deployments="deployments" :selected-deployment-id="selectedId"
      :selected-deployment="selectedDeployment" :configured-deployment-id="configuredId"
      :configured-deployment-missing="!!configuredId && !deployments.some(item => item.deployment_instance_id === configuredId)"
      @select="selectedId = $event" @apply="chooseDeployment" @refresh="load" @close="emit('close')"
    />
    <template v-else-if="capability === 'resources.select'">
      <select v-model="selectedId" :aria-label="zh ? '资源版本' : 'Resource version'">
        <option value="" disabled>{{ zh ? '选择资源版本' : 'Select a resource version' }}</option>
        <option v-for="(item, index) in resources" :key="index" :value="String(index)">
          {{ item.name }} · {{ item.reference.resource_id }} · v{{ item.reference.version }}
        </option>
      </select>
      <Button :disabled="!selectedResource" @click="chooseResource">{{ zh ? '应用' : 'Apply' }}</Button>
    </template>
    <template v-else-if="image">
      <Button variant="secondary" @click="viewing = true">{{ image.title }}</Button>
      <ImageViewer
        v-if="viewing" open :image="image" preview-disabled dialog-layer
        @close="emit('close')" @apply-interaction="applyRegion"
      />
    </template>
    <Button v-if="error" variant="secondary" @click="load">{{ t('common.refresh') }}</Button>
    <Button v-if="capability !== 'deployments.select' || error" variant="secondary" @click="emit('close')">{{ t('common.close') }}</Button>
  </section>
</template>

<script setup lang="ts">
import { computed, defineAsyncComponent, onBeforeUnmount, onMounted, ref, shallowRef } from 'vue'
import { useI18n } from 'vue-i18n'
import { listTaskDeployments, type ModelTaskType, type TaskDeploymentInstance } from '@/modules/deployments/services/deployment.service'
import TaskProgress from '@/modules/tasks/components/TaskProgress.vue'
import { getTask } from '@/modules/tasks/services/task.service'
import { getTaskProgressPercent, normalizeTaskState } from '@/modules/tasks/stores/task.store'
import { isFailedTaskState } from '@/modules/tasks/task-state'
import type { TaskRecord } from '@/shared/contracts'
import Button from '@/shared/ui/components/Button.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import { sortDeployments } from '@/workflows/workflow-editor/parameters/useWorkflowDeploymentInstancePicker'
import {
  isCurrentMeasurementResource, listMeasurementResources, readMeasurementResourceImage,
  type MeasurementResourceDocument,
} from '@/workflows/workflow-editor/services/measurement-resource.service'
import type { PanelCapability } from './types'

const WorkflowDeploymentInstancePickerDialog = defineAsyncComponent(() => import('@/workflows/workflow-editor/components/WorkflowDeploymentInstancePickerDialog.vue'))
const ImageViewer = defineAsyncComponent(() => import('@/shared/ui/components/ImageViewer.vue'))
const { locale, t } = useI18n()
const zh = computed(() => locale.value.startsWith('zh'))
const props = defineProps<{ capability: PanelCapability; projectId: string; options: Record<string, unknown> }>()
const emit = defineEmits<{ close: []; select: [value: Record<string, unknown>] }>()
const controller = new AbortController()
const loading = ref(false)
const error = ref('')
const task = shallowRef<TaskRecord>()
const taskType = props.options.taskType as ModelTaskType
const configuredId = String(props.options.deploymentId ?? '')
const selectedId = ref(configuredId)
const deployments = shallowRef<TaskDeploymentInstance[]>([])
const selectedDeployment = computed(() => deployments.value.find(item => item.deployment_instance_id === selectedId.value) ?? null)
const resources = shallowRef<MeasurementResourceDocument[]>([])
const selectedResource = computed(() => selectedId.value ? resources.value[Number(selectedId.value)] : null)
const image = shallowRef<InstanceType<typeof ImageViewer>['$props']['image']>()
const viewing = ref(false)
let timer: ReturnType<typeof setTimeout> | undefined

async function load() {
  if (loading.value || controller.signal.aborted) return
  const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(15_000)])
  loading.value = true
  error.value = ''
  const { capability, options, projectId } = props
  try {
    if (capability === 'tasks.progress') {
      const record = await getTask(String(options.taskId), signal)
      if (signal.aborted) return
      if (record.project_id !== projectId || record.task_id !== options.taskId) throw new Error()
      task.value = record
      if (['queued', 'running', 'paused'].includes(normalizeTaskState(record))) timer = setTimeout(load, 2500)
    } else if (capability === 'deployments.select') {
      const items = await listTaskDeployments(taskType, projectId, signal)
      if (!signal.aborted) deployments.value = sortDeployments(items.filter(item =>
        item.project_id === projectId && (!item.task_type || item.task_type === taskType)))
    } else {
      const items = (await listMeasurementResources(projectId, signal)).filter(isCurrentMeasurementResource)
        .filter(({ reference }) => reference.project_id === projectId && (!options.version || reference.version === options.version))
      if (signal.aborted) return
      if (capability === 'resources.select') {
        resources.value = items.filter(item => item.reference.kind === options.kind)
        if (!resources.value.length) throw new Error()
      } else {
        const source = items.find(item => item.reference.kind === 'localization-template' && item.reference.resource_id === options.resourceId)
        const template = source?.content.template
        if (!source || !template) throw new Error()
        const blob = await readMeasurementResourceImage(source.reference, signal)
        if (signal.aborted) return
        image.value = {
          nodeId: 'extension-resource', title: source.name, src: URL.createObjectURL(blob), mediaType: blob.type,
          width: template.image_width, height: template.image_height,
          interaction: capability === 'roi.edit' ? {
            mode: 'edit', coordinateSpace: 'image', tools: [{ tool: 'bbox', label: 'ROI', targetParameters: ['roi'] }],
          } : null,
        }
      }
    }
  } catch {
    if (!controller.signal.aborted) error.value = zh.value ? '当前项目中没有可用对象，或读取失败。' : 'No accessible object in this project or loading failed.'
  } finally {
    loading.value = false
  }
}

function chooseDeployment() {
  if (selectedDeployment.value) emit('select', { deploymentId: selectedDeployment.value.deployment_instance_id, taskType })
}
function chooseResource() {
  if (selectedResource.value) emit('select', { reference: { ...selectedResource.value.reference } })
}
function applyRegion(event: { bboxXyxy?: number[]; onApplied?: (ok: boolean) => void }) {
  const box = event.bboxXyxy?.map(Math.round)
  if (props.capability !== 'roi.edit' || !box || box.length !== 4 || !box.every(Number.isSafeInteger)
    || box[0] < 0 || box[1] < 0 || box[2] <= box[0] || box[3] <= box[1]
    || box[2] > (image.value?.width ?? 0) || box[3] > (image.value?.height ?? 0)) {
    event.onApplied?.(false)
    return
  }
  event.onApplied?.(true)
  emit('select', { bboxXyxy: box })
}

onMounted(load)
onBeforeUnmount(() => {
  controller.abort()
  clearTimeout(timer)
  if (image.value?.src) URL.revokeObjectURL(image.value.src)
})
</script>

<style scoped>
.extension-panel { display: flex; gap: var(--am-space-sm); align-items: center; flex-wrap: wrap; }
.extension-panel > :first-child { flex: 1 1 280px; min-width: 0; }
</style>
