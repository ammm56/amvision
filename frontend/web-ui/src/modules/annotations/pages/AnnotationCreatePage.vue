<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ArrowLeft, CheckCircle2, Plus, Trash2 } from '@lucide/vue'
import { useFeedbackStore } from '@/app/stores/feedback.store'
import { useProjectStore } from '@/app/stores/project.store'
import { useSessionStore } from '@/app/stores/session.store'
import Button from '@/shared/ui/components/Button.vue'
import FilePicker from '@/shared/ui/components/FilePicker.vue'
import PaginationControls from '@/shared/ui/components/PaginationControls.vue'
import Select from '@/shared/ui/components/Select.vue'
import WizardFooter from '@/shared/ui/components/WizardFooter.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import AnnotationSourceSamples from '../components/AnnotationSourceSamples.vue'
import AnnotationHelp from '../components/AnnotationHelp.vue'
import {
  listDatasetVersionPage,
  getDatasetWorkspace,
  type DatasetVersion,
} from '@/modules/datasets/services/dataset-workspace.service'
import {
  createJob,
  getAnnotationCapabilities,
  listImageBatches,
  uploadImages,
  type AnnotationType,
  type ImageBatch,
  type Rules,
} from '../services/annotation.service'
import { useAnnotationText } from '../composables/useAnnotationText'
import '../annotations.css'

const { text, typeName } = useAnnotationText()
const projects = useProjectStore()
const session = useSessionStore()
const feedback = useFeedbackStore()
const route = useRoute()
const router = useRouter()

const step = ref(1)
const name = ref('')
const source = ref<'dataset_version_snapshot' | 'image_batch'>('dataset_version_snapshot')
const selected = ref('')
const taskType = ref<AnnotationType>('detection')
const versions = ref<DatasetVersion[]>([])
const file = ref<File | null>(null)
const copy = ref(false)
const busy = ref(false)
const error = ref('')
const batchId = ref('')
const goAutoAfterCreate = ref(false)

function initialRules(): Rules {
  return {
    categories: [{ id: 0, name: '', color: '#3385ff', shortcut: '1', description: '', enabled: true }],
    instructions: '',
    keypoint_names: [],
    skeleton: [],
  }
}

const rules = ref<Rules>(initialRules())

const origin = computed(() => {
  const { dataset, version, project } = route.query
  return project === projects.selectedProjectId &&
    typeof dataset === 'string' &&
    typeof version === 'string' &&
    dataset &&
    version
    ? { dataset, version }
    : null
})

const backPath = computed(() =>
  origin.value
    ? '/datasets/' + encodeURIComponent(origin.value.dataset) + '/versions/' + encodeURIComponent(origin.value.version)
    : '/annotations',
)

const types = ref<AnnotationType[]>([])
const capabilityError = ref('')
const capabilityRetry = ref(0)

watch(
  [capabilityRetry, () => session.currentUser?.principal_id],
  async (_, __, invalidate) => {
    const abort = new AbortController()
    invalidate(() => abort.abort())
    types.value = []
    capabilityError.value = ''
    try {
      const result = await getAnnotationCapabilities(abort.signal)
      if (!abort.signal.aborted) {
        types.value = result.task_types
        if (types.value.length && !types.value.includes(taskType.value)) taskType.value = types.value[0]!
      }
    } catch (cause) {
      if (!abort.signal.aborted) capabilityError.value = (cause as Error).message
    }
  },
  { immediate: true },
)

const selectedVersion = computed(() => versions.value.find(v => v.dataset_version_id === selected.value))
const skeletonInput = ref('')

function setSkeleton(value: string) {
  skeletonInput.value = value
  rules.value.skeleton = value.trim()
    ? value.split(',').map(edge => {
        const [a, b] = edge.trim().split('-').map(Number)
        return [(a ?? 0) - 1, (b ?? 0) - 1] as [number, number]
      })
    : []
}

const poseRulesReady = computed(() => {
  if (taskType.value !== 'pose') return true
  const { keypoint_names: names, skeleton } = rules.value
  return (
    names.length > 0 &&
    new Set(names).size === names.length &&
    (!skeletonInput.value.trim() || /^\s*\d+\s*-\s*\d+\s*(,\s*\d+\s*-\s*\d+\s*)*$/.test(skeletonInput.value)) &&
    skeleton.every(
      ([a, b]) =>
        Number.isInteger(a) && Number.isInteger(b) && a >= 0 && b >= 0 && a < names.length && b < names.length && a !== b,
    ) &&
    new Set(skeleton.map(([a, b]) => [Math.min(a, b), Math.max(a, b)].join('-'))).size === skeleton.length
  )
})

const subset = ref(false)
const sampleIds = ref<string[]>([])
const batchMode = ref<'upload' | 'existing'>('upload')
const existingId = ref('')
const batchPage = ref<ImageBatch[]>([])
const batchOffset = ref(0)
const batchTotal = ref(0)
const batchLoading = ref(false)
const batchError = ref('')
const batchRetry = ref(0)
const existingBatch = computed(() => batchPage.value.find(item => item.id === existingId.value))

watch([source, batchMode, () => projects.selectedProjectId, batchOffset, batchRetry], async (_, __, invalidate) => {
  const abort = new AbortController()
  invalidate(() => abort.abort())
  existingId.value = ''
  batchPage.value = []
  batchTotal.value = 0
  batchError.value = ''
  batchLoading.value = false
  if (source.value !== 'image_batch' || batchMode.value !== 'existing' || !projects.selectedProjectId) return
  batchLoading.value = true
  try {
    const result = await listImageBatches(projects.selectedProjectId, batchOffset.value, abort.signal)
    if (!abort.signal.aborted) {
      batchPage.value = result.items
      batchTotal.value = result.total
    }
  } catch (cause) {
    if (!abort.signal.aborted) batchError.value = (cause as Error).message
  } finally {
    if (!abort.signal.aborted) batchLoading.value = false
  }
})

const versionOffset = ref(0)
const versionTotal = ref(0)
const versionLoading = ref(false)
const reload = ref(0)
const versionError = ref('')
const pageSize = 30
const compatible = computed(() => selectedVersion.value?.task_type === taskType.value)
const sourceReady = computed(
  () =>
    !!projects.selectedProjectId &&
    (source.value === 'image_batch'
      ? batchMode.value === 'existing'
        ? !!existingBatch.value
        : !!file.value
      : !!selectedVersion.value?.sample_count && (!subset.value || sampleIds.value.length > 0)),
)

const canNext = computed(() => {
  if (!types.value.includes(taskType.value)) return false
  if (step.value === 1) return sourceReady.value
  const names = rules.value.categories.map(c => c.name.trim())
  return (
    !!name.value.trim() &&
    names.length > 0 &&
    names.every(Boolean) &&
    new Set(names).size === names.length &&
    poseRulesReady.value
  )
})

let epoch = 0
let configuredVersion = ''

watch(
  () => projects.selectedProjectId,
  () => {
    epoch++
    step.value = 1
    rules.value = initialRules()
    skeletonInput.value = ''
    name.value = ''
    taskType.value = 'detection'
    versionOffset.value = 0
    file.value = null
    batchId.value = ''
    batchMode.value = 'upload'
    batchOffset.value = 0
    busy.value = false
    selected.value = ''
    source.value = session.hasScopes(['datasets:read']) ? 'dataset_version_snapshot' : 'image_batch'
  },
  { immediate: true, flush: 'sync' },
)

watch(
  [() => projects.selectedProjectId, versionOffset, reload, origin],
  async (_, __, invalidate) => {
    const abort = new AbortController()
    invalidate(() => abort.abort())
    versions.value = []
    selected.value = ''
    versionError.value = ''
    versionTotal.value = 0
    versionLoading.value = false
    if (!projects.selectedProjectId || !session.hasScopes(['datasets:read'])) return
    versionLoading.value = true
    try {
      if (origin.value) {
        const fixed = await getDatasetWorkspace(origin.value.dataset, origin.value.version, abort.signal)
        if (abort.signal.aborted) return
        if (fixed.project_id !== projects.selectedProjectId) {
          throw new Error(text('来源不属于当前项目', 'The source belongs to another project'))
        }
        versions.value = [fixed]
        versionTotal.value = 1
        selected.value = fixed.dataset_version_id
        return
      }
      const page = await listDatasetVersionPage(
        { project_id: projects.selectedProjectId, offset: versionOffset.value, limit: pageSize },
        abort.signal,
      )
      if (!abort.signal.aborted) {
        versions.value = page.items
        versionTotal.value = page.total
      }
    } catch (cause) {
      if (!abort.signal.aborted) versionError.value = (cause as Error).message
    } finally {
      if (!abort.signal.aborted) versionLoading.value = false
    }
  },
  { immediate: true },
)

watch(
  [source, selected],
  () => {
    subset.value = false
    sampleIds.value = []
    configuredVersion = ''
    copy.value = false
  },
  { flush: 'sync' },
)

watch(taskType, () => {
  if (!compatible.value) copy.value = false
})

function handleFileUpdate(next: File | File[] | null) {
  file.value = Array.isArray(next) ? next[0] ?? null : next
  batchId.value = ''
}

const palette = ['#3385ff', '#f59e0b', '#10b981', '#c262ec', '#ef4444', '#06b6d4']

async function next() {
  if (busy.value || !canNext.value) return
  const ticket = epoch
  error.value = ''
  busy.value = true
  try {
    const v = selectedVersion.value
    if (step.value === 1 && source.value === 'dataset_version_snapshot' && v && configuredVersion !== v.dataset_version_id) {
      const details = await getDatasetWorkspace(v.dataset_id, v.dataset_version_id)
      if (ticket !== epoch || v.dataset_version_id !== selected.value || source.value !== 'dataset_version_snapshot') return
      if (details.metadata.content_revision !== v.metadata.content_revision) {
        reload.value++
        throw new Error(text('来源版本已变化，请重新选择范围。', 'The source changed. Select the range again.'))
      }
      taskType.value = types.value.includes(v.task_type as AnnotationType) ? (v.task_type as AnnotationType) : types.value[0]!
      rules.value.categories = details.categories.map((c, i) => ({
        id: c.category_id,
        name: c.name,
        color: palette[i % palette.length]!,
        shortcut: i < 9 ? String(i + 1) : '',
        description: '',
        enabled: true,
      }))
      rules.value.keypoint_names = []
      setSkeleton('')
      if (v.task_type === 'pose' && details.categories.length) {
        const schemas = details.metadata.pose_category_schemas as
          | Record<string, { keypoints?: string[]; skeleton?: [number, number][] }>
          | undefined
        const schema = schemas?.[String(details.categories[0]!.category_id)]
        if (schema?.keypoints) {
          rules.value.keypoint_names = [...schema.keypoints]
          setSkeleton((schema.skeleton ?? []).map(edge => edge.join('-')).join(', '))
        }
      }
      if (!rules.value.categories.length) addCategory()
      if (!name.value.trim()) {
        name.value = `${v.dataset_id} v${v.version_number} ${text('标注作业', 'job')}`
      }
      configuredVersion = v.dataset_version_id
    } else if (step.value === 1 && source.value === 'image_batch' && !name.value.trim()) {
      const base = (batchMode.value === 'existing' ? existingBatch.value?.file_name : file.value?.name) || ''
      if (base) name.value = base.replace(/\.zip$/i, '')
    }
    step.value++
  } catch (cause) {
    if (ticket === epoch) error.value = (cause as Error).message
  } finally {
    if (ticket === epoch) busy.value = false
  }
}

function addCategory() {
  const idx = rules.value.categories.length
  rules.value.categories.push({
    id: Math.max(-1, ...rules.value.categories.map(c => c.id)) + 1,
    name: '',
    color: palette[idx % palette.length]!,
    shortcut: idx < 9 ? String(idx + 1) : '',
    description: '',
    enabled: true,
  })
}

function removeCategory(index: number) {
  if (rules.value.categories.length <= 1) return
  rules.value.categories.splice(index, 1)
}

let requestId = crypto.randomUUID()
let lastConfig = ''

async function create() {
  if (busy.value || !sourceReady.value || !canNext.value) return
  const ticket = epoch
  const project = projects.selectedProjectId
  busy.value = true
  error.value = ''
  try {
    if (source.value === 'image_batch' && batchMode.value === 'upload' && file.value && !batchId.value) {
      const uploaded = await uploadImages(project, file.value)
      if (ticket !== epoch) return
      batchId.value = uploaded.image_batch_id
    }
    const config = {
      project_id: project,
      name: name.value,
      task_type: taskType.value,
      source_kind: source.value,
      dataset_version_id: source.value === 'dataset_version_snapshot' ? selected.value : null,
      expected_content_revision:
        source.value === 'dataset_version_snapshot' ? String(selectedVersion.value?.metadata.content_revision ?? '') : null,
      image_batch_id:
        source.value === 'image_batch' ? (batchMode.value === 'existing' ? existingId.value : batchId.value) : null,
      copy_annotations: source.value === 'dataset_version_snapshot' && compatible.value && copy.value,
      sample_ids: source.value === 'dataset_version_snapshot' && subset.value ? sampleIds.value : [],
      rules: {
        ...rules.value,
        anomaly_region_required: (taskType.value === 'anomaly' && rules.value.anomaly_region_required) || undefined,
      },
    }
    const signature = JSON.stringify(config)
    if (signature !== lastConfig) {
      requestId = crypto.randomUUID()
      lastConfig = signature
    }
    const result = await createJob({ ...config, request_id: requestId })
    if (ticket !== epoch) return
    feedback.success(text('标注作业已创建，正在准备样本', 'Annotation job created'))
    const autoSupported = ['classification', 'detection', 'segmentation', 'obb', 'pose'].includes(taskType.value)
    await router.push({
      path: `/annotations/${encodeURIComponent(result.job_id)}${goAutoAfterCreate.value && autoSupported ? '/auto-label' : ''}`,
      query: {
        task: result.task_id,
      },
    })
  } catch (e) {
    if (ticket === epoch) error.value = (e as Error).message
  } finally {
    if (ticket === epoch) busy.value = false
  }
}
</script>

<template>
  <main class="annotation-page ann-create-page">
    <header class="ann-page-header">
      <div class="ann-page-header__left">
        <Button variant="secondary" @click="router.push(backPath)">
          <ArrowLeft :size="15" />
          {{ text('返回', 'Back') }}
        </Button>
        <h1 class="ann-page-header__title">{{ text('新建标注作业', 'New annotation job') }}</h1>
      </div>
    </header>

    <ol class="ann-stepper" :aria-label="text('创建步骤', 'Steps')">
      <li class="ann-step" :class="{ 'is-active': step === 1, 'is-done': step > 1 }">
        <span class="ann-step__num">{{ step > 1 ? '✓' : '1' }}</span>
        <strong>{{ text('选择来源', 'Choose source') }}</strong>
        <span class="ann-step__line" :class="{ 'is-active': step > 1 }" aria-hidden="true" />
      </li>
      <li class="ann-step" :class="{ 'is-active': step === 2, 'is-done': step > 2 }">
        <span class="ann-step__num">{{ step > 2 ? '✓' : '2' }}</span>
        <strong>{{ text('类别与规则', 'Classes and rules') }}</strong>
        <span class="ann-step__line" :class="{ 'is-active': step > 2 }" aria-hidden="true" />
      </li>
      <li class="ann-step ann-step--last" :class="{ 'is-active': step === 3 }">
        <span class="ann-step__num">3</span>
        <strong>{{ text('确认创建', 'Confirm & create') }}</strong>
      </li>
    </ol>

    <InlineError v-if="error" :message="error" />
    <div v-if="capabilityError" class="annotation-error" role="alert">
      <span>{{ capabilityError }}</span>
      <Button size="sm" @click="capabilityRetry++">{{ text('重试', 'Retry') }}</Button>
    </div>

    <div v-if="step > 1 && source === 'dataset_version_snapshot' && selectedVersion" class="ann-meta-bar">
      <div class="ann-meta-item">
        <small>{{ text('数据来源', 'Source') }}</small>
        <strong>{{ selectedVersion.dataset_id }} v{{ selectedVersion.version_number }}</strong>
      </div>
      <div class="ann-meta-item">
        <small>{{ text('来源类型', 'Source type') }}</small>
        <strong>{{ typeName(selectedVersion.task_type) }}</strong>
      </div>
      <div class="ann-meta-item">
        <small>{{ text('选中样本', 'Selected samples') }}</small>
        <strong>{{ subset ? sampleIds.length : selectedVersion.sample_count }} {{ text('张', 'images') }}</strong>
      </div>
      <div class="ann-meta-item">
        <small>{{ text('来源划分', 'Splits') }}</small>
        <strong>{{ Object.entries(selectedVersion.split_counts).map(([split, count]) => `${split} ${count}`).join(' / ') }}</strong>
      </div>
      <div v-if="step === 3" class="ann-meta-item">
        <small>{{ text('内容修订', 'Content revision') }}</small>
        <strong>{{ selectedVersion.metadata.content_revision || '—' }}</strong>
      </div>
    </div>

    <section class="annotation-panel ann-create-card" :aria-busy="busy">
      <template v-if="step === 1">
        <div class="ann-form-block">
          <span class="ann-field-heading">{{ text('数据来源类型', 'Source kind') }}</span>
          <div class="ann-choice-cards ann-choice-cards--two">
            <label
              class="ann-choice-card"
              :class="{ 'is-selected': source === 'dataset_version_snapshot', 'is-disabled': !session.hasScopes(['datasets:read']) }"
            >
              <input
                v-model="source"
                type="radio"
                value="dataset_version_snapshot"
                :disabled="!session.hasScopes(['datasets:read'])"
              />
              <div class="ann-choice-card__body">
                <strong>{{ text('已有数据集版本', 'Existing dataset version') }}</strong>
                <small>{{ text('复制数据集快照与可选历史标注进行补标或复核。', 'Create a job from an existing dataset version snapshot.') }}</small>
              </div>
            </label>
            <label class="ann-choice-card" :class="{ 'is-selected': source === 'image_batch' }">
              <input v-model="source" type="radio" value="image_batch" />
              <div class="ann-choice-card__body">
                <strong>{{ text('未标注图片 ZIP', 'Unannotated image ZIP') }}</strong>
                <small>{{ text('上传新的图片压缩包或复用项目中已有图片批次。', 'Upload a new ZIP archive or reuse an existing image batch.') }}</small>
              </div>
            </label>
          </div>
        </div>

        <template v-if="source === 'dataset_version_snapshot'">
          <div class="ann-form-block">
            <span class="ann-field-heading">{{ text('选择数据集版本', 'Select dataset version') }}</span>
            <Select
              v-model="selected"
              :disabled="versionLoading || busy"
              :aria-label="text('数据集版本', 'Dataset version')"
              :placeholder="text('请选择数据集版本', 'Select dataset version')"
              :options="versions.map(v => ({ value: v.dataset_version_id, label: `${v.dataset_id} v${v.version_number} · ${v.sample_count} ${text('张', 'images')}` }))"
            />
            <div class="annotation-toolbar">
              <span v-if="versionError" role="alert" class="annotation-error grow">{{ versionError }}</span>
              <span v-else role="status" class="annotation-muted grow">
                {{
                  versionLoading
                    ? text('正在读取版本…', 'Loading versions…')
                    : versionTotal
                      ? `${versionOffset + 1}–${Math.min(versionOffset + pageSize, versionTotal)} / ${versionTotal}`
                      : text('没有可选版本', 'No available versions')
                }}
              </span>
              <Button v-if="versionError" size="sm" @click="reload++">{{ text('重新读取', 'Reload') }}</Button>
              <Button
                v-if="versionOffset || versionTotal > pageSize"
                size="sm"
                :disabled="busy || versionLoading || !versionOffset"
                @click="versionOffset -= pageSize"
              >
                {{ text('上一页', 'Previous') }}
              </Button>
              <Button
                v-if="versionOffset || versionTotal > pageSize"
                size="sm"
                :disabled="busy || versionLoading || versionOffset + pageSize >= versionTotal"
                @click="versionOffset += pageSize"
              >
                {{ text('下一页', 'Next') }}
              </Button>
            </div>
            <label v-if="selectedVersion" class="ann-inline-check">
              <input v-model="subset" type="checkbox" />
              <span>{{ text('仅使用选中样本', 'Use selected samples only') }}</span>
            </label>
            <AnnotationSourceSamples
              v-if="subset && selectedVersion"
              :key="selected"
              v-model="sampleIds"
              :dataset="selectedVersion.dataset_id"
              :version="selected"
            />
          </div>
        </template>

        <template v-else>
          <div class="ann-form-block">
            <span class="ann-field-heading">{{ text('图片批次方式', 'Image batch mode') }}</span>
            <Select
              v-model="batchMode"
              :aria-label="text('图片批次来源', 'Image batch source')"
              :options="[
                { value: 'upload', label: text('上传新图片 ZIP', 'Upload new ZIP') },
                { value: 'existing', label: text('使用已有图片批次', 'Reuse existing image batch') },
              ]"
            />

            <template v-if="batchMode === 'upload'">
              <FilePicker
                :model-value="file"
                :label="text('选择或拖拽图片 ZIP 压缩包', 'Choose or drop image ZIP')"
                :description="text('支持标准图片文件打包后的 .zip 文件，服务端将自动解压并校验完整性。', 'Supports .zip image archives; server will extract and validate images.')"
                accept=".zip"
                icon="archive"
                show-clear
                :disabled="busy"
                @update:model-value="handleFileUpdate"
              />
              <div v-if="file" class="ann-check-pills">
                <span class="ann-check-pill">
                  <CheckCircle2 :size="14" aria-hidden="true" />
                  {{ file.name }} · {{ text('格式检查通过，创建时自动上传', 'Ready to upload & extract on create') }}
                </span>
              </div>
            </template>

            <template v-else>
              <Select
                v-model="existingId"
                :disabled="batchLoading"
                :aria-label="text('选择图片批次', 'Select image batch')"
                :placeholder="text('请选择已有图片批次', 'Select existing image batch')"
                :options="batchPage.map(b => ({ value: b.id, label: b.file_name, description: b.sample_count === null ? text('待验证', 'Pending validation') : `${b.sample_count} ${text('张', 'images')}` }))"
              />
              <InlineError v-if="batchError" :message="batchError" />
              <div v-else-if="batchLoading || !batchPage.length" class="annotation-muted" role="status">
                {{ batchLoading ? text('正在读取…', 'Loading…') : text('暂无已上传的图片批次', 'No image batches uploaded yet') }}
              </div>
              <PaginationControls
                v-if="batchOffset || batchTotal > 20"
                :offset="batchOffset"
                :limit="20"
                :item-count="batchPage.length"
                :total-count="batchTotal"
                :page-sizes="[]"
                :disabled="batchLoading"
                @previous="batchOffset -= 20"
                @next="batchOffset += 20"
                @go="batchOffset = $event"
              />
            </template>
          </div>
        </template>
      </template>

      <template v-else-if="step === 2">
        <div class="ann-form-grid-two">
          <label class="ann-drawer-field">
            <span class="ann-drawer-field__label">{{ text('作业名称', 'Job name') }} *</span>
            <input
              v-model="name"
              maxlength="255"
              :placeholder="text('例如：零件补标-01', 'e.g. Parts labeling 01')"
            />
          </label>
          <div class="ann-drawer-field">
            <span class="ann-drawer-field__label">{{ text('标注类型', 'Annotation type') }} *</span>
            <Select
              v-model="taskType"
              :aria-label="text('标注类型', 'Annotation type')"
              :options="types.map(t => ({ value: t, label: typeName(t) }))"
            />
          </div>
        </div>

        <label v-if="source === 'dataset_version_snapshot'" class="ann-inline-check">
          <input v-model="copy" :disabled="!compatible" type="checkbox" />
          <span>
            {{ text('复制已有标注', 'Copy existing annotations') }}
            <AnnotationHelp
              :label="text('复制标注说明', 'Copy annotation help')"
              :content="text('仅在同任务类型下可用，复制后标注进入草稿状态仍需复核。', 'Available only when task type matches. Copied annotations become drafts requiring review.')"
            />
          </span>
        </label>

        <div class="ann-form-block">
          <div class="ann-page-header">
            <span class="ann-field-heading">{{ text('标注类别定义', 'Class definitions') }}</span>
            <Button size="sm" variant="secondary" @click="addCategory">
              <Plus :size="14" />
              {{ text('添加类别', 'Add class') }}
            </Button>
          </div>
          <div class="ann-table-wrap">
            <table class="ann-table">
              <thead>
                <tr>
                  <th style="width: 64px">{{ text('编号', 'ID') }}</th>
                  <th style="width: 72px">{{ text('颜色', 'Color') }}</th>
                  <th>{{ text('类别名称', 'Class name') }} *</th>
                  <th style="width: 96px">{{ text('快捷键', 'Key') }}</th>
                  <th>{{ text('标注说明', 'Description') }}</th>
                  <th style="width: 70px">{{ text('操作', 'Action') }}</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="(category, idx) in rules.categories" :key="category.id">
                  <td class="ann-num">#{{ category.id }}</td>
                  <td>
                    <input
                      v-model="category.color"
                      type="color"
                      class="ann-color-input"
                      :aria-label="text('类别颜色', 'Class color')"
                    />
                  </td>
                  <td>
                    <input
                      v-model="category.name"
                      class="ann-cell-input"
                      :placeholder="text('输入类别名称', 'Class name')"
                    />
                  </td>
                  <td>
                    <input
                      v-model="category.shortcut"
                      maxlength="8"
                      class="ann-cell-input"
                      :placeholder="String(idx + 1)"
                    />
                  </td>
                  <td>
                    <input
                      v-model="category.description"
                      class="ann-cell-input"
                      :placeholder="text('可选标注指引', 'Optional guide')"
                    />
                  </td>
                  <td>
                    <Button
                      size="sm"
                      variant="ghost"
                      icon-only
                      :disabled="rules.categories.length <= 1"
                      :aria-label="text('删除类别', 'Remove class')"
                      @click="removeCategory(idx)"
                    >
                      <Trash2 :size="14" />
                    </Button>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>

        <label v-if="taskType === 'anomaly'" class="ann-inline-check">
          <input v-model="rules.anomaly_region_required" type="checkbox" />
          <span>{{ text('异常样本必须标注缺陷区域', 'Require defect region on anomalous samples') }}</span>
        </label>

        <div v-if="taskType === 'pose'" class="ann-form-grid-two">
          <label class="ann-drawer-field">
            <span class="ann-drawer-field__label">{{ text('关键点名称（逗号分隔）', 'Keypoint names (comma separated)') }}</span>
            <input
              :value="rules.keypoint_names.join(', ')"
              placeholder="head, shoulder_l, shoulder_r"
              @change="rules.keypoint_names = ($event.target as HTMLInputElement).value.split(',').map(s => s.trim()).filter(Boolean)"
            />
          </label>
          <label class="ann-drawer-field">
            <span class="ann-drawer-field__label">{{ text('骨架连线（1起始编号）', 'Skeleton edges (1-based)') }}</span>
            <input
              :value="skeletonInput"
              placeholder="1-2, 2-3"
              @input="setSkeleton(($event.target as HTMLInputElement).value)"
            />
          </label>
        </div>

        <label class="ann-drawer-field">
          <span class="ann-drawer-field__label">{{ text('作业级标注规范说明', 'Job instructions') }}</span>
          <textarea
            v-model="rules.instructions"
            maxlength="10000"
            :placeholder="text('可选，用于向标注员和复核员展示统一标注要求', 'Optional shared annotation guidelines')"
          />
        </label>
      </template>

      <template v-else>
        <div class="ann-summary-card">
          <h2 class="ann-summary-title">{{ name }}</h2>
          <div class="ann-meta-bar">
            <div class="ann-meta-item">
              <small>{{ text('任务类型', 'Task type') }}</small>
              <strong>{{ typeName(taskType) }}</strong>
            </div>
            <div class="ann-meta-item">
              <small>{{ text('来源', 'Source') }}</small>
              <strong>
                {{
                  source === 'image_batch'
                    ? batchMode === 'existing'
                      ? existingBatch?.file_name
                      : file?.name
                    : `${selectedVersion?.dataset_id} v${selectedVersion?.version_number}`
                }}
              </strong>
            </div>
            <div class="ann-meta-item">
              <small>{{ text('类别数量', 'Classes') }}</small>
              <strong>{{ rules.categories.length }} {{ text('个', 'classes') }}</strong>
            </div>
            <div v-if="source === 'dataset_version_snapshot'" class="ann-meta-item">
              <small>{{ text('已有标注', 'Existing annotations') }}</small>
              <strong>{{ compatible && copy ? text('复制为草稿', 'Copy as draft') : text('不复制', 'Do not copy') }}</strong>
            </div>
          </div>

          <div class="ann-category-pills">
            <span v-for="c in rules.categories" :key="c.id" class="ann-cat-chip">
              <i class="ann-color-dot" :style="{ background: c.color }" />
              <span>{{ c.name }}</span>
              <kbd v-if="c.shortcut" class="ann-keycap">{{ c.shortcut }}</kbd>
            </span>
          </div>

          <p v-if="rules.instructions" class="annotation-muted">{{ rules.instructions }}</p>

          <label v-if="['classification', 'detection', 'segmentation', 'obb', 'pose'].includes(taskType)" class="ann-inline-check">
            <input v-model="goAutoAfterCreate" type="checkbox" />
            <span>{{ text('创建后前往自动标注面板', 'Open auto-annotation tab after creation') }}</span>
          </label>
        </div>
      </template>

      <WizardFooter>
        <template #start>
          <Button v-if="step > 1" variant="secondary" :disabled="busy" @click="step--">
            {{ text('上一步', 'Back') }}
          </Button>
        </template>
        <Button variant="secondary" :disabled="busy" @click="router.push(backPath)">
          {{ text('取消', 'Cancel') }}
        </Button>
        <Button v-if="step < 3" variant="primary" :disabled="!canNext" :loading="busy" @click="next">
          {{ text('下一步', 'Next') }}
        </Button>
        <Button v-else variant="primary" :loading="busy" @click="create">
          {{ text('创建标注作业', 'Create annotation job') }}
        </Button>
      </WizardFooter>
    </section>
  </main>
</template>

<style scoped>
.ann-create-page {
  max-width: 1080px;
}
.ann-create-card {
  display: grid;
  gap: 20px;
}
.ann-form-block {
  display: grid;
  gap: 10px;
}
.ann-field-heading {
  font-size: 13px;
  font-weight: 600;
  color: var(--am-text-strong);
}
.ann-form-grid-two {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
  gap: 16px;
}
.ann-inline-check {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  color: var(--am-text);
  cursor: pointer;
}
.ann-color-input {
  width: 30px;
  height: 30px;
  padding: 0;
  border: 0;
  background: transparent;
  cursor: pointer;
}
.ann-cell-input {
  width: 100%;
  box-sizing: border-box;
}
.ann-summary-card {
  display: grid;
  gap: 14px;
}
.ann-summary-title {
  margin: 0;
  font-size: 17px;
  color: var(--am-text-strong);
}
.ann-category-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.ann-cat-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 5px 10px;
  border: 1px solid var(--am-border);
  border-radius: 6px;
  background: var(--am-surface-soft);
  font-size: 13px;
}
</style>
