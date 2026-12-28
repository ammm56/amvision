<template>
  <Button size="sm" @click="open = true">{{ zh ? '重新标定' : 'Recalibrate' }}</Button>
  <SideDrawer :open="open" size="compact" :busy="busy" :title="zh ? '重新标定' : 'Recalibrate'"
    :close-label="zh ? '关闭' : 'Close'" @close="open = false">
    <div class="calibration-fields">
      <strong>{{ label }}</strong>
      <p>{{ zh ? '只使用验证集（val）。沿用原权重，生成新版本，已有部署保持不变。'
        : 'Only validation images are used. The new version keeps the original weights. Existing deployments stay unchanged.' }}</p>
      <label v-if="!receipt.pending.value">
        <span>{{ zh ? '标定数据集版本' : 'Calibration dataset version' }}</span>
        <Select v-model="selected" :options="options" :disabled="loading || busy || !options.length"
          :aria-label="zh ? '标定数据集版本' : 'Calibration dataset version'" />
      </label>
      <p v-if="receipt.pending.value" role="status">{{ zh ? '上次提交结果待核对，请先查询任务。' : 'Check the previous submission before starting another task.' }}</p>
      <p v-else-if="loading" role="status">{{ zh ? '正在读取数据集…' : 'Loading datasets…' }}</p>
      <p v-else-if="!options.length && !error" role="status">{{ zh ? '当前项目没有包含验证集的异常检测版本。请先划分验证集并保留正常图。' : 'No validation split is available. Create one with normal samples first.' }}</p>
      <InlineError :message="error" />
    </div>
    <template #footer>
      <Button :disabled="busy" @click="open = false">{{ zh ? '关闭' : 'Close' }}</Button>
      <Button v-if="receipt.pending.value" :loading="busy" @click="check">{{ zh ? '核对提交结果' : 'Check submission' }}</Button>
      <Button v-else variant="primary" :loading="busy" :disabled="!valid || busy" @click="submit">{{ zh ? '开始标定' : 'Start calibration' }}</Button>
    </template>
  </SideDrawer>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'
import Button from '@/shared/ui/components/Button.vue'
import Select from '@/shared/ui/components/Select.vue'
import SideDrawer from '@/shared/ui/components/SideDrawer.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import { listAnomalyVersions } from '../evaluation-dataset-exports'
import { isUncertainModelSubmission, useModelSubmissionReceipt } from '../composables/useModelSubmissionReceipt'
import { recalibrateAnomalyVersion } from '../services/model.service'

const props = defineProps<{ projectId: string; versionId: string; datasetId?: string | null; label: string; principal?: string }>()
const { locale } = useI18n()
const zh = computed(() => locale.value.startsWith('zh'))
const router = useRouter()
const open = ref(false)
const loading = ref(false)
const busy = ref(false)
const selected = ref('')
const error = ref('')
const options = ref<{ value: string; label: string }[]>([])
const valid = computed(() => !loading.value && options.value.some(item => item.value === selected.value))
const receipt = useModelSubmissionReceipt('recalibration', computed(() => props.projectId), ref('anomaly'),
  computed(() => JSON.stringify([props.principal, props.versionId])))

watch([open, () => props.projectId, () => props.versionId], async ([visible, project], _, cleanup) => {
  if (!visible) return
  const request = new AbortController()
  cleanup(() => request.abort())
  selected.value = ''
  error.value = ''
  options.value = []
  loading.value = true
  try {
    const rows = await listAnomalyVersions(project, request.signal)
    if (request.signal.aborted) return
    options.value = rows.filter(row => row.project_id === project && row.task_type === 'anomaly' && row.split_counts.val > 0)
      .map(row => ({ value: row.dataset_version_id, label: `${row.display_name || row.dataset_id} · v${row.version_number} · val ${row.split_counts.val}` }))
    selected.value = options.value.find(row => row.value === props.datasetId)?.value ?? ''
  } catch (e) {
    if (!request.signal.aborted) error.value = String(e)
  } finally {
    if (!request.signal.aborted) loading.value = false
  }
})

async function check() {
  if (busy.value) return
  busy.value = true
  try {
    const id = await receipt.check()
    if (id) {
      await router.push('/models/anomaly/training-tasks/' + encodeURIComponent(id))
      receipt.viewed(id)
      open.value = false
    } else {
      error.value = receipt.pending.value ? (zh.value ? '暂时无法核对，请稍后重试。' : 'Check again later.') : ''
    }
  } finally {
    busy.value = false
  }
}

async function submit() {
  if (busy.value || !valid.value || receipt.pending.value) return
  busy.value = true
  error.value = ''
  const attempt = receipt.start()
  try {
    const task = await recalibrateAnomalyVersion(props.projectId, props.versionId, selected.value, attempt.id)
    await router.push('/models/anomaly/training-tasks/' + encodeURIComponent(task.task_id))
    attempt.clear()
    open.value = false
  } catch (e) {
    if (!isUncertainModelSubmission(e, attempt.id)) attempt.clear()
    error.value = e instanceof Error ? e.message : String(e)
  } finally {
    busy.value = false
  }
}
</script>

<style scoped>
.calibration-fields { display: grid; gap: 16px; overflow-wrap: anywhere; }
.calibration-fields label { display: grid; gap: 8px; min-width: 0; }
.calibration-fields p { margin: 0; color: var(--am-text-muted); }
</style>
