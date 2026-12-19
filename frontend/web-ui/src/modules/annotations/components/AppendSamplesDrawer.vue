<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { Check, Film, Plus, Upload } from '@lucide/vue'
import AnnotationVideoPlayer from './AnnotationVideoPlayer.vue'
import AnnotationFrameResults from './AnnotationFrameResults.vue'
import BatchMemberImage from './BatchMemberImage.vue'
import TaskProgress from '@/modules/tasks/components/TaskProgress.vue'
import { useFeedbackStore } from '@/app/stores/feedback.store'
import { ApiError } from '@/shared/api/error'
import Button from '@/shared/ui/components/Button.vue'
import FilePicker from '@/shared/ui/components/FilePicker.vue'
import SegmentedButtonGroup from '@/shared/ui/components/SegmentedButtonGroup.vue'
import Select from '@/shared/ui/components/Select.vue'
import SideDrawer from '@/shared/ui/components/SideDrawer.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import InlineMessage from '@/shared/ui/feedback/InlineMessage.vue'
import { useAnnotationText } from '../composables/useAnnotationText'
import * as api from '../services/annotation.service'

const props = defineProps<{ open: boolean; job: api.AnnotationJob }>()
const emit = defineEmits<{ close: []; appended: [taskId: string] }>()

const feedback = useFeedbackStore()
const { text } = useAnnotationText()

type AppendMode = 'upload' | 'video'

const appendMode = ref<AppendMode>('upload')
const zipFile = ref<File | null>(null)
const uploadedBatchId = ref('')
const submitting = ref(false)
const error = ref('')
const needsReview = ref(false)
const reviewedJob = ref<api.AnnotationJob | null>(null)
const reviewedTotal = computed(() => Object.values(reviewedJob.value?.counts ?? {}).reduce((total, count) => total + count, 0))

// 视频抽帧配置状态
const videoFile = ref<File | null>(null)
const videoMode = ref<'interval_frames' | 'target_fps'>('interval_frames')
const frameInterval = ref(10)
const targetFps = ref(1)
const startSec = ref('')
const endSec = ref('')
const maxFrames = ref(200)
const dedupEnabled = ref(true)
const dedupThreshold = ref(4)
const imageFormat = ref<'jpg' | 'png'>('jpg')
const videoTaskId = ref('')
const videoProgress = ref<number | null>(null)
const videoBusy = ref(false)
const videoError = ref('')
const videoResult = ref<api.VideoBatchExtractResult | null>(null)
const showOriginalVideo = ref(false)

const step = ref(0)
const editingFrame = ref(false)
const edits = ref<Record<number, api.FrameEdit>>({})
const checkedCount = ref(0)
const checkedImages = ref<api.BatchMember[]>([])
const finalStep = computed(() => appendMode.value === 'video' ? 2 : 1)
const jobTotal = computed(() => Object.values(props.job.counts).reduce((total, count) => total + count, 0))
const stepLabels = computed(() => appendMode.value === 'video' ? [
  text('选择视频', 'Choose video'),
  text('抽帧与整理', 'Extract and review'),
  text('确认追加', 'Confirm append'),
] : [text('选择图片包', 'Choose image archive'), text('确认追加', 'Confirm append')])
const displayStep = computed(() => appendMode.value === 'video' && videoFile.value && step.value === 0 ? 1 : step.value)
const retained = computed(() => appendMode.value === 'upload' ? checkedCount.value : (videoResult.value?.extracted_frames ?? 0) - Object.values(edits.value).filter(e => e.excluded).length)
let submission = new AbortController()
watch(appendMode, () => {
  step.value = 0
  editingFrame.value = false
  error.value = ''
})
watch(videoResult, () => {
  edits.value = {}
  showOriginalVideo.value = false
})

async function advance() {
  if (!canSubmit.value || videoBusy.value) return
  if (appendMode.value === 'upload') {
    const ticket = epoch
    submitting.value = true
    error.value = ''
    try {
      if (!uploadedBatchId.value) {
        const response = await api.uploadImages(props.job.project_id, zipFile.value!)
        if (ticket !== epoch) return
        uploadedBatchId.value = response.image_batch_id
      }
      const page = await api.listBatchMembers(props.job.project_id, uploadedBatchId.value, 0, 6, submission.signal)
      if (ticket !== epoch) return
      checkedCount.value = page.total
      checkedImages.value = page.items
    } catch (cause) { if (ticket === epoch) error.value = (cause as Error).message; return }
    finally { if (ticket === epoch) submitting.value = false }
  }
  step.value++
  if (step.value === finalStep.value) reviewedJob.value = props.job
}
let videoPollTimer: ReturnType<typeof setTimeout> | undefined
let disposed = false
let epoch = 0

function resetState() {
  submission.abort()
  submission = new AbortController()
  step.value = 0
  editingFrame.value = false
  checkedCount.value = 0
  checkedImages.value = []
  epoch++
  clearTimeout(videoPollTimer)
  appendMode.value = 'upload'
  zipFile.value = null
  uploadedBatchId.value = ''
  submitting.value = false
  error.value = ''
  needsReview.value = false
  reviewedJob.value = null
  videoFile.value = null
  videoTaskId.value = ''
  videoProgress.value = null
  videoBusy.value = false
  videoError.value = ''
  videoResult.value = null
}

watch(
  () => props.open,
  isOpen => {
    if (!isOpen) resetState()
  },
)

onBeforeUnmount(() => {
  disposed = true
  submission.abort()
  clearTimeout(videoPollTimer)
})

const canSubmit = computed(() => {
  if (submitting.value || needsReview.value) return false
  if (appendMode.value === 'upload') return !!zipFile.value
  return !!videoResult.value?.image_batch_id && !videoBusy.value && (step.value === 0 || retained.value > 0)
})

function onZipSelected(file: File | null) {
  zipFile.value = file
  uploadedBatchId.value = ''
  checkedCount.value = 0
  checkedImages.value = []
  error.value = ''
}

function onVideoSelected(file: File | null) {
  epoch++
  clearTimeout(videoPollTimer)
  videoFile.value = file
  videoResult.value = null
  videoTaskId.value = ''
  videoProgress.value = null
  videoBusy.value = false
  videoError.value = ''
}

async function startVideoExtraction() {
  if (!videoFile.value || videoBusy.value) return
  const ticket = ++epoch
  clearTimeout(videoPollTimer)
  videoBusy.value = true
  videoError.value = ''
  videoResult.value = null
  videoProgress.value = 0

  const parsedStart = String(startSec.value).trim() ? Number(startSec.value) : null
  const parsedEnd = String(endSec.value).trim() ? Number(endSec.value) : null
  if (parsedStart !== null && (!Number.isFinite(parsedStart) || parsedStart < 0)) {
    videoBusy.value = false
    videoError.value = text('起始时间格式无效', 'Invalid start seconds')
    return
  }
  if (parsedEnd !== null && (!Number.isFinite(parsedEnd) || parsedEnd <= (parsedStart ?? 0))) {
    videoBusy.value = false
    videoError.value = text('结束时间必须大于开始时间', 'End time must be after the start time')
    return
  }

  try {
    const submitted = await api.uploadVideoBatch(props.job.project_id, videoFile.value, {
      mode: videoMode.value,
      frame_interval: Math.max(1, Math.min(10000, Math.round(Number(frameInterval.value) || 10))),
      target_fps: Math.max(0.1, Math.min(60, Number(targetFps.value) || 1)),
      start_sec: parsedStart,
      end_sec: parsedEnd,
      max_frames: Math.max(1, Math.min(2000, Math.round(Number(maxFrames.value) || 200))),
      dedup_enabled: dedupEnabled.value,
      dedup_threshold: Math.max(0.5, Math.min(50, Number(dedupThreshold.value) || 4)),
      image_format: imageFormat.value,
    })
    if (disposed || ticket !== epoch) return
    videoTaskId.value = submitted.task_id

    const poll = async () => {
      if (disposed || ticket !== epoch || !videoTaskId.value) return
      try {
        const op = await api.getVideoBatchOperation(props.job.project_id, submitted.task_id)
        if (disposed || ticket !== epoch) return
        if (typeof op.progress?.percent === 'number') {
          videoProgress.value = op.progress.percent
        }
        if (['queued', 'running', 'paused'].includes(op.state)) {
          videoPollTimer = setTimeout(() => void poll(), 700)
          return
        }
        videoBusy.value = false
        videoTaskId.value = ''
        if (op.state === 'succeeded' && op.result) {
          videoProgress.value = 100
          videoResult.value = op.result
        } else if (op.state === 'cancelled') {
          videoError.value = text('视频抽帧已取消', 'Video extraction cancelled')
        } else {
          videoError.value = op.error || text('视频抽帧失败', 'Video extraction failed')
        }
      } catch (failure) {
        if (disposed || ticket !== epoch) return
        videoBusy.value = false
        videoTaskId.value = ''
        videoError.value = (failure as Error).message
      }
    }
    void poll()
  } catch (failure) {
    if (ticket === epoch) {
      videoBusy.value = false
      videoError.value = (failure as Error).message
    }
  }
}

async function cancelVideoExtraction() {
  if (!videoTaskId.value) return
  try {
    await api.cancelVideoBatchOperation(props.job.project_id, videoTaskId.value)
  } catch (failure) {
    videoError.value = (failure as Error).message
  }
}

let pendingAppend: {signature:string; id:ReturnType<typeof crypto.randomUUID>} | undefined
async function refreshReview() {
  if (submitting.value) return
  const ticket = epoch
  submitting.value = true
  try {
    const current = await api.getJob(props.job.id)
    if (ticket !== epoch || disposed) return
    if (current.state !== 'available') {
      error.value = text('当前作业暂不能追加图片。', 'The job cannot accept new images right now.')
      return
    }
    reviewedJob.value = current
    needsReview.value = false
    error.value = ''
  } catch (failure) {
    if (ticket === epoch && !disposed) error.value = (failure as Error).message
  } finally {
    if (ticket === epoch && !disposed) submitting.value = false
  }
}

async function submitAppend() {
  const ticket = epoch
  const reviewed = reviewedJob.value
  if (!canSubmit.value || !retained.value || !reviewed) return
  submitting.value = true
  error.value = ''
  try {
    let batchId = appendMode.value === 'video' && videoResult.value ? await api.editedFrameBatch(props.job.project_id, videoResult.value.image_batch_id, videoResult.value.extracted_frames, edits.value, submission.signal) : ''
    if (appendMode.value === 'upload') {
      if (!zipFile.value) return
      if (!uploadedBatchId.value) {
        const uploaded = await api.uploadImages(props.job.project_id, zipFile.value)
        uploadedBatchId.value = uploaded.image_batch_id
      }
      batchId = uploadedBatchId.value
    }
    if (!batchId || ticket !== epoch) return
    const signature = JSON.stringify([reviewed.id, reviewed.revision, batchId])
    if (pendingAppend?.signature !== signature) pendingAppend = {signature, id:crypto.randomUUID()}
    const result = await api.appendSamples(reviewed.id, reviewed.revision, batchId, '', pendingAppend.id)
    if (ticket !== epoch) return
    pendingAppend = undefined
    feedback.success(text('图片追加任务已提交', 'Append samples task submitted'))
    emit('appended', result.task_id)
    emit('close')
  } catch (failure) {
    if (ticket === epoch && !disposed) {
      error.value = (failure as Error).message
      if (failure instanceof ApiError && failure.status === 409) needsReview.value = true
    }
  } finally {
    if (ticket === epoch && !disposed) submitting.value = false
  }
}
</script>

<template>
  <SideDrawer
    :open="open"
    :title="text('追加样本图片', 'Append Samples')"
    :close-label="text('关闭', 'Close')"
    size="compact"
    panel-class="ann-append-drawer"
    plain
    :busy="submitting || videoBusy"
    @close="emit('close')"
  >
    <div class="ann-drawer-form">
      <div v-if="!editingFrame" class="ann-append-context">
        <span>{{ text('目标作业', 'Target job') }} <strong :title="job.name">{{ job.name }}</strong></span>
        <span>{{ text('现有样本', 'Existing samples') }} <strong>{{ jobTotal }} {{ text('张', 'images') }}</strong></span>
      </div>
      <SegmentedButtonGroup
        v-if="step === 0 && !editingFrame"
        :disabled="submitting || videoBusy"
        v-model="appendMode"
        :label="text('追加样本方式', 'Append mode')"
        :options="[
          { value: 'upload', label: text('ZIP 图片包', 'ZIP Image Batch') },
          { value: 'video', label: text('视频自动抽帧', 'Extract Video Frames') },
        ]"
      />
      <ol v-if="!editingFrame" class="ann-append-steps" :aria-label="text('追加步骤', 'Append steps')">
        <li v-for="(label, index) in stepLabels" :key="label" :aria-current="index === displayStep ? 'step' : undefined" :class="{ 'is-current': index === displayStep, 'is-complete': index < displayStep }">
          <span class="ann-append-steps__count" aria-hidden="true"><Check v-if="index < displayStep" :size="12" /><template v-else>{{ index + 1 }}</template></span>
          <span>{{ label }}</span>
        </li>
      </ol>

      <InlineMessage v-if="needsReview" tone="warning" :message="error">
        <template #actions><Button size="sm" :loading="submitting" @click="refreshReview">{{ text('刷新并重新核对', 'Refresh and review again') }}</Button></template>
      </InlineMessage>
      <InlineError v-else-if="error" :message="error" />

      <template v-if="step === 0 && appendMode === 'upload'">
        <div class="ann-drawer-field">
          <span class="ann-drawer-field__label">{{ text('选择包含待标注图片的 ZIP 压缩包', 'Select a ZIP archive of images') }}</span>
          <FilePicker
            :model-value="zipFile"
            :label="text('选择 ZIP 文件', 'Choose ZIP')"
            :description="text('支持 jpg / png / webp / bmp 格式图片压缩包', 'Supports jpg / png / webp / bmp archives')"
            accept=".zip,application/zip"
            :button-label="text('选择 ZIP 文件', 'Choose ZIP')"
            :empty-label="text('未选择文件', 'No file chosen')"
            :disabled="submitting"
            @update:model-value="onZipSelected(Array.isArray($event) ? ($event[0] ?? null) : $event)"
          />
        </div>
        <p class="annotation-muted" style="margin: 0">
          {{
            text(
              '系统会自动对图片建立内容摘要并追加到当前作业队列末尾，不会覆盖已有样本标注。',
              'Images are deduplicated by digest validation and appended without overwriting existing labels.',
            )
          }}
        </p>
      </template>

      <template v-else-if="step === 0 && appendMode === 'video'">
        <div class="ann-drawer-field">
          <span class="ann-drawer-field__label">{{ text('上传视频文件', 'Select video file') }}</span>
          <FilePicker
            :model-value="videoFile"
            :label="text('选择视频', 'Choose video')"
            :description="text('支持 MP4 / AVI / MOV / MKV / WEBM', 'Supports MP4 / AVI / MOV / MKV / WEBM')"
            accept=".mp4,.avi,.mov,.mkv,.webm,video/*"
            :button-label="text('选择视频', 'Choose video')"
            :empty-label="text('未选择视频', 'No video chosen')"
            :disabled="videoBusy || submitting"
            @update:model-value="onVideoSelected(Array.isArray($event) ? ($event[0] ?? null) : $event)"
          />
        </div>
        <AnnotationVideoPlayer v-if="videoFile" class="ann-append-video-preview" :file="videoFile" />
        <div v-if="videoFile" class="ann-append-grid">
          <label class="ann-drawer-field">
            <span class="ann-drawer-field__label">{{ text('抽帧方式', 'Sampling mode') }}</span>
            <Select
              v-model="videoMode"
              floating
              :disabled="videoBusy"
              :options="[
                { value: 'interval_frames', label: text('按帧间隔抽取', 'Frame interval') },
                { value: 'target_fps', label: text('按目标帧率 (FPS)', 'Target FPS') },
              ]"
            />
          </label>
          <label v-if="videoMode === 'interval_frames'" class="ann-drawer-field">
            <span class="ann-drawer-field__label">{{ text('每隔多少帧取 1 张', 'Frame interval') }}</span>
            <input v-model.number="frameInterval" type="number" min="1" max="10000" :disabled="videoBusy" />
          </label>
          <label v-else class="ann-drawer-field">
            <span class="ann-drawer-field__label">{{ text('每秒抽取帧数 (FPS)', 'Target FPS') }}</span>
            <input v-model.number="targetFps" type="number" min="0.1" max="60" step="0.5" :disabled="videoBusy" />
          </label>

          <label class="ann-drawer-field">
            <span class="ann-drawer-field__label">{{ text('开始时间（秒，可选）', 'Start sec (optional)') }}</span>
            <input v-model="startSec" type="number" min="0" step="0.5" :disabled="videoBusy" />
          </label>
          <label class="ann-drawer-field">
            <span class="ann-drawer-field__label">{{ text('结束时间（秒，可选）', 'End sec (optional)') }}</span>
            <input v-model="endSec" type="number" min="0" step="0.5" :disabled="videoBusy" />
          </label>
          <label class="ann-drawer-field">
            <span class="ann-drawer-field__label">{{ text('最多保留帧数', 'Max frames') }}</span>
            <input v-model.number="maxFrames" type="number" min="1" max="2000" :disabled="videoBusy" />
          </label>
          <label class="ann-drawer-field">
            <span class="ann-drawer-field__label">{{ text('输出图片格式', 'Image format') }}</span>
            <Select
              v-model="imageFormat"
              floating
              :disabled="videoBusy"
              :options="[
                { value: 'jpg', label: 'JPG' },
                { value: 'png', label: 'PNG' },
              ]"
            />
          </label>
        </div>

        <label v-if="videoFile" class="ann-check-row">
          <input v-model="dedupEnabled" type="checkbox" :disabled="videoBusy" />
          <span>{{ text('自动剔除相似连续帧', 'Deduplicate similar frames') }}</span>
        </label>
        <label v-if="videoFile && dedupEnabled" class="ann-drawer-field">
          <span class="ann-drawer-field__label">{{ text('去重灵敏度阈值', 'Diff threshold') }}</span>
          <input v-model.number="dedupThreshold" type="number" min="0.5" max="50" step="0.5" :disabled="videoBusy" />
        </label>

        <div v-if="videoResult || (videoBusy && videoTaskId)" class="ann-row-actions">
          <Button
            v-if="videoResult"
            variant="secondary"
            :disabled="!videoFile || videoBusy || submitting"
            @click="void startVideoExtraction()"
          >
            <Film :size="15" />
            {{ text('重新抽帧', 'Extract again') }}
          </Button>
          <Button v-if="videoBusy && videoTaskId" variant="ghost" @click="void cancelVideoExtraction()">
            {{ text('取消抽帧', 'Cancel') }}
          </Button>
        </div>

        <TaskProgress v-if="videoBusy" :percent="videoProgress" />
        <InlineError v-if="videoError" :message="videoError" />
        <InlineMessage v-if="videoResult" tone="success">
          {{
            text(
              `已抽取 ${videoResult.extracted_frames} 帧（跳过相似 ${videoResult.skipped_duplicates} 帧）。`,
              `Extracted ${videoResult.extracted_frames} frames (${videoResult.skipped_duplicates} duplicates skipped).`,
            )
          }}
        </InlineMessage>
      </template>
      <div v-if="step === 1 && appendMode === 'video' && videoResult && !editingFrame" class="ann-append-batch">
        <strong :title="videoResult.file_name">{{ videoResult.file_name }}</strong>
        <p>{{ text(`扫描 ${videoResult.scanned_frames} 帧 · 跳过相似帧 ${videoResult.skipped_duplicates} 张 · 抽取 ${videoResult.extracted_frames} 张`, `Scanned ${videoResult.scanned_frames} frames · skipped ${videoResult.skipped_duplicates} duplicates · extracted ${videoResult.extracted_frames} images`) }}</p>
        <div class="ann-row-actions">
          <Button size="sm" variant="secondary" @click="showOriginalVideo = !showOriginalVideo">
            {{ showOriginalVideo ? text('收起源视频', 'Hide source video') : text('预览源视频', 'Preview source video') }}
          </Button>
          <Button size="sm" variant="secondary" @click="step = 0">{{ text('调整参数并重新抽帧', 'Adjust parameters and extract again') }}</Button>
        </div>
      </div>
      <AnnotationVideoPlayer v-if="step === 1 && showOriginalVideo && !editingFrame" :file="videoFile" />
      <AnnotationFrameResults
        v-if="open && appendMode === 'video' && videoResult" v-show="step === 1" v-model="edits"
        :project="job.project_id" :batch="videoResult.image_batch_id" :count="videoResult.extracted_frames"
        @editing="editingFrame = $event"
      />
      <div v-if="step === finalStep" class="ann-drawer-field">
        <strong>{{ job.name }}</strong><span>{{ appendMode === 'upload' ? zipFile?.name : videoFile?.name }}</span>
        <span v-if="appendMode === 'video' && videoResult">{{ videoResult.file_name }} · {{ videoResult.extracted_frames }} {{ text('张原始抽帧图片', 'original frames') }}</span>
        <span>{{ needsReview ? text('上次读取', 'Previously loaded') : text('当前作业', 'Current job') }} {{ reviewedTotal }} {{ text('张', 'images') }}</span>
        <span>{{ text('本次追加','Add to this job') }} {{ retained }} {{ text('张','images') }}</span>
        <span v-if="!needsReview">{{ text('追加后预计', 'Expected total') }} {{ reviewedTotal + retained }} {{ text('张', 'images') }}</span>
        <Button v-if="appendMode === 'video'" size="sm" class="ann-append-review-link" :disabled="submitting" @click="step = 1">{{ text('查看本次图片', 'View images to append') }}</Button>
        <ul v-if="appendMode === 'upload' && checkedImages.length" class="ann-append-zip-images" :aria-label="text('图片包预览', 'Archive preview')">
          <li v-for="image in checkedImages" :key="image.id">
            <div><BatchMemberImage :project="job.project_id" :batch="uploadedBatchId" :member="image.id" :alt="image.file_name" thumbnail /></div>
            <span :title="image.file_name">{{ image.file_name }}</span>
          </li>
        </ul>
      </div>
    </div>

    <template v-if="!editingFrame" #footer>
      <Button variant="secondary" :disabled="submitting" @click="emit('close')">
        {{ text('取消', 'Cancel') }}
      </Button>
      <Button v-if="step" variant="secondary" :disabled="submitting || videoBusy" @click="step--">{{ text('上一步','Back') }}</Button>
      <Button v-if="step === 0 && appendMode === 'video' && !videoResult" variant="primary" :disabled="!videoFile || submitting" :loading="videoBusy" @click="void startVideoExtraction()">
        <Film v-if="!videoBusy" :size="15" />{{ videoBusy ? text('正在抽帧…', 'Extracting…') : text('开始抽取帧图片', 'Extract frames') }}
      </Button>
      <Button v-else-if="step < finalStep" variant="primary" :disabled="!canSubmit || videoBusy" @click="advance">{{ text('下一步','Next') }}</Button>
      <Button v-else variant="primary" :disabled="!canSubmit || !retained" @click="void submitAppend()">
        <Upload v-if="appendMode === 'upload'" :size="15" />
        <Plus v-else :size="15" />
        {{ submitting ? text('追加中…', 'Appending…') : text('确认追加到作业', 'Append to Job') }}
      </Button>
    </template>
  </SideDrawer>
</template>

<style scoped>
.ann-append-context {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 4px 16px;
  min-width: 0;
  color: var(--am-text-muted);
  font-size: 13px;
}
.ann-append-context > span { min-width: 0; overflow-wrap: anywhere; }
.ann-append-context strong { color: var(--am-text); }
.ann-append-steps {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  padding: 0;
  margin: 0;
  list-style: none;
  font-size: 12px;
  color: var(--am-text-muted);
}
.ann-append-steps li { display: flex; align-items: center; gap: 5px; min-width: 0; }
.ann-append-steps li:not(:last-child) { flex: 1 1 auto; }
.ann-append-steps li:not(:last-child)::after { content: ''; flex: 1; min-width: 5px; margin-inline: 3px; border-top: 1px solid var(--am-border); }
.ann-append-steps__count { display: grid; place-items: center; width: 21px; height: 21px; flex: 0 0 21px; border: 1px solid var(--am-border); border-radius: 50%; }
.ann-append-steps .is-current { color: var(--am-text-strong); font-weight: 600; }
.ann-append-steps .is-current .ann-append-steps__count { color: var(--am-brand-on-primary); background: var(--am-brand-primary); border-color: var(--am-brand-primary); }
.ann-append-steps .is-complete .ann-append-steps__count { color: var(--am-brand-primary); border-color: var(--am-brand-primary); }
.ann-append-batch { display: grid; gap: 6px; padding-bottom: 10px; border-bottom: 1px solid var(--am-border); }
.ann-append-batch strong { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ann-append-batch p { margin: 0; font-size: 12px; color: var(--am-text-muted); }
.ann-append-review-link { justify-self: start; }
.ann-append-zip-images { padding: 0; margin: 6px 0 0; overflow: hidden; list-style: none; border: 1px solid var(--am-border); border-radius: var(--am-radius-md); }
.ann-append-zip-images li { display: flex; align-items: center; gap: 10px; padding: 6px 9px; min-width: 0; }
.ann-append-zip-images li + li { border-top: 1px solid var(--am-border); }
.ann-append-zip-images li > div { display: grid; place-items: center; width: 84px; height: 42px; flex: 0 0 84px; border-radius: 4px; background: var(--am-surface-muted); overflow: hidden; }
.ann-append-zip-images img { width: 100%; height: 42px; object-fit: contain; }
.ann-append-zip-images li > span { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ann-drawer-form .ann-append-video-preview { max-height: clamp(160px, 31vh, 260px); }
.ann-drawer-form input[type='number'] {
  min-width: 0;
  width: 100%;
  min-height: 34px;
  padding: 5px 8px;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-sm);
  background: var(--am-surface);
  color: var(--am-text);
  font: inherit;
}
.ann-append-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}
.ann-check-row {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  color: var(--am-text);
  cursor: pointer;
}
</style>
