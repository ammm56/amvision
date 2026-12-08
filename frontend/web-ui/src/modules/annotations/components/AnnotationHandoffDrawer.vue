<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { Download, FileUp, PackageCheck, RefreshCw } from '@lucide/vue'
import { useFeedbackStore } from '@/app/stores/feedback.store'
import { formatSystemDateTime } from '@/shared/formatters/date-time'
import Button from '@/shared/ui/components/Button.vue'
import ConfirmDialog from '@/shared/ui/components/ConfirmDialog.vue'
import Select from '@/shared/ui/components/Select.vue'
import ResourceTable from '@/shared/ui/data-display/ResourceTable.vue'
import StatusBadge from '@/shared/ui/data-display/StatusBadge.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import * as api from '../services/annotation.service'
import { useAnnotationText } from '../composables/useAnnotationText'

const props = defineProps<{
  job: api.AnnotationJob
  selectedSampleIds: string[]
}>()

const emit = defineEmits<{
  close: []
  applied: []
}>()

const feedback = useFeedbackStore()
const { text } = useAnnotationText()

const versions = ref<api.AnnotationVersion[]>([])
const handoffs = ref<api.AnnotationHandoffItem[]>([])
const selectedVersionId = ref('')
const onlySelected = ref(false)
const loading = ref(false)
const exporting = ref(false)
const activeTaskId = ref('')
const error = ref('')

const activeHandoffId = ref('')
const preview = ref<api.HandoffPreviewResponse | null>(null)
const selectedApplyIds = ref<string[]>([])
const previewBusy = ref(false)
const applyBusy = ref(false)
const fileInput = ref<HTMLInputElement | null>(null)

let pollTimer: ReturnType<typeof setTimeout> | undefined
let disposed = false

watch(
  () => props.selectedSampleIds.length,
  count => {
    onlySelected.value = count > 0
  },
  { immediate: true },
)

const versionOptions = computed(() =>
  versions.value.map(v => ({
    value: v.id,
    label: `v${v.number}${v.description ? ` · ${v.description}` : ''}`,
  })),
)

const readyRows = computed(() => (preview.value?.rows ?? []).filter(r => r.state === 'ready'))
const handoffMeta = computed(() => {
  if (props.job.task_type === 'obb') {
    return {
      title: text('外部 YOLO-OBB 标注交接', 'External YOLO-OBB Handoff'),
      exportHeading: text('导出离线交接包 (YOLO-OBB ZIP)', 'Export YOLO-OBB Handoff Package'),
      exportBtn: text('生成 YOLO-OBB 交接包', 'Export YOLO-OBB ZIP'),
      uploadBtn: text('导入回传 ZIP', 'Upload ZIP'),
      accept: '.zip,application/zip',
      exportDone: text('YOLO-OBB 交接包已导出，可下载并离线处理', 'YOLO-OBB handoff package exported'),
    }
  }
  if (props.job.task_type === 'semantic-segmentation') {
    return {
      title: text('外部语义掩膜交接', 'External Semantic Mask Handoff'),
      exportHeading: text('导出离线交接包 (索引 PNG ZIP)', 'Export Semantic Mask Handoff Package'),
      exportBtn: text('生成语义掩膜交接包', 'Export Mask ZIP'),
      uploadBtn: text('导入回传 ZIP', 'Upload ZIP'),
      accept: '.zip,application/zip',
      exportDone: text('语义掩膜交接包已导出，可下载并离线处理', 'Semantic mask handoff package exported'),
    }
  }
  return {
    title: text('外部 COCO 标注交接', 'External COCO Handoff'),
    exportHeading: text('导出离线交接包 (COCO ZIP)', 'Export COCO Handoff Package'),
    exportBtn: text('生成 COCO 交接包', 'Export COCO ZIP'),
    uploadBtn: text('导入回传 JSON', 'Upload JSON'),
    accept: '.json,application/json',
    exportDone: text('COCO 交接包已导出，可下载并离线处理', 'COCO handoff package exported'),
  }
})
const previewCounts = computed(() => {
  const counts = { ready: 0, unchanged: 0, conflict: 0, invalid: 0, missing: 0 }
  for (const row of preview.value?.rows ?? []) {
    counts[row.state] += 1
  }
  return counts
})

async function refresh() {
  loading.value = true
  error.value = ''
  try {
    const [verRes, handoffRes] = await Promise.all([
      api.listVersions(props.job.id, { offset: 0, limit: 50 }),
      api.listHandoffs(props.job.id, 0, 20),
    ])
    versions.value = verRes.items
    handoffs.value = handoffRes.items
    if (!selectedVersionId.value && verRes.items[0]) {
      selectedVersionId.value = verRes.items[0].id
    }
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    loading.value = false
  }
}

async function startExport() {
  if (!selectedVersionId.value || exporting.value) return
  exporting.value = true
  error.value = ''
  try {
    const scope = onlySelected.value ? props.selectedSampleIds : []
    const res = await api.exportHandoff(props.job.id, props.job.revision, selectedVersionId.value, scope)
    activeTaskId.value = res.task_id
    const poll = async () => {
      if (disposed || !activeTaskId.value) return
      try {
        const op = await api.getOperation(props.job.id, res.task_id)
        if (['queued', 'running', 'paused'].includes(op.state)) {
          pollTimer = setTimeout(() => void poll(), 800)
          return
        }
        activeTaskId.value = ''
        exporting.value = false
        if (op.state === 'succeeded') {
          feedback.success(handoffMeta.value.exportDone)
          await refresh()
        } else {
          error.value = op.error || text('导出交接包未成功完成', 'Handoff export did not finish')
        }
      } catch (e) {
        exporting.value = false
        activeTaskId.value = ''
        error.value = (e as Error).message
      }
    }
    void poll()
  } catch (e) {
    exporting.value = false
    error.value = (e as Error).message
  }
}

async function downloadZip(item: api.AnnotationHandoffItem) {
  error.value = ''
  try {
    const blob = await api.downloadHandoffZip(props.job.id, item.handoff_id)
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = `${props.job.name}-v${item.version_number}-handoff.zip`
    link.click()
    URL.revokeObjectURL(url)
  } catch (e) {
    error.value = (e as Error).message
  }
}

function triggerUpload(handoffId: string) {
  activeHandoffId.value = handoffId
  if (fileInput.value) {
    fileInput.value.value = ''
    fileInput.value.click()
  }
}

async function handleFileChange(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  if (!file || !activeHandoffId.value) return
  previewBusy.value = true
  error.value = ''
  try {
    const res = await api.previewHandoffReturn(props.job.id, activeHandoffId.value, file)
    preview.value = res
    selectedApplyIds.value = res.rows.filter(r => r.state === 'ready').map(r => r.sample_id)
  } catch (e) {
    error.value = (e as Error).message
    preview.value = null
  } finally {
    previewBusy.value = false
  }
}

function toggleApplySample(sampleId: string) {
  if (selectedApplyIds.value.includes(sampleId)) {
    selectedApplyIds.value = selectedApplyIds.value.filter(id => id !== sampleId)
  } else {
    selectedApplyIds.value = [...selectedApplyIds.value, sampleId]
  }
}

async function applyPreview() {
  if (!preview.value || !activeHandoffId.value || !selectedApplyIds.value.length || applyBusy.value) return
  applyBusy.value = true
  error.value = ''
  try {
    const res = await api.applyHandoffReturn(
      props.job.id,
      activeHandoffId.value,
      preview.value.preview_id,
      preview.value.expected_revision,
      selectedApplyIds.value,
    )
    feedback.success(text(`已将 ${res.applied} 个回传样本写入草稿`, `Applied ${res.applied} returned sample(s) to draft`))
    preview.value = null
    selectedApplyIds.value = []
    emit('applied')
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    applyBusy.value = false
  }
}

function rowStateLabel(state: api.HandoffPreviewRow['state']) {
  if (state === 'ready') return text('可应用', 'Ready')
  if (state === 'unchanged') return text('无变更', 'Unchanged')
  if (state === 'conflict') return text('修订冲突', 'Conflict')
  if (state === 'invalid') return text('校验失败', 'Invalid')
  return text('文件缺失', 'Missing')
}

onBeforeUnmount(() => {
  disposed = true
  clearTimeout(pollTimer)
})

void refresh()
</script>

<template>
  <ConfirmDialog
    :title="handoffMeta.title"
    :cancel-label="text('关闭', 'Close')"
    :confirm-label="text('完成', 'Done')"
    confirm-variant="primary"
    size="wide"
    @cancel="emit('close')"
    @confirm="emit('close')"
  >
    <div class="ann-handoff-body">
      <InlineError v-if="error" :message="error" />

      <input
        ref="fileInput"
        type="file"
        :accept="handoffMeta.accept"
        hidden
        @change="handleFileChange"
      />

      <!-- 导出新交接包 -->
      <section class="ann-handoff-section">
        <div class="ann-panel-heading">
          <strong>{{ handoffMeta.exportHeading }}</strong>
          <Button size="sm" variant="ghost" :disabled="loading" @click="refresh">
            <RefreshCw :size="13" />
            {{ text('刷新', 'Refresh') }}
          </Button>
        </div>

        <p v-if="!versions.length && !loading" class="annotation-muted">
          {{ text('请先点击右上角「保存标注版本」，冻结基线版本后再导出外部交接包。', 'Save an annotation version first to freeze a baseline before exporting a handoff package.') }}
        </p>

        <div v-else class="ann-handoff-export-row">
          <Select
            v-model="selectedVersionId"
            floating
            :disabled="exporting"
            :aria-label="text('选择交接版本', 'Handoff version')"
            :options="versionOptions"
          />
          <label v-if="selectedSampleIds.length" class="ann-check-inline">
            <input v-model="onlySelected" type="checkbox" :disabled="exporting" />
            <span>{{ text(`仅所选 ${selectedSampleIds.length} 张样本`, `Selected only (${selectedSampleIds.length})`) }}</span>
          </label>
          <Button
            size="sm"
            variant="primary"
            :disabled="!selectedVersionId || exporting"
            :loading="exporting"
            @click="startExport"
          >
            <PackageCheck :size="14" />
            {{ handoffMeta.exportBtn }}
          </Button>
        </div>
      </section>

      <!-- 已导出交接包历史与回传上传 -->
      <section class="ann-handoff-section">
        <strong>{{ text('交接历史与回传校验', 'Handoff History & Return') }}</strong>
        <p v-if="!handoffs.length && !loading" class="annotation-muted">
          {{ text('暂无已导出的外部交接包记录。', 'No exported handoff packages yet.') }}
        </p>
        <ResourceTable v-else class="ann-table-wrap ann-table" :label="text('交接历史列表', 'Handoff history table')">
            <colgroup>
              <col style="width: 64px" />
              <col style="width: 72px" />
              <col />
              <col style="width: 236px" />
            </colgroup>
            <thead>
              <tr>
                <th>{{ text('版本', 'Version') }}</th>
                <th>{{ text('样本数', 'Samples') }}</th>
                <th>{{ text('导出时间', 'Created') }}</th>
                <th>{{ text('操作', 'Actions') }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="item in handoffs" :key="item.handoff_id">
                <td><span class="annotation-badge">v{{ item.version_number }}</span></td>
                <td class="ann-num">{{ item.sample_count }}</td>
                <td class="ann-ellipsis">{{ formatSystemDateTime(item.created_at, 'minutes') }}</td>
                <td class="ann-actions-cell">
                  <div class="ann-row-actions">
                    <Button size="sm" variant="ghost" @click="downloadZip(item)">
                      <Download :size="13" />
                      {{ text('下载 ZIP', 'Download') }}
                    </Button>
                    <Button size="sm" variant="secondary" :disabled="previewBusy" @click="triggerUpload(item.handoff_id)">
                      <FileUp :size="13" />
                      {{ handoffMeta.uploadBtn }}
                    </Button>
                  </div>
                </td>
              </tr>
            </tbody>
        </ResourceTable>
      </section>

      <!-- 差异预览与草稿 CAS 应用 -->
      <section v-if="preview" class="ann-handoff-section ann-handoff-preview">
        <div class="ann-panel-heading">
          <strong>{{ text('回传差异预览', 'Return Diff Preview') }}</strong>
          <div class="ann-row-actions">
            <StatusBadge tone="success" :label="text(`可应用 ${previewCounts.ready}`, `Ready ${previewCounts.ready}`)" />
            <StatusBadge v-if="previewCounts.unchanged" tone="neutral" :label="text(`无变更 ${previewCounts.unchanged}`, `Unchanged ${previewCounts.unchanged}`)" />
            <StatusBadge v-if="previewCounts.conflict" tone="warning" :label="text(`冲突 ${previewCounts.conflict}`, `Conflict ${previewCounts.conflict}`)" />
            <StatusBadge
              v-if="previewCounts.invalid || previewCounts.missing"
              tone="danger"
              :label="text(`异常 ${previewCounts.invalid + previewCounts.missing}`, `Invalid ${previewCounts.invalid + previewCounts.missing}`)"
            />
          </div>
        </div>

        <ResourceTable embedded class="ann-table-wrap ann-table" style="max-height: 240px" :label="text('回传差异列表', 'Return diff table')">
            <colgroup>
              <col style="width: 38px" />
              <col />
              <col style="width: 88px" />
              <col style="width: 150px" />
            </colgroup>
            <thead>
              <tr>
                <th>{{ text('选', 'Sel') }}</th>
                <th>{{ text('样本文件名', 'File') }}</th>
                <th>{{ text('状态', 'Status') }}</th>
                <th>{{ text('变更摘要', 'Diff') }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="row in preview.rows" :key="row.sample_id">
                <td>
                  <input
                    v-if="row.state === 'ready'"
                    type="checkbox"
                    :checked="selectedApplyIds.includes(row.sample_id)"
                    :aria-label="text(`应用样本 ${row.file_name}`, `Apply sample ${row.file_name}`)"
                    @change="toggleApplySample(row.sample_id)"
                  />
                </td>
                <td class="ann-ellipsis" :title="row.file_name">{{ row.file_name }}</td>
                <td>{{ rowStateLabel(row.state) }}</td>
                <td class="annotation-muted ann-ellipsis">
                  <template v-if="row.state === 'ready'">
                    <template v-if="typeof row.changed_pixels === 'number'">
                      {{ row.changed_pixels.toLocaleString() }} px ({{ ((row.changed_ratio ?? 0) * 100).toFixed(2) }}%)
                    </template>
                    <template v-else>
                      +{{ row.added ?? 0 }} / -{{ row.removed ?? 0 }} / ~{{ row.modified ?? 0 }}
                    </template>
                  </template>
                  <template v-else>{{ row.reason || '—' }}</template>
                </td>
              </tr>
            </tbody>
        </ResourceTable>

        <div class="ann-row-actions" style="justify-content: flex-end">
          <Button size="sm" variant="ghost" @click="preview = null; selectedApplyIds = []">
            {{ text('取消预览', 'Cancel') }}
          </Button>
          <Button
            size="sm"
            variant="primary"
            :disabled="!selectedApplyIds.length || applyBusy"
            :loading="applyBusy"
            @click="applyPreview"
          >
            {{ text(`应用所选回传 (${selectedApplyIds.length}/${readyRows.length})`, `Apply selected (${selectedApplyIds.length})`) }}
          </Button>
        </div>
      </section>
    </div>
  </ConfirmDialog>
</template>

<style scoped>
.ann-handoff-body {
  display: grid;
  gap: 16px;
}
.ann-handoff-section {
  display: grid;
  gap: 10px;
  padding: 12px;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-sm);
  background: var(--am-surface-soft);
}
.ann-handoff-export-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}
.ann-handoff-export-row :deep(.ui-select) {
  min-width: 240px;
}
.ann-check-inline {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
}
.ann-handoff-preview {
  border-color: var(--am-brand-primary);
}
.ann-actions-cell .ann-row-actions {
  flex-wrap: wrap;
}
</style>
