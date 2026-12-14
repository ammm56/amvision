<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { Copy, Crosshair, Hand, MousePointer2, Pentagon, Scan, Trash2, ZoomIn, ZoomOut } from '@lucide/vue'
import Button from '@/shared/ui/components/Button.vue'
import Select from '@/shared/ui/components/Select.vue'
import ConfirmDialog from '@/shared/ui/components/ConfirmDialog.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import { useImageViewerViewport } from '@/shared/ui/image-viewer/useImageViewerViewport'
import AnnotationHelp from './AnnotationHelp.vue'
import AnnotationRangeSlider from './AnnotationRangeSlider.vue'
import { useAnnotationText } from '../composables/useAnnotationText'
import { getImage, type AnnotationObject, type AnnotationSample, type Category, type Draft } from '../services/annotation.service'
import type { InstanceVertex } from '../services/instance-mask'

type Point = [number, number]
type Tool = 'select' | 'polygon' | 'pan'
const props = withDefaults(
  defineProps<{
    job: string
    sample: AnnotationSample
    draft: Draft
    categories: Category[]
    selected: string | null
    readonly: boolean
    required: boolean
    showCrosshair?: boolean
    lockedIds?: string[]
    hiddenIds?: string[]
  }>(),
  {
    showCrosshair: false,
    lockedIds: () => [],
    hiddenIds: () => [],
  },
)
const emit = defineEmits<{ change: [draft: Draft]; select: [objectId: string | null]; scale: [value: number]; toggleCrosshair: []; duplicateSelected: []; deleteSelected: [] }>()
const selectedVertex = defineModel<InstanceVertex | null>('vertex', { default: null })
const { text } = useAnnotationText()
const viewportRef = ref<HTMLElement | null>(null), canvas = ref<HTMLCanvasElement | null>(null)
const viewport = useImageViewerViewport({
  viewportRef,
  imageWidth: computed(() => props.sample.width),
  imageHeight: computed(() => props.sample.height),
  keepFitOnResize: true,
})
const image = ref<HTMLImageElement | null>(null)
const tool = ref<Tool>('select'), polygon = ref<Point[]>([]), opacity = ref(50)
const confirmNormal = ref(false), imageError = ref(''), polygonError = ref('')
const editable = computed(() => !props.readonly && props.draft.disposition !== 'skipped')
const lockedSet = computed(() => new Set(props.lockedIds ?? []))
const hiddenSet = computed(() => new Set(props.hiddenIds ?? []))
const hoverPoint = ref<Point | null>(null)
const options = computed(() => props.categories.filter(category => category.enabled).map(category => ({ value: category.id, label: category.name })))
const category = ref(0)
const rleCache = new WeakMap<AnnotationObject, HTMLCanvasElement>()
let url = ''
let vertex: { object: string; polygon: number; offset: number; point: Point; start: Point } | null = null

watch(options, values => {
  if (!values.some(option => option.value === category.value)) category.value = values[0]?.value ?? 0
}, { immediate: true })

watch([() => props.job, () => props.sample.id], async ([nextJob, nextSampleId], [prevJob, prevSampleId], onCleanup) => {
  if (image.value && nextJob === prevJob && nextSampleId === prevSampleId && url) return
  const request = new AbortController()
  onCleanup(() => request.abort())
  imageError.value = ''
  confirmNormal.value = false
  selectedVertex.value = null
  cancelPolygon()
  try {
    const blob = await getImage(nextJob, nextSampleId, request.signal)
    if (request.signal.aborted) return
    const nextUrl = URL.createObjectURL(blob)
    const loaded = new Image()
    loaded.src = nextUrl
    try {
      await loaded.decode()
    } catch (decodeErr) {
      URL.revokeObjectURL(nextUrl)
      throw decodeErr
    }
    if (request.signal.aborted) {
      URL.revokeObjectURL(nextUrl)
      return
    }
    const previousUrl = url
    url = nextUrl
    image.value = loaded
    if (previousUrl) URL.revokeObjectURL(previousUrl)
    await nextTick()
    viewport.fitImage()
    paint()
  } catch (error) {
    if (!request.signal.aborted) imageError.value = (error as Error).message
  }
}, { immediate: true })

watch([() => props.draft, () => props.selected, () => props.lockedIds, () => props.hiddenIds, () => props.showCrosshair, selectedVertex, hoverPoint, opacity, polygon, viewport.scale, viewport.offsetX, viewport.offsetY, viewport.viewportWidth, viewport.viewportHeight], () => {
  paint()
  emit('scale', viewport.scale.value)
}, { flush: 'post' })
watch(() => props.draft.is_anomalous, value => { if (value !== true) chooseTool('select') })
watch(() => props.selected, () => { selectedVertex.value = null; vertex = null })
onBeforeUnmount(() => { if (url) URL.revokeObjectURL(url) })

function changeLabel(value: boolean) {
  if (!editable.value || props.draft.is_anomalous === value) return
  if (!value && props.draft.objects.length) { confirmNormal.value = true; return }
  applyLabel(value)
}

function applyLabel(value: boolean) {
  confirmNormal.value = false
  if (!editable.value) return
  emit('change', { ...props.draft, is_anomalous: value, objects: value ? props.draft.objects : [] })
  if (value) chooseTool('polygon')
  else { chooseTool('select'); emit('select', null) }
}

function chooseTool(value: Tool) {
  tool.value = value
  cancelPolygon()
}

function cancelPolygon() {
  polygon.value = []
  vertex = null
  polygonError.value = ''
  paint()
}

function area(coordinates: number[]) {
  let sum = 0
  for (let index = 0; index < coordinates.length; index += 2) {
    const next = (index + 2) % coordinates.length
    sum += coordinates[index]! * coordinates[next + 1]! - coordinates[next]! * coordinates[index + 1]!
  }
  return Math.abs(sum) / 2
}

function finishPolygon() {
  if (!editable.value || props.draft.is_anomalous !== true || polygon.value.length < 3) return
  const coordinates = polygon.value.flat()
  if (area(coordinates) <= 0.001) {
    polygonError.value = text('区域面积必须大于零。', 'The region must have a nonzero area.')
    return
  }
  const object: AnnotationObject = { id: crypto.randomUUID(), category_id: category.value, bbox: null, polygons: [coordinates], rle: null, keypoints: [], rotation: 0 }
  emit('change', { ...props.draft, objects: [...props.draft.objects, object] })
  emit('select', object.id)
  chooseTool('select')
}

function imagePoint(event: PointerEvent): Point {
  const rect = canvas.value!.getBoundingClientRect(), origin = viewport.sourceToViewport(0, 0)
  return [(event.clientX - rect.left - origin.x) / viewport.scale.value, (event.clientY - rect.top - origin.y) / viewport.scale.value]
}

function contains(coordinates: number[], [x, y]: Point) {
  let inside = false
  for (let i = 0, j = coordinates.length - 2; i < coordinates.length; j = i, i += 2) {
    const px = coordinates[i]!, py = coordinates[i + 1]!, qx = coordinates[j]!, qy = coordinates[j + 1]!
    if ((py > y) !== (qy > y) && x < (qx - px) * (y - py) / (qy - py) + px) inside = !inside
  }
  return inside
}

function maskContains(rle: NonNullable<AnnotationObject['rle']>, x: number, y: number) {
  let offset = x * props.sample.height + y
  for (const [i, count] of rle.counts.entries()) {
    if (offset < count) return i % 2 === 1
    offset -= count
  }
  return false
}

function pointerDown(event: PointerEvent) {
  if (event.button !== 0 || !image.value) return
  if (tool.value === 'pan') { viewport.startPan(event); return }
  canvas.value?.focus({ preventScroll: true })
  const point = imagePoint(event)
  if (tool.value === 'polygon' && editable.value && props.draft.is_anomalous === true) {
    const [x, y] = point
    if (x < 0 || y < 0 || x > props.sample.width || y > props.sample.height) return
    const last = polygon.value.at(-1)
    if (!last || Math.hypot(x - last[0], y - last[1]) > 0.1) polygon.value = [...polygon.value, point]
    return
  }
  const active = props.draft.objects.find(object => object.id === props.selected)
  if (active && editable.value && !lockedSet.value.has(active.id) && !hiddenSet.value.has(active.id)) {
    for (const [ring, coordinates] of active.polygons.entries()) {
      for (let i = 0; i < coordinates.length; i += 2) {
        if (Math.hypot(coordinates[i]! - point[0], coordinates[i + 1]! - point[1]) * viewport.scale.value <= 8) {
          selectedVertex.value = { hole: false, ring, index: i }
          vertex = { object: active.id, polygon: ring, offset: i, point, start: point }
          canvas.value?.setPointerCapture(event.pointerId)
          return
        }
      }
    }
  }
  const { width, height } = props.sample
  const [x, y] = point.map(Math.floor) as Point
  const isPixel = x >= 0 && x < width && y >= 0 && y < height
  const hit = [...props.draft.objects].reverse().find(object => !hiddenSet.value.has(object.id) && (
    object.polygons.some(coordinates => contains(coordinates, point)) ||
    (object.rle && isPixel && maskContains(object.rle, x, y))
  ))
  emit('select', hit?.id ?? null)
}

function moveVertex(event: PointerEvent) {
  if (image.value) {
    const pt = imagePoint(event)
    hoverPoint.value = [Math.max(0, Math.min(props.sample.width, pt[0])), Math.max(0, Math.min(props.sample.height, pt[1]))]
  }
  if (!vertex) return
  const [x, y] = imagePoint(event)
  vertex.point = [Math.max(0, Math.min(x, props.sample.width)), Math.max(0, Math.min(y, props.sample.height))]
  paint()
}

function finishVertex() {
  const edit = vertex
  vertex = null
  if (!edit || !editable.value || Math.hypot(edit.point[0] - edit.start[0], edit.point[1] - edit.start[1]) < 0.01) { paint(); return }
  const source = props.draft.objects.find(object => object.id === edit.object)
  const original = source?.polygons[edit.polygon]
  if (!source || !original) return
  const points = [...original]
  points.splice(edit.offset, 2, ...edit.point)
  replaceRing(source, edit.polygon, points)
}

function changeVertex(address: InstanceVertex, axis: 0 | 1, value: number) {
  const source = props.draft.objects.find(object => object.id === props.selected)
  const original = source?.polygons[address.ring]
  const max = axis === 0 ? props.sample.width : props.sample.height
  if (!source || !original || address.hole || address.index >= original.length || !Number.isFinite(value) || value < 0 || value > max || original[address.index + axis] === value) return
  const points = [...original]
  points[address.index + axis] = value
  replaceRing(source, address.ring, points)
}

function replaceRing(source: AnnotationObject, ring: number, points: number[]) {
  if (!editable.value || lockedSet.value.has(source.id) || hiddenSet.value.has(source.id) || area(points) <= 0.001) { paint(); return }
  const polygons = source.polygons.map((coordinates, index) => index === ring ? points : coordinates)
  emit('change', { ...props.draft, objects: props.draft.objects.map(object => object.id === source.id ? { ...source, polygons } : object) })
}

function rleImage(object: AnnotationObject, color: string) {
  const cached = rleCache.get(object)
  if (cached || !object.rle) return cached
  const result = document.createElement('canvas'), [height, width] = object.rle.size
  result.width = width; result.height = height
  const ctx = result.getContext('2d')
  if (!ctx) return undefined
  ctx.fillStyle = color
  let position = 0
  object.rle.counts.forEach((count, index) => {
    const end = position + count
    while (index % 2 && position < end) {
      const y = position % height, length = Math.min(end - position, height - y)
      ctx.fillRect(Math.floor(position / height), y, 1, length)
      position += length
    }
    position = end
  })
  rleCache.set(object, result)
  return result
}

function paint() {
  const surface = canvas.value
  if (!surface) return
  const width = viewport.viewportWidth.value, height = viewport.viewportHeight.value, ratio = window.devicePixelRatio || 1
  surface.width = Math.round(width * ratio); surface.height = Math.round(height * ratio)
  const ctx = surface.getContext('2d')
  if (!ctx || !image.value) return
  ctx.scale(ratio, ratio)
  const origin = viewport.sourceToViewport(0, 0), scale = viewport.scale.value
  ctx.drawImage(image.value, origin.x, origin.y, props.sample.width * scale, props.sample.height * scale)
  function trace(points: number[], close: boolean) {
    if (!ctx) return
    ctx.beginPath()
    for (let index = 0; index < points.length; index += 2) {
      const coordinate = viewport.sourceToViewport(points[index]!, points[index + 1]!)
      if (!index) ctx.moveTo(coordinate.x, coordinate.y)
      else ctx.lineTo(coordinate.x, coordinate.y)
    }
    if (close) ctx.closePath()
  }
  for (const object of props.draft.objects) {
    if (hiddenSet.value.has(object.id)) continue
    const cat = props.categories.find(candidate => candidate.id === object.category_id)
    const color = cat?.color ?? '#ff8230'
    const active = object.id === props.selected
    const isLocked = lockedSet.value.has(object.id)
    const mask = rleImage(object, color)
    ctx.globalAlpha = opacity.value / 100
    if (mask) ctx.drawImage(mask, origin.x, origin.y, props.sample.width * scale, props.sample.height * scale)
    ctx.globalAlpha = 1
    for (const [index, points] of object.polygons.entries()) {
      const shape = [...points]
      if (vertex?.object === object.id && vertex.polygon === index) shape.splice(vertex.offset, 2, ...vertex.point)
      trace(shape, true)
      ctx.save()
      ctx.fillStyle = color; ctx.strokeStyle = color; ctx.lineWidth = active ? 3 : 2
      if (isLocked) ctx.setLineDash([5, 3])
      ctx.globalAlpha = opacity.value / 100
      ctx.fill()
      ctx.globalAlpha = 1
      ctx.stroke()
      ctx.restore()
      if (active && editable.value && !isLocked && tool.value === 'select') {
        for (let i = 0; i < shape.length; i += 2) {
          const point = viewport.sourceToViewport(shape[i]!, shape[i + 1]!)
          const selected = selectedVertex.value?.ring === index && selectedVertex.value.index === i
          ctx.fillStyle = selected ? color : '#fff'
          ctx.fillRect(point.x - 3, point.y - 3, 6, 6)
          ctx.strokeRect(point.x - 3, point.y - 3, 6, 6)
          if (selected) {
            ctx.font = '12px sans-serif'
            ctx.fillText(`P${String(i / 2 + 1).padStart(2, '0')}`, point.x + 6, point.y - 6)
          }
        }
      }
    }
    if (isLocked && object.polygons[0]?.length >= 2) {
      const anchor = viewport.sourceToViewport(object.polygons[0][0]!, object.polygons[0][1]!)
      const badge = `${cat?.name ?? ''} 🔒`.trim()
      ctx.save()
      ctx.font = '12px sans-serif'
      const bw = ctx.measureText(badge).width + 10
      const by = anchor.y < 22 ? anchor.y : anchor.y - 20
      ctx.fillStyle = color
      ctx.fillRect(anchor.x, by, bw, 20)
      ctx.fillStyle = '#fff'
      ctx.fillText(badge, anchor.x + 5, by + 14)
      ctx.restore()
    }
  }
  if (polygon.value.length) {
    trace(polygon.value.flat(), false)
    ctx.strokeStyle = props.categories.find(candidate => candidate.id === category.value)?.color ?? '#ff8230'
    ctx.lineWidth = 2; ctx.stroke()
    for (const [x, y] of polygon.value) {
      const point = viewport.sourceToViewport(x, y)
      ctx.fillStyle = ctx.strokeStyle; ctx.fillRect(point.x - 3, point.y - 3, 6, 6)
    }
  }
  if (props.showCrosshair && hoverPoint.value) {
    const vp = viewport.sourceToViewport(hoverPoint.value[0], hoverPoint.value[1])
    ctx.save()
    ctx.setLineDash([4, 4])
    ctx.lineWidth = 1
    ctx.strokeStyle = 'rgba(59,130,246,0.85)'
    ctx.beginPath()
    ctx.moveTo(0, vp.y)
    ctx.lineTo(width, vp.y)
    ctx.moveTo(vp.x, 0)
    ctx.lineTo(vp.x, height)
    ctx.stroke()
    const coord = `${Math.round(hoverPoint.value[0])}, ${Math.round(hoverPoint.value[1])}`
    ctx.font = '11px sans-serif'
    const tw = ctx.measureText(coord).width + 10
    const tx = Math.min(width - tw - 4, vp.x + 10)
    const ty = vp.y > 24 ? vp.y - 22 : vp.y + 10
    ctx.setLineDash([])
    ctx.fillStyle = 'rgba(15,23,42,0.82)'
    ctx.fillRect(tx, ty, tw, 18)
    ctx.fillStyle = '#f8fafc'
    ctx.fillText(coord, tx + 5, ty + 13)
    ctx.restore()
  }
}

defineExpose({ fit: viewport.fitImage, zoom100: viewport.showOriginalSize, zoomIn: viewport.zoomIn, zoomOut: viewport.zoomOut, changeVertex })
</script>

<template>
  <div class="anomaly-editor-tools">
    <div class="ann-context-bar">
      <strong>{{ text('图像结论', 'Image label') }}</strong>
      <Button size="sm" :variant="draft.is_anomalous === false ? 'primary' : 'secondary'" :aria-pressed="draft.is_anomalous === false" :disabled="!editable" @click="changeLabel(false)">{{ text('正常', 'Normal') }}</Button>
      <AnnotationHelp :label="text('正常标签说明', 'Normal label help')" :content="text('切换为正常会清除缺陷区域。', 'Switching to normal clears defect regions.')" />
      <Button size="sm" :variant="draft.is_anomalous === true ? 'primary' : 'secondary'" :aria-pressed="draft.is_anomalous === true" :disabled="!editable" @click="changeLabel(true)">{{ text('异常', 'Anomaly') }}</Button>
      <span class="annotation-muted">{{ text('缺陷区域', 'Defect regions') }} {{ draft.objects.length }} · {{ required ? text('必填', 'Required') : text('可选', 'Optional') }}</span>
      <span v-if="required && draft.is_anomalous && !draft.objects.length" class="annotation-muted" role="status">{{ text('缺少必填的缺陷区域。', 'A required defect region is missing.') }}</span>
      <span class="grow" />
      <AnnotationRangeSlider
        v-model="opacity"
        :min="0"
        :max="100"
        :step="5"
        :label="text('透明度', 'Opacity')"
        unit="%"
      />
    </div>
    <div v-if="tool === 'polygon' || polygonError" class="ann-context-bar">
      <Select v-if="tool === 'polygon'" v-model="category" floating :options="options" :aria-label="text('缺陷类别', 'Defect class')" />
      <Button v-if="polygon.length" size="sm" :disabled="polygon.length < 3" @click="finishPolygon">{{ text('完成区域', 'Finish region') }}</Button>
      <Button v-if="polygon.length" size="sm" @click="cancelPolygon">{{ text('取消绘制', 'Cancel drawing') }}</Button>
      <span v-if="polygonError" role="alert">{{ polygonError }}</span>
    </div>
    <div class="anomaly-stage">
      <div class="anomaly-rail" role="toolbar" :aria-label="text('缺陷区域工具', 'Defect region tools')">
        <button type="button" :aria-label="text('编辑区域', 'Edit region')" :title="text('编辑区域', 'Edit region')" :aria-pressed="tool === 'select'" @click="chooseTool('select')"><MousePointer2 :size="16" /></button>
        <button type="button" :aria-label="text('绘制多边形', 'Draw polygon')" :title="text('绘制多边形', 'Draw polygon')" :aria-pressed="tool === 'polygon'" :disabled="!editable || draft.is_anomalous !== true || !options.length" @click="chooseTool('polygon')"><Pentagon :size="16" /></button>
        <button type="button" :aria-label="text('平移', 'Pan')" :title="text('平移', 'Pan')" :aria-pressed="tool === 'pan'" @click="chooseTool('pan')"><Hand :size="16" /></button>
        <button type="button" :aria-label="text('放大', 'Zoom in')" :title="text('放大', 'Zoom in')" @click="viewport.zoomIn()"><ZoomIn :size="16" /></button>
        <button type="button" :aria-label="text('缩小', 'Zoom out')" :title="text('缩小', 'Zoom out')" @click="viewport.zoomOut()"><ZoomOut :size="16" /></button>
        <button type="button" :aria-label="text('适应窗口', 'Fit view')" :title="text('适应窗口', 'Fit view')" @click="viewport.fitImage()"><Scan :size="16" /></button>
        <button type="button" :aria-label="text('切换十字准星 (X)', 'Crosshair (X)')" :title="text('切换十字准星 (X)', 'Crosshair (X)')" :aria-pressed="showCrosshair" @click="emit('toggleCrosshair')"><Crosshair :size="16" /></button>
        <button type="button" :aria-label="text('复制所选 (Ctrl+D)', 'Duplicate (Ctrl+D)')" :title="text('复制所选 (Ctrl+D)', 'Duplicate (Ctrl+D)')" :disabled="!editable || !selected || lockedSet.has(selected)" @click="emit('duplicateSelected')"><Copy :size="16" /></button>
        <button type="button" :aria-label="text('删除对象', 'Delete object')" :title="text('删除对象', 'Delete object')" :disabled="!editable || !selected || lockedSet.has(selected)" @click="emit('deleteSelected')"><Trash2 :size="16" /></button>
      </div>
    <div ref="viewportRef" class="anomaly-viewport" @wheel.prevent="viewport.handleWheel">
      <canvas ref="canvas" tabindex="0" :aria-label="sample.file_name" @pointerdown="pointerDown" @pointermove="moveVertex" @pointerup="finishVertex" @pointerleave="hoverPoint = null"
        @pointercancel="cancelPolygon" @dblclick="finishPolygon" @keydown.enter.prevent="finishPolygon" @keydown.esc.stop.prevent="cancelPolygon" />
      <InlineError v-if="imageError" class="anomaly-viewport__error" :message="imageError" />
    </div>
    </div>
    <ConfirmDialog v-if="confirmNormal" :title="text('设为正常样本？','Mark the image as normal?')"
      :message="text(`这会清除当前样本的 ${draft.objects.length} 个缺陷区域。`, `This clears the ${draft.objects.length} defect region(s) in the current image.`)"
      :confirm-label="text('清除并设为正常','Clear and mark normal')" :cancel-label="text('取消','Cancel')" @confirm="applyLabel(false)" @cancel="confirmNormal = false" />
  </div>
</template>

<style scoped>
.anomaly-editor-tools { display: flex; flex-direction: column; flex: 1; gap: 8px; min-width: 0; min-height: 0; }
.anomaly-stage { display: flex; flex: 1; min-height: 0; gap: 8px; }
.anomaly-rail { align-self: start; display: grid; gap: 2px; padding: 3px; flex: 0 0 auto; max-height: 100%; overflow-y: auto; scrollbar-width: thin; box-sizing: border-box; border: 1px solid var(--am-border); border-radius: var(--am-radius-md); background: var(--am-surface); }
.anomaly-rail button { display: grid; place-items: center; width: 31px; height: 31px; padding: 0; color: var(--am-text); background: transparent; border: 1px solid transparent; border-radius: var(--am-radius-sm); cursor: pointer; }
.anomaly-rail button:hover:enabled, .anomaly-rail button[aria-pressed=true] { background: var(--am-brand-soft); color: var(--am-brand-primary); }
.anomaly-rail button:disabled { opacity: .4; cursor: default; }
.anomaly-viewport { border-radius: var(--am-radius-md); position: relative; flex: 1; min-width: 0; min-height: 0; overflow: hidden; border: 1px solid var(--am-border); background: var(--am-page); }
.anomaly-viewport canvas { display: block; width: 100%; height: 100%; touch-action: none; }
.anomaly-viewport__error { position: absolute; inset: 8px auto auto 8px; }
</style>
