<script setup lang="ts">
import { computed, ref, useId, watch } from 'vue'
import { useElementSize } from '@vueuse/core'
import { ArrowLeft, Crop, Eye, RotateCcw, RotateCw } from '@lucide/vue'
import Button from '@/shared/ui/components/Button.vue'
import InlineMessage from '@/shared/ui/feedback/InlineMessage.vue'
import { batchImage, type BatchMember, type FrameEdit } from '../services/annotation.service'
import { useAnnotationText } from '../composables/useAnnotationText'

type CropRect = NonNullable<FrameEdit['crop']>
type Point = [number, number]
type Edge = -1 | 0 | 1
type Drag = {
  pointer: number
  start: Point
  before: CropRect
  mode: 'draw' | 'move' | 'resize'
  edge: [Edge, Edge]
}

const props = defineProps<{
  project: string
  batch: string
  member: BatchMember
  edit?: FrameEdit
  previewOnly?: boolean
}>()
const emit = defineEmits<{ save: [edit: FrameEdit]; cancel: [] }>()
const { text } = useAnnotationText()
const clipId = useId()
const heading = ref<HTMLElement>()
const stage = ref<HTMLElement>()
const overlay = ref<SVGSVGElement>()
const stageSize = useElementSize(stage)
const source = ref('')
const failed = ref(false)
const retry = ref(0)
const dimensions = ref<Point>([0, 0])
const crop = ref<CropRect>([0, 0, 0, 0])
const rotation = ref(0)
const mode = ref<'crop' | 'preview'>(props.previewOnly ? 'preview' : 'crop')
const initialEdges: [Edge, Edge][] = [[-1, -1], [0, -1], [1, -1], [-1, 0], [1, 0], [-1, 1], [0, 1], [1, 1]]
let drag: Drag | undefined

const loaded = computed(() => dimensions.value.every(size => size > 0))
const fullCrop = computed<CropRect>(() => [0, 0, ...dimensions.value])
const valid = computed(() => {
  const [x, y, width, height] = crop.value
  return loaded.value && crop.value.every(Number.isInteger) && x >= 0 && y >= 0 && width > 0 && height > 0 &&
    x + width <= dimensions.value[0] && y + height <= dimensions.value[1]
})
const isFullCrop = computed(() => crop.value.every((value, i) => value === fullCrop.value[i]))
const handleRadius = computed(() => {
  const inset = 16
  const dilation = Math.max(
    dimensions.value[0] / Math.max(stageSize.width.value - inset, 1),
    dimensions.value[1] / Math.max(stageSize.height.value - inset, 1),
  )
  return Math.min(5 * dilation, Math.min(...dimensions.value) / 8)
})
const handles = computed(() => {
  const [x, y, width, height] = crop.value
  return initialEdges.map(edge => ({
    edge,
    x: x + width * (edge[0] + 1) / 2,
    y: y + height * (edge[1] + 1) / 2,
    cursor: edge[0] && edge[1] ? (edge[0] === edge[1] ? 'nwse-resize' : 'nesw-resize') : edge[0] ? 'ew-resize' : 'ns-resize',
  }))
})
const maskPath = computed(() => {
  const [width, height] = dimensions.value
  const [x, y, cropWidth, cropHeight] = crop.value
  return 'M0 0H' + width + 'V' + height + 'H0Z M' + x + ' ' + y + 'h' + cropWidth + 'v' + cropHeight + 'h' + -cropWidth + 'Z'
})
const cropViewBox = computed(() => '0 0 ' + dimensions.value.join(' '))
const previewSize = computed<Point>(() => {
  const [, , width, height] = crop.value
  return rotation.value % 180 ? [height, width] : [width, height]
})
const previewMatrix = computed(() => {
  // 平移到裁剪区原点后，再按后端的顺时针方向旋转。
  const [x, y, width, height] = crop.value
  const shifts: Record<number, Point> = { 0: [0, 0], 90: [height, 0], 180: [width, height], 270: [0, width] }
  const [dx, dy] = shifts[rotation.value]
  return 'translate(' + dx + ' ' + dy + ') rotate(' + rotation.value + ') translate(' + -x + ' ' + -y + ')'
})

watch(() => [props.project, props.batch, props.member.id, retry.value], async (_, __, cleanup) => {
  const controller = new AbortController()
  let url = ''
  cleanup(() => {
    controller.abort()
    if (url) URL.revokeObjectURL(url)
  })
  source.value = ''
  dimensions.value = [0, 0]
  failed.value = false
  try {
    const blob = await batchImage(props.project, props.batch, props.member.id, false, controller.signal)
    if (!controller.signal.aborted) source.value = url = URL.createObjectURL(blob)
  } catch {
    if (!controller.signal.aborted) failed.value = true
  }
}, { immediate: true })

function imageLoaded(event: Event) {
  const image = event.currentTarget as HTMLImageElement
  dimensions.value = [image.naturalWidth, image.naturalHeight]
  crop.value = [...(props.edit?.crop ?? fullCrop.value)]
  rotation.value = props.edit?.rotation ?? 0
}

function rotate(delta: number) {
  rotation.value = (rotation.value + delta + 360) % 360
  mode.value = 'preview'
}

function reset() {
  crop.value = [...fullCrop.value]
  rotation.value = 0
  mode.value = 'crop'
}

function save() {
  if (!valid.value) return
  const edit: FrameEdit = {}
  if (!isFullCrop.value) edit.crop = [...crop.value]
  if (rotation.value) edit.rotation = rotation.value
  emit('save', edit)
}

function setCoordinate(index: number, event: Event) {
  crop.value[index] = (event.currentTarget as HTMLInputElement).valueAsNumber
}

const clamp = (value: number, min: number, max: number) => Math.min(Math.max(value, min), max)

function sourcePoint(event: PointerEvent): Point | undefined {
  const matrix = overlay.value?.getScreenCTM()
  if (!matrix) return undefined
  const { x, y } = new DOMPoint(event.clientX, event.clientY).matrixTransform(matrix.inverse())
  return [Math.round(x), Math.round(y)]
}

function startDrag(event: PointerEvent, edge?: [Edge, Edge]) {
  if (event.button !== 0 || drag || !overlay.value) return
  const point = sourcePoint(event)
  if (!point) return
  const [imageWidth, imageHeight] = dimensions.value
  if (point[0] < 0 || point[0] > imageWidth || point[1] < 0 || point[1] > imageHeight) return
  const [x, y, width, height] = crop.value
  const inside = valid.value && point[0] >= x && point[0] <= x + width && point[1] >= y && point[1] <= y + height
  drag = {
    pointer: event.pointerId,
    start: point,
    before: [...crop.value],
    mode: edge ? 'resize' : inside && !isFullCrop.value ? 'move' : 'draw',
    edge: edge ?? [0, 0],
  }
  overlay.value.setPointerCapture(event.pointerId)
}

function moveDrag(event: PointerEvent) {
  if (!drag || event.pointerId !== drag.pointer) return
  const point = sourcePoint(event)
  if (!point) return
  const [imageWidth, imageHeight] = dimensions.value
  const [startX, startY] = drag.start
  const [oldX, oldY, width, height] = drag.before
  const x = clamp(point[0], 0, imageWidth)
  const y = clamp(point[1], 0, imageHeight)
  const dx = x - startX
  const dy = y - startY
  if (drag.mode === 'draw') {
    if (dx && dy) crop.value = [Math.min(x, startX), Math.min(y, startY), Math.abs(dx), Math.abs(dy)]
    return
  }
  if (drag.mode === 'move') {
    crop.value = [clamp(oldX + dx, 0, imageWidth - width), clamp(oldY + dy, 0, imageHeight - height), width, height]
    return
  }
  const right = oldX + width
  const bottom = oldY + height
  const [sideX, sideY] = drag.edge
  const left = sideX === -1 ? clamp(oldX + dx, 0, right - 1) : oldX
  const top = sideY === -1 ? clamp(oldY + dy, 0, bottom - 1) : oldY
  const endX = sideX === 1 ? clamp(right + dx, left + 1, imageWidth) : right
  const endY = sideY === 1 ? clamp(bottom + dy, top + 1, imageHeight) : bottom
  crop.value = [left, top, endX - left, endY - top]
}

function finishDrag(event: PointerEvent) {
  if (!drag || event.pointerId !== drag.pointer) return
  moveDrag(event)
  drag = undefined
}

function cancelDrag(event: PointerEvent) {
  if (!drag || event.pointerId !== drag.pointer) return
  crop.value = drag.before
  drag = undefined
}

defineExpose({ focus: () => heading.value?.focus() })
</script>

<template>
  <section class="ann-frame-edit" :aria-labelledby="clipId + '-title'">
    <div class="ann-frame-edit__header">
      <div class="ann-frame-edit__title">
        <Button size="sm" icon-only variant="ghost" :aria-label="text('返回抽帧结果', 'Back to extracted frames')" @click="emit('cancel')"><ArrowLeft :size="17" /></Button>
        <h3 :id="clipId + '-title'" ref="heading" tabindex="-1">{{ previewOnly ? text('预览图片', 'Preview image') : text('编辑图片', 'Edit image') }}</h3>
        <span :title="member.file_name">{{ member.file_name }}</span>
      </div>
      <Button v-if="!previewOnly" size="sm" :disabled="!loaded" @click="reset"><RotateCcw :size="15" />{{ text('重置', 'Reset') }}</Button>
    </div>

    <div v-if="!previewOnly" class="ann-frame-edit__tools">
      <Button size="sm" :variant="mode === 'crop' ? 'primary' : 'secondary'" :aria-pressed="mode === 'crop'" :disabled="!loaded" @click="mode = 'crop'"><Crop :size="16" />{{ text('裁剪', 'Crop') }}</Button>
      <Button size="sm" :variant="mode === 'preview' ? 'primary' : 'secondary'" :aria-pressed="mode === 'preview'" :disabled="!valid" @click="mode = 'preview'"><Eye :size="16" />{{ text('预览', 'Preview') }}</Button>
      <Button size="sm" variant="ghost" :disabled="!valid" @click="rotate(-90)"><RotateCcw :size="16" />{{ text('向左旋转 90°', 'Rotate left 90°') }}</Button>
      <Button size="sm" variant="ghost" :disabled="!valid" @click="rotate(90)"><RotateCw :size="16" />{{ text('向右旋转 90°', 'Rotate right 90°') }}</Button>
    </div>

    <div ref="stage" class="ann-frame-original" :aria-busy="!failed && !loaded">
      <img
        v-if="source" v-show="mode === 'crop'" :src="source" :alt="member.file_name" draggable="false"
        @load="imageLoaded" @error="failed = true"
      />
      <InlineMessage v-if="failed" tone="danger" :message="text('无法读取抽帧图片', 'Unable to load the extracted image')">
        <template #actions><Button size="sm" @click="retry++">{{ text('重试', 'Retry') }}</Button></template>
      </InlineMessage>
      <span v-else-if="!loaded" role="status">{{ text('正在读取图片…', 'Loading image…') }}</span>
      <svg
        v-else-if="mode === 'crop'" ref="overlay" class="ann-frame-crop-overlay" :viewBox="cropViewBox" aria-hidden="true"
        @pointerdown.prevent="startDrag($event)" @pointermove="moveDrag" @pointerup="finishDrag"
        @pointercancel="cancelDrag" @lostpointercapture="cancelDrag"
      >
        <template v-if="valid">
          <path class="ann-frame-crop-mask" :d="maskPath" fill-rule="evenodd" />
          <rect
            :x="crop[0]" :y="crop[1]" :width="crop[2]" :height="crop[3]"
            fill="transparent" stroke="white" vector-effect="non-scaling-stroke"
            :class="{ 'ann-frame-crop-move': !isFullCrop }"
          />
          <g class="ann-frame-crop-grid" stroke="white">
            <template v-for="third in [1, 2]" :key="third">
              <path :d="'M' + (crop[0] + crop[2] * third / 3) + ' ' + crop[1] + 'v' + crop[3]" vector-effect="non-scaling-stroke" />
              <path :d="'M' + crop[0] + ' ' + (crop[1] + crop[3] * third / 3) + 'h' + crop[2]" vector-effect="non-scaling-stroke" />
            </template>
          </g>
          <circle
            v-for="(handle, index) in handles" :key="index" class="ann-frame-crop-handle"
            :cx="handle.x" :cy="handle.y" :r="handleRadius" :style="{ cursor: handle.cursor }"
            fill="white" stroke="#272727" vector-effect="non-scaling-stroke"
            @pointerdown.stop.prevent="startDrag($event, handle.edge)"
          />
        </template>
      </svg>
      <svg
        v-else-if="valid" class="ann-frame-edit__preview" :viewBox="'0 0 ' + previewSize.join(' ')"
        role="img" :aria-label="text('编辑结果预览', 'Edited image preview')"
      >
        <defs><clipPath :id="clipId"><rect :width="previewSize[0]" :height="previewSize[1]" /></clipPath></defs>
        <g :clip-path="'url(#' + clipId + ')'">
          <image :href="source" :width="dimensions[0]" :height="dimensions[1]" :transform="previewMatrix" />
        </g>
      </svg>
    </div>

    <fieldset v-if="mode === 'crop' && !previewOnly" class="ann-crop-fields" :disabled="!loaded">
      <legend>{{ text('裁剪区域（原图像素）', 'Crop (original pixels)') }}</legend>
      <label v-for="(label, index) in ['X', 'Y', text('宽', 'Width'), text('高', 'Height')]" :key="label">
        {{ label }}
        <input
          type="number" :min="index < 2 ? 0 : 1" :step="1" :value="loaded && Number.isFinite(crop[index]) ? crop[index] : ''"
          :aria-invalid="loaded && !valid ? 'true' : undefined" @input="setCoordinate(index, $event)"
        />
      </label>
    </fieldset>
    <p v-if="loaded && !valid" class="ann-frame-edit__error" role="status">{{ text('裁剪区域须在原图范围内，宽和高至少为 1 像素。', 'Crop must be within the original image and at least one pixel wide and tall.') }}</p>
    <p v-else-if="loaded && mode === 'preview'" class="ann-frame-edit__size" role="status">{{ previewSize.join(' × ') }} px<span v-if="rotation"> · {{ rotation }}°</span></p>
    <div class="ann-frame-edit__footer">
      <Button size="sm" @click="emit('cancel')">{{ previewOnly ? text('关闭', 'Close') : text('取消', 'Cancel') }}</Button>
      <Button v-if="!previewOnly" size="sm" variant="primary" :disabled="!valid" @click="save">{{ text('保存', 'Save') }}</Button>
    </div>
  </section>
</template>

<style scoped>
.ann-frame-edit { display: grid; gap: 12px; min-width: 0; }
.ann-frame-edit__header,
.ann-frame-edit__title,
.ann-frame-edit__tools,
.ann-frame-edit__footer { display: flex; align-items: center; gap: 8px; min-width: 0; }
.ann-frame-edit__header,
.ann-frame-edit__footer { justify-content: space-between; }
.ann-frame-edit__header { border-bottom: 1px solid var(--am-border); padding-bottom: 8px; }
.ann-frame-edit__title h3 { margin: 0; font-size: 15px; white-space: nowrap; }
.ann-frame-edit__title span { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--am-text-muted); }
.ann-frame-edit__tools { flex-wrap: wrap; }
.ann-frame-original {
  position: relative;
  display: grid;
  place-items: center;
  min-width: 0;
  height: clamp(180px, 47vh, 500px);
  overflow: hidden;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-md);
  background: var(--am-surface-muted);
}
.ann-frame-original img,
.ann-frame-original svg { position: absolute; inset: 8px; width: calc(100% - 16px); height: calc(100% - 16px); object-fit: contain; }
.ann-frame-crop-overlay { overflow: visible; cursor: crosshair; touch-action: none; }
.ann-frame-crop-mask { fill: #0009; pointer-events: none; }
.ann-frame-crop-grid { opacity: 0.62; pointer-events: none; }
.ann-frame-crop-move { cursor: move; }
.ann-frame-crop-handle { stroke-width: 1px; }
.ann-crop-fields { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 6px; min-width: 0; padding: 0; margin: 0; border: 0; }
.ann-crop-fields legend { margin-bottom: 4px; }
.ann-crop-fields label { display: flex; align-items: center; gap: 4px; min-width: 0; color: var(--am-text-muted); }
.ann-crop-fields input {
  flex: 1;
  width: 100%;
  min-width: 0;
  min-height: 34px;
  padding: 5px 8px;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-sm);
  background: var(--am-surface);
  color: var(--am-text);
  font: inherit;
}
.ann-crop-fields input[aria-invalid='true'] { border-color: var(--am-danger-border); }
.ann-frame-edit__size,
.ann-frame-edit__error { margin: 0; font-size: 12px; }
.ann-frame-edit__size { color: var(--am-text-muted); }
.ann-frame-edit__error { color: var(--am-danger-text); }
@container (max-width: 620px) {
  .ann-frame-original { height: clamp(160px, 34vh, 340px); }
}
</style>
