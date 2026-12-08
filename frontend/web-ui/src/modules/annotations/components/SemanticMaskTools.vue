<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { Hand, Paintbrush } from '@lucide/vue'
import { useImageViewerViewport } from '@/shared/ui/image-viewer/useImageViewerViewport'
import Button from '@/shared/ui/components/Button.vue'
import AnnotationRangeSlider from './AnnotationRangeSlider.vue'
import { useAnnotationText } from '../composables/useAnnotationText'
import { getImage, getSemanticMask, type AnnotationSample, type Category, type Draft } from '../services/annotation.service'
import { BACKGROUND, IGNORE, decodeMask, encodeMaskEdit, maskEditBlob, paintMask, type Pixel, type PixelBounds } from '../services/semantic-mask'

const props = defineProps<{ job: string; sample: AnnotationSample; draft: Draft; categories: Category[]; readonly: boolean; saving: boolean }>()
const emit = defineEmits<{ change: [draft: Draft]; scale: [scale: number]; busy: [busy: boolean]; ready: [ready: boolean] }>()
const { text } = useAnnotationText()
const host = ref<HTMLElement | null>(null)
const canvas = ref<HTMLCanvasElement | null>(null)
const imageUrl = ref('')
const imageReady = ref(false)
const maskReady = ref(false)
const imageError = ref(false)
const maskError = ref(false)
const editError = ref(false)
const busy = ref(false)
const retry = ref(0)
const tool = ref<'brush' | 'pan'>(props.readonly ? 'pan' : 'brush')
const diameter = ref(24)
const opacity = ref(40)
const locked = ref<Set<number>>(new Set())
const layerOptions = computed(() => [
  { index: BACKGROUND, label: text('背景', 'Background'), color: '#778392', enabled: true },
  ...props.categories.map(c => ({ index: c.id + 1, label: c.name, color: c.color, enabled: c.enabled })),
  { index: IGNORE, label: text('忽略', 'Ignore'), color: '#af76e8', enabled: true },
])
const selectedIndex = ref((props.categories.find(c => c.enabled)?.id ?? -1) + 1)
const cursor = ref<Pixel | null>(null)
const viewport = useImageViewerViewport({
  viewportRef: host,
  imageWidth: computed(() => props.sample.width),
  imageHeight: computed(() => props.sample.height),
})
const canPaint = computed(() => !props.readonly && !props.saving && props.draft.disposition !== 'skipped' && imageReady.value && maskReady.value)
const colors = computed(() => new Map(layerOptions.value.map(({ index, color }) => [index, Number.parseInt(color.slice(1), 16)])))
const brushCursor = computed(() => {
  if (!cursor.value || !canPaint.value || tool.value !== 'brush') return null
  const { x, y } = viewport.sourceToViewport(cursor.value.x + 0.5, cursor.value.y + 0.5)
  const size = `${Math.max(3, diameter.value * viewport.scale.value)}px`
  return { left: `${x}px`, top: `${y}px`, width: size, height: size }
})
let pixels: Uint16Array | null = null
let stroke: { pointer: number; previous: Pixel; original: Uint16Array; changed: boolean } | null = null
let displayedEdit: string | undefined
let disposed = false

watch(() => viewport.scale.value, value => emit('scale', value), { immediate: true })
watch(busy, value => emit('busy', value), { flush: 'sync' })
watch(() => imageReady.value && maskReady.value, value => emit('ready', value), { immediate: true, flush: 'sync' })
watch(() => props.readonly, value => { if (value) cancelStroke() })
watch(colors, () => render())

watch([() => props.job, () => props.sample.id, retry], async ([nextJob, nextSampleId, nextRetry], prev, onCleanup) => {
  if (imageUrl.value && prev && nextJob === prev[0] && nextSampleId === prev[1] && nextRetry === prev[2]) return
  const controller = new AbortController()
  onCleanup(() => { controller.abort() })
  imageError.value = false
  try {
    const blob = await getImage(nextJob, nextSampleId, controller.signal)
    if (controller.signal.aborted) return
    const prevUrl = imageUrl.value
    imageReady.value = false
    imageUrl.value = URL.createObjectURL(blob)
    if (prevUrl) URL.revokeObjectURL(prevUrl)
  } catch {
    if (!controller.signal.aborted) imageError.value = true
  }
}, { immediate: true })

watch([() => props.draft.semantic_mask?.sha256, () => props.draft.semantic_mask_edit, retry, () => props.sample.id], async (_, __, onCleanup) => {
  const { semantic_mask: mask, semantic_mask_edit: edit } = props.draft
  if (edit && edit === displayedEdit) return
  const controller = new AbortController()
  onCleanup(() => controller.abort())
  maskReady.value = false
  maskError.value = false
  pixels = null
  try {
    const count = props.sample.width * props.sample.height
    const blob = edit ? maskEditBlob(edit) : mask ? await getSemanticMask(props.job, props.sample.id, mask.sha256, controller.signal) : null
    const next = blob ? await decodeMask(blob, count) : new Uint16Array(count)
    if (controller.signal.aborted) return
    pixels = next
    displayedEdit = edit
    maskReady.value = true
    await nextTick()
    if (!controller.signal.aborted) render()
  } catch {
    if (!controller.signal.aborted) maskError.value = true
  }
}, { immediate: true })

onBeforeUnmount(() => { disposed = true; if (imageUrl.value) URL.revokeObjectURL(imageUrl.value); emit('busy', false); emit('ready', false) })

function imageLoaded() {
  imageReady.value = true
  viewport.fitImage()
}

function render(bounds?: PixelBounds) {
  const ctx = canvas.value?.getContext('2d')
  if (!ctx || !pixels) return
  const { width, height } = props.sample
  const rect = bounds ?? { x: 0, y: 0, width, height }
  const block = ctx.createImageData(rect.width, rect.height)
  const palette = colors.value
  for (let y = 0; y < rect.height; y++) {
    for (let x = 0; x < rect.width; x++) {
      const index = pixels[(rect.y + y) * width + rect.x + x]!
      if (index === BACKGROUND) continue
      const color = palette.get(index) ?? 0xe95454
      const offset = (y * rect.width + x) * 4
      block.data[offset] = (color >> 16) & 255
      block.data[offset + 1] = (color >> 8) & 255
      block.data[offset + 2] = color & 255
      block.data[offset + 3] = 255
    }
  }
  ctx.putImageData(block, rect.x, rect.y)
}

function pixel(event: PointerEvent): Pixel {
  const bounds = host.value!.getBoundingClientRect()
  const origin = viewport.sourceToViewport(0, 0)
  return {
    x: Math.floor((event.clientX - bounds.left - origin.x) / viewport.scale.value),
    y: Math.floor((event.clientY - bounds.top - origin.y) / viewport.scale.value),
  }
}

function down(event: PointerEvent) {
  if (event.button !== 0) return
  if (tool.value === 'pan' || props.readonly) { viewport.startPan(event); return }
  const target = layerOptions.value.find(layer => layer.index === selectedIndex.value)
  if (!canPaint.value || busy.value || !pixels || !target?.enabled || locked.value.has(target.index)) return
  const point = pixel(event)
  if (point.x < 0 || point.x >= props.sample.width || point.y < 0 || point.y >= props.sample.height) return
  host.value?.focus({ preventScroll: true })
  host.value?.setPointerCapture(event.pointerId)
  busy.value = true
  stroke = { pointer: event.pointerId, previous: point, original: pixels.slice(), changed: false }
  move(event)
}

function move(event: PointerEvent) {
  const { width, height } = props.sample
  const raw = pixel(event)
  cursor.value = raw.x >= 0 && raw.x < width && raw.y >= 0 && raw.y < height ? raw : null
  if (!stroke || !pixels || stroke.pointer !== event.pointerId) return
  const point = { x: Math.max(0, Math.min(width - 1, raw.x)), y: Math.max(0, Math.min(height - 1, raw.y)) }
  const bounds = paintMask(pixels, width, height, stroke.previous, point, diameter.value, selectedIndex.value, locked.value)
  stroke.previous = point
  if (bounds) { stroke.changed = true; render(bounds) }
}

function up(event: PointerEvent) {
  if (!stroke || stroke.pointer !== event.pointerId) return
  move(event)
  const finish = stroke
  stroke = null
  if (finish.changed) void commit(finish.original)
  else busy.value = false
}

function cancelStroke() {
  if (!stroke) return
  pixels = stroke.original
  stroke = null
  busy.value = false
  render()
}

async function commit(original: Uint16Array) {
  if (!pixels) return
  busy.value = true
  editError.value = false
  try {
    const edit = await encodeMaskEdit(pixels)
    if (disposed) return
    displayedEdit = edit
    const { semantic_mask: _, ...remaining } = props.draft
    emit('change', { ...remaining, semantic_mask_edit: edit })
  } catch {
    if (!disposed) {
      pixels = original
      editError.value = true
      render()
    }
  } finally {
    if (!disposed) busy.value = false
  }
}

function toggleLock(index: number) {
  const next = new Set(locked.value)
  if (next.has(index)) next.delete(index)
  else next.add(index)
  locked.value = next
}

defineExpose({ fit: viewport.fitImage, zoom100: viewport.showOriginalSize, zoomIn: viewport.zoomIn, zoomOut: viewport.zoomOut })
</script>

<template>
  <div class="semantic-tools">
    <div class="ann-context-bar semantic-toolbar">
      <Button v-if="!readonly" size="sm" :variant="tool === 'brush' ? 'primary' : 'secondary'" :disabled="busy" @click="tool = 'brush'">
        <Paintbrush :size="15"/>{{text('画笔', 'Brush')}}
      </Button>
      <Button size="sm" :variant="tool === 'pan' ? 'primary' : 'secondary'" :disabled="busy" @click="tool = 'pan'">
        <Hand :size="15"/>{{text('平移', 'Pan')}}
      </Button>
      <AnnotationRangeSlider
        v-if="!readonly"
        v-model="diameter"
        :min="1"
        :max="128"
        :disabled="busy"
        :label="text('画笔直径', 'Brush diameter')"
        unit=" px"
      />
      <AnnotationRangeSlider
        v-model="opacity"
        :min="0"
        :max="100"
        :label="text('叠加透明度', 'Overlay opacity')"
        unit="%"
      />
      <Button v-if="canPaint && !draft.semantic_mask && !draft.semantic_mask_edit" size="sm" :disabled="busy || locked.has(BACKGROUND)" @click="pixels && commit(pixels)">
        {{text('确认整图背景', 'Confirm full background')}}
      </Button>
    </div>
    <div class="semantic-layers" :aria-label="text('掩膜类别', 'Mask classes')">
      <div v-for="layer in layerOptions" :key="layer.index" class="semantic-layer">
        <Button :disabled="!canPaint || busy || !layer.enabled || locked.has(layer.index)" :variant="selectedIndex === layer.index ? 'primary' : 'secondary'" @click="selectedIndex = layer.index; tool = 'brush'">
          <span class="semantic-swatch" :style="{ background: layer.color }"/>{{layer.label}}
        </Button>
        <label v-if="!readonly"><input type="checkbox" :checked="locked.has(layer.index)" :disabled="busy" :aria-label="text('锁定', 'Lock') + ' ' + layer.label" @change="toggleLock(layer.index)"/>{{text('锁定', 'Lock')}}</label>
      </div>
    </div>
    <div ref="host" class="semantic-viewport" :class="{ 'semantic-pan': tool === 'pan' || readonly }" tabindex="0" :aria-label="text('语义掩膜画布', 'Semantic mask canvas') + ' · ' + sample.file_name"
      @pointerdown="down" @pointermove="move" @pointerleave="cursor = null" @pointerup="up" @pointercancel="cancelStroke" @lostpointercapture="cancelStroke" @keydown.esc="cancelStroke" @wheel.prevent="!busy && viewport.handleWheel($event)">
      <div class="semantic-frame" :style="viewport.imageFrameStyle.value">
        <img v-if="imageUrl" :src="imageUrl" :alt="sample.file_name" draggable="false" @load="imageLoaded" @error="imageError = true"/>
        <canvas ref="canvas" v-show="imageReady && maskReady" :width="sample.width" :height="sample.height" :style="{ opacity: opacity / 100 }"/>
      </div>
      <span v-if="brushCursor" class="semantic-brush-cursor" :style="brushCursor" aria-hidden="true"/>
      <p v-if="imageError || maskError" class="annotation-error semantic-status" role="alert" @pointerdown.stop>
        {{text('原图或掩膜无法读取。','The image or mask could not load.')}}
        <Button @click="retry++">{{text('重试读取', 'Retry loading')}}</Button>
      </p>
      <p v-else-if="!imageReady || !maskReady" class="semantic-status" role="status">{{text('读取掩膜…', 'Loading mask…')}}</p>
      <p v-if="editError" class="annotation-error semantic-status" role="alert">{{text('掩膜笔画无法编码，请重试。', 'Could not encode the mask stroke. Retry the edit.')}}</p>
    </div>
  </div>
</template>

<style scoped>
.semantic-tools { display:flex; flex:1; flex-direction:column; min-height:240px; }
.semantic-toolbar { padding-bottom:8px; }
.semantic-toolbar label, .semantic-layer, .semantic-layer label { display:flex; align-items:center; gap:6px; }
.semantic-toolbar input[type=range] { width:92px; padding:0; }
.semantic-layers { display:flex; flex-wrap:wrap; gap:8px 14px; max-height:94px; overflow:auto; padding-bottom:8px; }
.semantic-swatch { width:12px; height:12px; border:1px solid var(--am-border); border-radius:2px; }
.semantic-viewport { position:relative; flex:1; min-height:240px; background:var(--am-page); overflow:hidden; touch-action:none; cursor:crosshair; }
.semantic-pan { cursor:grab; }
.semantic-frame { position:absolute; left:50%; top:50%; pointer-events:none; }
.semantic-frame img, .semantic-frame canvas { position:absolute; inset:0; width:100%; height:100%; }
.semantic-frame canvas { image-rendering:pixelated; }
.semantic-brush-cursor { position:absolute; pointer-events:none; border:1px solid white; box-shadow:0 0 0 1px #0008; border-radius:50%; transform:translate(-50%,-50%); }
.semantic-status { position:absolute; top:12px; left:12px; background:var(--am-surface); padding:8px; margin:0; }
</style>
