<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ArrowLeft, ExternalLink, Save, ShieldCheck } from '@lucide/vue'
import { useFeedbackStore } from '@/app/stores/feedback.store'
import { formatSystemDateTime } from '@/shared/formatters/date-time'
import { apiRequest } from '@/shared/api/http-client'
import Button from '@/shared/ui/components/Button.vue'
import ConfirmDialog from '@/shared/ui/components/ConfirmDialog.vue'
import Select from '@/shared/ui/components/Select.vue'
import WizardFooter from '@/shared/ui/components/WizardFooter.vue'
import ResourceTable from '@/shared/ui/data-display/ResourceTable.vue'
import StatusBadge from '@/shared/ui/data-display/StatusBadge.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import PageLoading from '@/shared/ui/feedback/PageLoading.vue'
import TaskProgress from '@/modules/tasks/components/TaskProgress.vue'
import PublicationDataset from '../components/PublicationDataset.vue'
import AnnotationQualityDrawer from '../components/AnnotationQualityDrawer.vue'
import * as api from '../services/annotation.service'
import { useAnnotationText } from '../composables/useAnnotationText'
import '../annotations.css'

const route = useRoute()
const router = useRouter()
const feedback = useFeedbackStore()
const { text, typeName } = useAnnotationText()

const jobId = computed(() => String(route.params.jobId))
const step = ref(1)
const job = ref<api.AnnotationJob | null>(null)
const versions = ref<api.AnnotationVersion[]>([])
const loading = ref(true)
const error = ref('')

const selectedVersionId = ref(typeof route.query.versionId === 'string' ? route.query.versionId : '')
const targetDataset = ref('')
const publishMode = ref<'approved' | 'preserve_source'>('approved')
const trainRatio = ref(0.8)

const previewRunning = ref(false)
const summary = ref<api.PublicationSummary | null>(null)
const publishTaskId = ref('')
const publishState = ref('')
const publishProgress = ref<number | null>(null)
const publishResult = ref<{ dataset_id?: string; dataset_version_id?: string; version_number?: number } | null>(null)
const busy = ref(false)

const saveVersionOpen = ref(false)
const qualityOpen = ref(false)
const saveDescription = ref('')

let requestId = crypto.randomUUID()
let previewTimer: AbortController | undefined
let pollTimer: ReturnType<typeof setTimeout> | undefined

const selectedVersion = computed(() => versions.value.find(v => v.id === selectedVersionId.value) ?? null)

const totalSamples = computed(() =>
  job.value ? Object.values(job.value.counts).reduce((a, b) => a + b, 0) : 0,
)

const canPreserveSource = computed(
  () =>
    job.value?.source.kind === 'dataset_version_snapshot' &&
    job.value.rules.categories.length > 0,
)

async function loadInitial() {
  loading.value = true
  error.value = ''
  try {
    const [loadedJob, versionPage] = await Promise.all([
      api.getJob(jobId.value),
      api.listVersions(jobId.value, { offset: 0, limit: 100 }),
    ])
    job.value = loadedJob
    versions.value = versionPage.items
    if (!selectedVersionId.value || !versions.value.some(v => v.id === selectedVersionId.value)) {
      selectedVersionId.value = versions.value[0]?.id ?? ''
    }
    if (loadedJob.source.kind === 'dataset_version_snapshot' && loadedJob.source.dataset_id) {
      targetDataset.value = loadedJob.source.dataset_id
      publishMode.value = 'preserve_source'
    }
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    loading.value = false
  }
}

watch(jobId, () => void loadInitial(), { immediate: true })
watch([selectedVersionId, targetDataset, publishMode, trainRatio], () => {
  requestId = crypto.randomUUID()
  summary.value = null
})

onBeforeUnmount(() => {
  previewTimer?.abort()
  clearTimeout(pollTimer)
})

async function createQuickVersion() {
  if (!job.value || busy.value) return
  busy.value = true
  error.value = ''
  try {
    const result = await api.saveVersion(jobId.value, job.value.revision, saveDescription.value.trim())
    saveVersionOpen.value = false
    for (;;) {
      const op = await apiRequest<{ state: string; result?: { version_id?: string }; error?: string }>(
        `${api.jobPath(jobId.value)}/operations/${encodeURIComponent(result.task_id)}`,
      )
      if (op.state === 'succeeded') {
        await loadInitial()
        if (op.result?.version_id) selectedVersionId.value = op.result.version_id
        feedback.success(text('标注版本已保存', 'Annotation version saved'))
        return
      }
      if (['failed', 'cancelled', 'timed_out'].includes(op.state)) {
        throw new Error(op.error || text('保存版本失败', 'Failed to save version'))
      }
      await new Promise(resolve => setTimeout(resolve, 600))
    }
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    busy.value = false
  }
}

async function runChecksAndProceed() {
  if (!job.value || !selectedVersionId.value || !targetDataset.value) return
  previewTimer?.abort()
  const controller = new AbortController()
  previewTimer = controller
  previewRunning.value = true
  error.value = ''
  try {
    const result = await api.previewPublication(
      jobId.value,
      selectedVersionId.value,
      job.value.revision,
      targetDataset.value,
      publishMode.value,
      trainRatio.value,
    )
    if (!controller.signal.aborted) {
      summary.value = result
      step.value = 2
    }
  } catch (e) {
    if (!controller.signal.aborted) error.value = (e as Error).message
  } finally {
    if (previewTimer === controller) previewRunning.value = false
  }
}

async function startPublish() {
  if (!job.value || !selectedVersionId.value || !targetDataset.value || busy.value) return
  busy.value = true
  error.value = ''
  publishState.value = 'queued'
  publishProgress.value = null
  publishResult.value = null
  try {
    const receipt = await api.publishVersion(
      jobId.value,
      selectedVersionId.value,
      job.value.revision,
      targetDataset.value,
      publishMode.value,
      trainRatio.value,
      requestId,
    )
    publishTaskId.value = receipt.task_id
    step.value = 3
    void pollPublishTask(receipt.task_id)
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    busy.value = false
  }
}

async function pollPublishTask(taskId: string) {
  clearTimeout(pollTimer)
  try {
    const op = await apiRequest<{
      state: string
      error: string | null
      progress: { percent?: number }
      result?: { dataset_id?: string; dataset_version_id?: string; version_number?: number }
    }>(`${api.jobPath(jobId.value)}/operations/${encodeURIComponent(taskId)}`)
    publishState.value = op.state
    publishProgress.value = op.progress?.percent ?? null
    if (op.state === 'succeeded') {
      publishResult.value = op.result ?? null
      feedback.success(text('已生成新的数据集版本', 'Dataset version published'))
      return
    }
    if (['failed', 'cancelled', 'timed_out'].includes(op.state)) {
      error.value = op.error || text('发布未能完成', 'Publication failed')
      return
    }
    pollTimer = setTimeout(() => void pollPublishTask(taskId), 900)
  } catch (e) {
    error.value = (e as Error).message
  }
}

async function cancelPublish() {
  if (!publishTaskId.value) return
  try {
    await api.cancelOperation(jobId.value, publishTaskId.value)
  } catch (e) {
    error.value = (e as Error).message
  }
}
</script>

<template>
  <section class="annotation-page ann-publish-page">
    <header class="ann-page-header">
      <div class="ann-page-header__left">
        <Button variant="secondary" @click="router.push(`/annotations/${encodeURIComponent(jobId)}/versions`)">
          <ArrowLeft :size="15" />
          {{ text('返回版本列表', 'Back to versions') }}
        </Button>
        <h1 class="ann-page-header__title">{{ text('生成数据集版本', 'Publish dataset version') }}</h1>
        <span v-if="job" class="ann-type-pill">{{ typeName(job.task_type) }}</span>
      </div>
    </header>

    <div v-if="job" class="ann-stats-strip">
      <div class="ann-stats-strip__item ann-stats-strip__item--wide">
        <strong>
          {{
            job.source.kind === 'image_batch'
              ? text('未标注图片 ZIP', 'Image ZIP')
              : job.source.kind === 'instance_segmentation_conversion'
                ? text('实例分割转换', 'Instance -> semantic')
                : `${job.source.dataset_id}${job.source.version_number ? ` v${job.source.version_number}` : ''}`
          }}
        </strong>
        <span>{{ text('来源', 'Source') }}</span>
      </div>
      <div class="ann-stats-strip__item ann-stats-strip__item--wide">
        <strong :title="job.name">{{ job.name }}</strong>
        <span>{{ text('当前作业', 'Job') }}</span>
      </div>
      <div class="ann-stats-strip__item">
        <strong>{{ totalSamples }}</strong>
        <span>{{ text('作业样本数', 'Images') }}</span>
      </div>
      <div class="ann-stats-strip__item">
        <strong>{{ job.counts.approved ?? 0 }}</strong>
        <span>{{ text('已复核通过', 'Approved') }}</span>
      </div>
      <div class="ann-stats-strip__item ann-stats-strip__item--wide">
        <strong>{{ formatSystemDateTime(job.updated_at, 'minutes') }}</strong>
        <span>{{ text('更新时间', 'Updated') }}</span>
      </div>
    </div>

    <ol class="ann-stepper" :aria-label="text('发布步骤', 'Publication steps')">
      <li class="ann-step" :class="{ 'is-active': step === 1, 'is-done': step > 1 }">
        <span class="ann-step__num">{{ step > 1 ? '✓' : '1' }}</span>
        <strong>{{ text('选择范围与版本', 'Select scope & version') }}</strong>
        <span class="ann-step__line" :class="{ 'is-active': step > 1 }" />
      </li>
      <li class="ann-step" :class="{ 'is-active': step === 2, 'is-done': step > 2 }">
        <span class="ann-step__num">{{ step > 2 ? '✓' : '2' }}</span>
        <strong>{{ text('检查差异与校验', 'Check diff & validation') }}</strong>
        <span class="ann-step__line" :class="{ 'is-active': step > 2 }" />
      </li>
      <li class="ann-step ann-step--last" :class="{ 'is-active': step === 3 }">
        <span class="ann-step__num">3</span>
        <strong>{{ text('生成结果', 'Publish result') }}</strong>
      </li>
    </ol>

    <InlineError v-if="error" :message="error" />
    <PageLoading v-if="loading && !job" />

    <section v-else-if="job" class="annotation-panel ann-publish-card">
      <template v-if="step === 1">
        <div class="ann-form-block">
          <div class="ann-page-header">
            <span class="ann-field-heading">{{ text('固定标注版本', 'Annotation snapshot version') }} *</span>
            <div class="ann-row-actions">
              <Button size="sm" variant="secondary" @click="qualityOpen = true">
                <ShieldCheck :size="14" />
                {{ text('运行质量预检', 'Quality check') }}
              </Button>
              <Button size="sm" variant="secondary" @click="saveDescription = ''; saveVersionOpen = true">
                <Save :size="14" />
                {{ text('保存当前草稿为新版本', 'Save current as version') }}
              </Button>
            </div>
          </div>
          <Select
            v-model="selectedVersionId"
            :disabled="!versions.length"
            :placeholder="text('请先保存一个标注版本', 'Save an annotation version first')"
            :aria-label="text('标注版本', 'Annotation version')"
            :options="versions.map(v => ({ value: v.id, label: `v${v.number} (${text('已固定', 'Frozen')}) · ${v.summary?.counts.approved ?? 0} ${text('张已通过', 'approved')}${v.description ? ` · ${v.description}` : ''}` }))"
          />
          <p class="annotation-muted">
            {{ text('数据集版本始终从已固定的标注版本物化生成，保证可追溯与可复现。', 'Dataset versions are published from immutable annotation versions for full traceability.') }}
          </p>
        </div>

        <div class="ann-form-block">
          <PublicationDataset v-model="targetDataset" :project="job.project_id" :type="job.task_type" />
        </div>

        <div class="ann-form-block">
          <span class="ann-field-heading">{{ text('发布范围模式', 'Publication mode') }}</span>
          <div class="ann-choice-cards">
            <label
              class="ann-choice-card"
              :class="{ 'is-selected': publishMode === 'preserve_source', 'is-disabled': !canPreserveSource }"
            >
              <input v-model="publishMode" type="radio" value="preserve_source" :disabled="!canPreserveSource" />
              <div class="ann-choice-card__body">
                <strong>{{ text('保留来源全部样本并更新已通过标注', 'Preserve full source & update approved samples') }}</strong>
                <small>{{ text('基于来源数据集完整清单输出，仅用本作业已通过样本替换对应标注并保留原 train/val 划分。', 'Keeps all source samples and splits, replacing only samples approved in this job.') }}</small>
              </div>
            </label>
            <label class="ann-choice-card" :class="{ 'is-selected': publishMode === 'approved' }">
              <input v-model="publishMode" type="radio" value="approved" />
              <div class="ann-choice-card__body">
                <strong>{{ text('仅输出已通过样本', 'Publish approved samples only') }}</strong>
                <small>{{ text('只导出当前固定版本中审核通过的样本，并按指定训练集比例划分 train / val。', 'Exports only approved samples from the selected version using the configured train/val split.') }}</small>
              </div>
            </label>
          </div>
        </div>

        <label v-if="publishMode === 'approved'" class="ann-drawer-field" style="max-width: 220px">
          <span class="ann-drawer-field__label">{{ text('训练集划分比例 (train)', 'Training split ratio') }}</span>
          <input v-model.number="trainRatio" type="number" min="0" max="1" step="0.05" />
        </label>
      </template>

      <template v-else-if="step === 2 && summary">
        <div class="ann-meta-bar">
          <div class="ann-meta-item">
            <small>{{ text('目标数据集', 'Target dataset') }}</small>
            <strong>{{ targetDataset }}</strong>
          </div>
          <div class="ann-meta-item">
            <small>{{ text('预计输出版本', 'Next dataset version') }}</small>
            <strong>v{{ summary.next_version_number ?? '新版本' }}</strong>
          </div>
          <div class="ann-meta-item">
            <small>{{ text('标注版本', 'Annotation version') }}</small>
            <strong>v{{ selectedVersion?.number }} ({{ text('已固定', 'Frozen') }})</strong>
          </div>
          <div class="ann-meta-item">
            <small>{{ text('发布模式', 'Mode') }}</small>
            <strong>
              {{
                publishMode === 'preserve_source'
                  ? text('保留来源全部样本并更新已通过', 'Preserve source + update approved')
                  : text('仅输出已通过样本', 'Approved subset only')
              }}
            </strong>
          </div>
        </div>

        <div class="ann-check-pills">
          <StatusBadge
            with-dot
            :tone="summary.checks && !summary.checks.categories_valid ? 'danger' : 'success'"
            :label="text('类别有效', 'Classes valid')"
          />
          <StatusBadge
            with-dot
            :tone="summary.checks && !summary.checks.geometry_valid ? 'danger' : 'success'"
            :label="text('坐标与规则有效', 'Geometry valid')"
          />
          <StatusBadge
            with-dot
            :tone="summary.checks && !summary.checks.media_readable ? 'danger' : 'success'"
            :label="text('图片资源可读', 'Media readable')"
          />
          <span v-if="summary.diff_summary" class="ann-type-pill">
            {{ text('对象变化', 'Object diff') }}：
            +{{ summary.diff_summary.added }} {{ text('新增', 'added') }} /
            ~{{ summary.diff_summary.modified }} {{ text('修改', 'mod') }} /
            -{{ summary.diff_summary.deleted }} {{ text('删除', 'del') }}
          </span>
        </div>

        <ResourceTable embedded class="ann-table-wrap ann-table" :label="text('输出样本统计', 'Output summary table')">
            <thead>
              <tr>
                <th>{{ text('数据来源', 'Data source') }}</th>
                <th>{{ text('样本数', 'Samples') }}</th>
                <th>{{ text('已通过 / 负样本', 'Approved / negatives') }}</th>
                <th>train</th>
                <th>val</th>
              </tr>
            </thead>
            <tbody>
              <tr>
                <td><strong>{{ text('来自本作业（更新）', 'From this job (updated)') }}</strong></td>
                <td class="ann-num">{{ summary.approved_count }}</td>
                <td class="ann-num">{{ summary.approved_count }} / {{ summary.negative_count }}</td>
                <td class="ann-num">{{ publishMode === 'approved' ? (summary.splits.train ?? 0) : '—' }}</td>
                <td class="ann-num">{{ publishMode === 'approved' ? (summary.splits.val ?? 0) : '—' }}</td>
              </tr>
              <tr v-if="publishMode === 'preserve_source'">
                <td>{{ text('继承来源旧标注', 'Inherited from source') }}</td>
                <td class="ann-num">{{ summary.inherited_count }}</td>
                <td class="ann-num">—</td>
                <td class="ann-num">—</td>
                <td class="ann-num">—</td>
              </tr>
              <tr>
                <td><strong>{{ text('合计（输出数据集）', 'Total output') }}</strong></td>
                <td class="ann-num"><strong>{{ summary.sample_count }} {{ text('张', 'images') }}</strong></td>
                <td class="ann-num"><strong>{{ summary.object_count }} {{ text('对象', 'objects') }}</strong></td>
                <td class="ann-num"><strong>{{ summary.splits.train ?? 0 }}</strong></td>
                <td class="ann-num"><strong>{{ summary.splits.val ?? 0 }}</strong></td>
              </tr>
            </tbody>
        </ResourceTable>

        <div class="ann-form-block">
          <span class="ann-field-heading">{{ text('只读类别映射检查', 'Read-only class check') }}</span>
          <ResourceTable embedded class="ann-table-wrap ann-table" :label="text('只读类别映射检查表', 'Read-only class mapping check')">
              <thead>
                <tr>
                  <th style="width: 72px">{{ text('编号', 'ID') }}</th>
                  <th style="width: 72px">{{ text('颜色', 'Color') }}</th>
                  <th>{{ text('类别名称', 'Class') }}</th>
                  <th>{{ text('状态', 'Status') }}</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="cat in job.rules.categories" :key="cat.id">
                  <td class="ann-num">#{{ cat.id }}</td>
                  <td><span class="ann-color-dot" :style="{ background: cat.color }" /></td>
                  <td><strong>{{ cat.name }}</strong></td>
                  <td>
                    <StatusBadge
                      :tone="cat.enabled ? 'success' : 'neutral'"
                      :label="cat.enabled ? text('包含输出', 'Included') : text('已停用', 'Disabled')"
                    />
                  </td>
                </tr>
              </tbody>
          </ResourceTable>
        </div>
      </template>

      <template v-else-if="step === 3">
        <div class="ann-publish-result">
          <TaskProgress
            v-if="publishState !== 'succeeded'"
            :percent="publishProgress"
            :indeterminate="publishProgress === null"
            :label="text('正在生成独立数据集版本…', 'Publishing immutable dataset version…')"
          />
          <div v-if="publishState === 'succeeded'" class="ann-stats-strip">
            <div class="ann-stats-strip__item">
              <strong class="is-ok">{{ text('生成成功', 'Published') }}</strong>
              <span>{{ text('发布状态', 'Status') }}</span>
            </div>
            <div class="ann-stats-strip__item ann-stats-strip__item--wide">
              <strong>{{ publishResult?.dataset_id || targetDataset }}</strong>
              <span>{{ text('目标数据集', 'Dataset') }}</span>
            </div>
            <div class="ann-stats-strip__item">
              <strong>v{{ publishResult?.version_number ?? summary?.next_version_number ?? '—' }}</strong>
              <span>{{ text('版本号', 'Version') }}</span>
            </div>
          </div>
          <div v-if="publishState === 'succeeded' && publishResult?.dataset_version_id" class="annotation-toolbar">
            <Button
              variant="primary"
              @click="router.push({ path: `/datasets/${encodeURIComponent(publishResult.dataset_id || targetDataset)}/versions/${encodeURIComponent(publishResult.dataset_version_id)}`, query: { project_id: job.project_id } })"
            >
              <ExternalLink :size="15" />
              {{ text('查看数据集版本', 'View dataset version') }}
            </Button>
            <Button variant="secondary" @click="router.push(`/annotations/${encodeURIComponent(jobId)}/versions`)">
              {{ text('返回标注版本列表', 'Back to annotation versions') }}
            </Button>
          </div>
        </div>
      </template>

      <WizardFooter>
        <template #start>
          <Button v-if="step === 2" variant="secondary" :disabled="busy" @click="step = 1">
            {{ text('上一步', 'Back') }}
          </Button>
          <Button
            v-if="step === 3 && ['queued', 'running'].includes(publishState)"
            variant="secondary"
            @click="cancelPublish"
          >
            {{ text('取消发布', 'Cancel publish') }}
          </Button>
        </template>
        <Button v-if="step < 3" variant="secondary" :disabled="previewRunning || busy" @click="router.push(`/annotations/${encodeURIComponent(jobId)}/versions`)">
          {{ text('取消', 'Cancel') }}
        </Button>
        <Button
          v-if="step === 1"
          variant="primary"
          :loading="previewRunning"
          :disabled="!selectedVersionId || !targetDataset"
          @click="runChecksAndProceed"
        >
          {{ text('下一步：检查发布范围', 'Next: Run checks') }}
        </Button>
        <Button v-else-if="step === 2" variant="primary" :loading="busy" @click="startPublish">
          {{ text(`生成数据集版本 v${summary?.next_version_number ?? ''}`, 'Publish dataset version') }}
        </Button>
      </WizardFooter>
    </section>

    <ConfirmDialog
      v-if="saveVersionOpen"
      :title="text('保存标注版本', 'Save annotation version')"
      :confirm-label="text('确认保存', 'Save')"
      :cancel-label="text('取消', 'Cancel')"
      confirm-variant="primary"
      :busy="busy"
      @cancel="saveVersionOpen = false"
      @confirm="createQuickVersion"
    >
      <label class="ann-drawer-field">
        <span class="ann-drawer-field__label">{{ text('版本说明', 'Description') }}</span>
        <textarea v-model="saveDescription" maxlength="2000" />
      </label>
    </ConfirmDialog>

    <AnnotationQualityDrawer
      v-if="job"
      :open="qualityOpen"
      :job="job"
      initial-scope="approved"
      @close="qualityOpen = false"
    />
  </section>
</template>

<style scoped>
.ann-publish-page {
  max-width: 1080px;
}
.ann-publish-card {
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
.ann-num {
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
.ann-publish-result {
  display: grid;
  gap: 16px;
}
</style>
