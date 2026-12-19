<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import {
  Brush,
  Copy,
  Crosshair,
  Eraser,
  Hand,
  Lasso,
  MousePointer2,
  Pentagon,
  Scan,
  Trash2,
  ZoomIn,
  ZoomOut,
} from '@lucide/vue'
import Button from '@/shared/ui/components/Button.vue'
import Select from '@/shared/ui/components/Select.vue'
import ConfirmDialog from '@/shared/ui/components/ConfirmDialog.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import { useImageViewerViewport } from '@/shared/ui/image-viewer/useImageViewerViewport'
import AnnotationHelp from './AnnotationHelp.vue'
import AnnotationRangeSlider from './AnnotationRangeSlider.vue'
import { useAnnotationText } from '../composables/useAnnotationText'
import { getImage, type AnnotationObject, type AnnotationSample, type Category, type Draft } from '../services/annotation.service'
import {
  describeInstanceMask,
  fillPolygonMask,
  instancePixels,
  rasterInstance,
  roundCoord,
  splitConnectedComponents,
  type InstanceVertex,
} from '../services/instance-mask'
import { paintMask, type Pixel, type PixelBounds } from '../services/semantic-mask'

type Point = [number, number]
export type AnomalyTool = 'brush' | 'erase' | 'lasso' | 'polygon' | 'select' | 'pan'

type PaintTarget = {
  isNew: boolean
  object: AnnotationObject
  pixels: Uint8Array
}

type BrushStrokeState = {
  pointerId: number
  isNew: boolean
  object: AnnotationObject
  basePixels: Uint8Array
  pixels: Uint8Array
  previewCanvas: HTMLCanvasElement
  color: string
  startPixel: Pixel
  previousPixel: Pixel
  changed: boolean
}

type EraseTarget = {
  object: AnnotationObject
  pixels: Uint8Array
  previewCanvas: HTMLCanvasElement
  color: string
  changed: boolean
}

type EraseStrokeState = {
  pointerId: number
  targets: EraseTarget[]
  previousPixel: Pixel
}

type LassoStrokeState = {
  pointerId: number
  target: PaintTarget
  color: string
  points: Point[]
}

const BRUSH_PRESETS = [4, 12, 24, 48] as const
const EMPTY_LOCKED: ReadonlySet<number> = new Set()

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
const emit = defineEmits<{
  change: [draft: Draft]
  select: [objectId: string | null]
  scale: [value: number]
  toggleCrosshair: []
  duplicateSelected: []
  deleteSelected: []
}>()
const selectedVertex = defineModel<InstanceVertex | null>('vertex', { default: null })
const { text } = useAnnotationText()
const viewportRef = ref<HTMLElement | null>(null)
const canvas = ref<HTMLCanvasElement | null>(null)
const viewport = useImageViewerViewport({
  viewportRef,
  imageWidth: computed(() => props.sample.width),
  imageHeight: computed(() => props.sample.height),
  keepFitOnResize: true,
  maxFitScale: 4,
})
const image = ref<HTMLImageElement | null>(null)
const editable = computed(() => !props.readonly && props.draft.disposition !== 'skipped')
const options = computed(() => props.categories.filter(c => c.enabled).map(c => ({ value: c.id, label: c.name })))
const canDraw = computed(() => editable.value && props.draft.is_anomalous !== false && options.value.length > 0)
const lockedSet = computed(() => new Set(props.lockedIds ?? []))
const hiddenSet = computed(() => new Set(props.hiddenIds ?? []))
const canErase = computed(() =>
  editable.value && props.draft.objects.some(obj => !lockedSet.value.has(obj.id) && !hiddenSet.value.has(obj.id)),
)

const tool = ref<AnomalyTool>(canDraw.value ? 'brush' : 'select')
const preferredDrawTool = ref<AnomalyTool>('brush')
const forcedSelectForNormal = ref(!canDraw.value && editable.value && props.draft.is_anomalous === false)
const polygon = ref<Point[]>([])
const opacity = ref(50)
const brushDiameter = ref(16)
const brushNewRegion = ref(false)
const confirmNormal = ref(false)
const imageError = ref('')
const toolNotice = ref('')
const hoverPoint = ref<Point | null>(null)
const hoverInImage = ref(false)
const category = ref(0)

const rleCache = new WeakMap<AnnotationObject, { color: string; canvas: HTMLCanvasElement }>()
const rleBboxCache = new WeakMap<AnnotationObject, [number, number, number, number] | null>()
let url = ''
let paintFrame = 0
let toolBeforeTempPan: AnomalyTool | null = null
let lastBrushPoint: Pixel | null = null
let lastBrushObjectId: string | null = null
let pendingBrushCommit: { id: string; countsKey: string } | null = null
let vertex: { object: string; polygon: number; offset: number; point: Point; start: Point } | null = null
let activeBrush: BrushStrokeState | null = null
let activeErase: EraseStrokeState | null = null
let activeLasso: LassoStrokeState | null = null

const activeColor = computed(() => props.categories.find(c => c.id === category.value)?.color ?? '#ff8230')
const isBrushLikeTool = computed(() => tool.value === 'brush' || tool.value === 'erase')
const showContextToolsBar = computed(() =>
  editable.value && (['brush', 'erase', 'lasso', 'polygon'].includes(tool.value) || Boolean(toolNotice.value)),
)
const toolHelpContent = computed(() => {
  if (tool.value === 'brush') {
    return text(
      '按住左键涂抹瑕疵；按住 Shift 点击或拖动可拉直线划痕；关闭「新建独立区域」时续画到当前选中的同类别区域。',
      'Drag to paint defects; hold Shift to draw straight scratches; uncheck "New region" to continue painting the selected same-class region.',
    )
  }
  if (tool.value === 'erase') {
    return props.selected
      ? text('当前仅擦除选中区域；像素擦空后自动移除该对象（可 Ctrl+Z 撤销）。', 'Erasing selected region only; emptied objects are removed automatically (Ctrl+Z to undo).')
      : text('未选中区域时将擦除画布上全部未锁定可见区域；像素擦空后自动移除。', 'With no selection, erases across all unlocked visible regions; emptied objects are removed automatically.')
  }
  if (tool.value === 'lasso') {
    return text('按住左键自由圈选瑕疵范围，松手后自动闭合填充为像素掩膜。', 'Hold left mouse button to encircle a defect and release to fill its mask.')
  }
  if (tool.value === 'polygon') {
    return text('逐点点击绘制规则多边形轮廓，双击或按 Enter 闭合，Esc 取消绘制。', 'Click to add vertices, double-click or press Enter to close, Esc to cancel.')
  }
  return ''
})

watch(options, values => {
  if (!values.some(option => option.value === category.value)) category.value = values[0]?.value ?? 0
}, { immediate: true })

watch(
  [() => props.job, () => props.sample.id],
  async ([nextJob, nextSampleId], [prevJob, prevSampleId], onCleanup) => {
    if (image.value && nextJob === prevJob && nextSampleId === prevSampleId && url) return
    const request = new AbortController()
    onCleanup(() => request.abort())
    imageError.value = ''
    confirmNormal.value = false
    selectedVertex.value = null
    lastBrushPoint = null
    lastBrushObjectId = null
    pendingBrushCommit = null
    cancelTransientInteractions()
    if (props.draft.is_anomalous === false && ['brush', 'erase', 'lasso', 'polygon'].includes(tool.value)) {
      forcedSelectForNormal.value = true
      tool.value = 'select'
    } else if (props.draft.is_anomalous !== false && forcedSelectForNormal.value && canDraw.value && tool.value === 'select') {
      forcedSelectForNormal.value = false
      tool.value = preferredDrawTool.value
    }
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
  },
  { immediate: true },
)

watch(
  [
    () => props.draft,
    () => props.selected,
    () => props.lockedIds,
    () => props.hiddenIds,
    () => props.showCrosshair,
    selectedVertex,
    hoverPoint,
    hoverInImage,
    opacity,
    brushDiameter,
    tool,
    category,
    polygon,
    viewport.scale,
    viewport.offsetX,
    viewport.offsetY,
    viewport.viewportWidth,
    viewport.viewportHeight,
  ],
  () => {
    schedulePaint()
    emit('scale', viewport.scale.value)
  },
  { flush: 'post' },
)

watch(
  () => props.draft,
  nextDraft => {
    if (pendingBrushCommit) {
      const target = nextDraft.objects.find(o => o.id === pendingBrushCommit!.id)
      const counts = target?.rle?.counts ?? []
      const countsKey = `${counts.length}:${counts[0] ?? 0}:${counts[Math.floor(counts.length / 2)] ?? 0}:${counts[counts.length - 1] ?? 0}`
      if (target && countsKey === pendingBrushCommit.countsKey) {
        pendingBrushCommit = null
        return
      }
      pendingBrushCommit = null
    }
    lastBrushPoint = null
    lastBrushObjectId = null
  },
  { flush: 'sync' },
)

watch(
  () => props.draft.is_anomalous,
  value => {
    if (value === false) {
      if (['brush', 'erase', 'lasso', 'polygon'].includes(tool.value)) {
        forcedSelectForNormal.value = true
      }
      chooseTool('select', false)
    } else if (forcedSelectForNormal.value && canDraw.value && tool.value === 'select') {
      forcedSelectForNormal.value = false
      chooseTool(preferredDrawTool.value, false)
    }
  },
)

watch(canErase, available => {
  if (!available && tool.value === 'erase') {
    tool.value = canDraw.value ? preferredDrawTool.value : 'select'
  }
})

watch(
  () => props.selected,
  nextSelected => {
    selectedVertex.value = null
    vertex = null
    if (nextSelected !== lastBrushObjectId) {
      lastBrushPoint = null
      lastBrushObjectId = null
    }
    const obj = props.draft.objects.find(o => o.id === props.selected)
    if (obj && options.value.some(opt => opt.value === obj.category_id)) {
      category.value = obj.category_id
    }
  },
)

onBeforeUnmount(() => {
  if (paintFrame) cancelAnimationFrame(paintFrame)
  if (url) URL.revokeObjectURL(url)
})

function schedulePaint() {
  if (typeof requestAnimationFrame !== 'function') {
    paint()
    return
  }
  if (paintFrame) return
  paintFrame = requestAnimationFrame(() => {
    paintFrame = 0
    paint()
  })
}

function parseHexColor(color: string): [number, number, number] {
  const clean = color.replace('#', '')
  const hex = clean.length === 3 ? clean.split('').map(c => c + c).join('') : clean
  const num = Number.parseInt(hex, 16)
  if (!Number.isFinite(num)) return [255, 130, 48]
  return [(num >> 16) & 255, (num >> 8) & 255, num & 255]
}

function renderPixelsToCanvas(
  targetCanvas: HTMLCanvasElement,
  pixels: Uint8Array,
  color: string,
  bounds?: PixelBounds,
) {
  const ctx = targetCanvas.getContext('2d')
  if (!ctx) return
  const width = targetCanvas.width
  const height = targetCanvas.height
  const rect = bounds ?? { x: 0, y: 0, width, height }
  if (rect.width <= 0 || rect.height <= 0) return
  const block = ctx.createImageData(rect.width, rect.height)
  const [r, g, b] = parseHexColor(color)
  for (let y = 0; y < rect.height; y++) {
    const srcRow = (rect.y + y) * width + rect.x
    const dstRow = y * rect.width
    for (let x = 0; x < rect.width; x++) {
      if (!pixels[srcRow + x]) continue
      const off = (dstRow + x) * 4
      block.data[off] = r
      block.data[off + 1] = g
      block.data[off + 2] = b
      block.data[off + 3] = 255
    }
  }
  ctx.putImageData(block, rect.x, rect.y)
}

function createMaskPreviewCanvas(pixels: Uint8Array, width: number, height: number, color: string): HTMLCanvasElement {
  const surface = document.createElement('canvas')
  surface.width = width
  surface.height = height
  renderPixelsToCanvas(surface, pixels, color)
  return surface
}

function changeLabel(value: boolean) {
  if (!editable.value || props.draft.is_anomalous === value) return
  if (!value && props.draft.objects.length) {
    confirmNormal.value = true
    return
  }
  applyLabel(value)
}

function applyLabel(value: boolean) {
  confirmNormal.value = false
  if (!editable.value) return
  emit('change', { ...props.draft, is_anomalous: value, objects: value ? props.draft.objects : [] })
  if (value) {
    forcedSelectForNormal.value = false
    chooseTool(preferredDrawTool.value, false)
  } else {
    if (['brush', 'erase', 'lasso', 'polygon'].includes(tool.value)) {
      forcedSelectForNormal.value = true
    }
    chooseTool('select', false)
    emit('select', null)
  }
}

function chooseTool(value: AnomalyTool, recordPreference = true) {
  if (['brush', 'lasso', 'polygon'].includes(value) && !canDraw.value) return
  if (value === 'erase' && !canErase.value) return
  if (recordPreference) {
    if (['brush', 'lasso', 'polygon'].includes(value)) {
      preferredDrawTool.value = value
    }
    forcedSelectForNormal.value = false
  }
  tool.value = value
  toolBeforeTempPan = null
  cancelTransientInteractions()
}

function setTool(value: AnomalyTool) {
  chooseTool(value)
}

function startTempPan() {
  if (activeBrush || activeErase || activeLasso || vertex) return
  if (tool.value !== 'pan') {
    toolBeforeTempPan = tool.value
    tool.value = 'pan'
  }
}

function endTempPan() {
  if (toolBeforeTempPan) {
    tool.value = toolBeforeTempPan
    toolBeforeTempPan = null
  }
}

function adjustBrushDiameter(delta: number) {
  brushDiameter.value = Math.max(1, Math.min(128, Math.round(brushDiameter.value + delta)))
}

function setCategory(categoryId: number) {
  if (options.value.some(opt => opt.value === categoryId)) {
    category.value = categoryId
  }
}

function cancelTransientInteractions() {
  polygon.value = []
  vertex = null
  activeBrush = null
  activeErase = null
  activeLasso = null
  toolNotice.value = ''
  schedulePaint()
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
  if (!canDraw.value || polygon.value.length < 3) return
  const coordinates = polygon.value.flat().map(roundCoord)
  if (area(coordinates) <= 0.001) {
    toolNotice.value = text('区域面积必须大于零。', 'The region must have a nonzero area.')
    return
  }
  const object: AnnotationObject = {
    id: crypto.randomUUID(),
    category_id: category.value,
    bbox: null,
    polygons: [coordinates],
    holes: [],
    rle: null,
    keypoints: [],
    rotation: 0,
  }
  emit('change', { ...props.draft, is_anomalous: true, objects: [...props.draft.objects, object] })
  emit('select', object.id)
  polygon.value = []
  toolNotice.value = ''
}

function imagePoint(event: PointerEvent): Point {
  const rect = canvas.value!.getBoundingClientRect()
  const origin = viewport.sourceToViewport(0, 0)
  return [
    (event.clientX - rect.left - origin.x) / viewport.scale.value,
    (event.clientY - rect.top - origin.y) / viewport.scale.value,
  ]
}

function clampPixel(point: Point): Pixel {
  return {
    x: Math.max(0, Math.min(props.sample.width - 1, Math.floor(point[0]))),
    y: Math.max(0, Math.min(props.sample.height - 1, Math.floor(point[1]))),
  }
}

function isInsideImage(point: Point): boolean {
  return point[0] >= 0 && point[1] >= 0 && point[0] <= props.sample.width && point[1] <= props.sample.height
}

function contains(coordinates: number[], [x, y]: Point) {
  let inside = false
  for (let i = 0, j = coordinates.length - 2; i < coordinates.length; j = i, i += 2) {
    const px = coordinates[i]!, py = coordinates[i + 1]!, qx = coordinates[j]!, qy = coordinates[j + 1]!
    if ((py > y) !== (qy > y) && x < ((qx - px) * (y - py)) / (qy - py) + px) inside = !inside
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

function resolvePaintTarget(): PaintTarget | null {
  const { width, height } = props.sample
  if (!brushNewRegion.value && props.selected) {
    const selectedObj = props.draft.objects.find(o => o.id === props.selected)
    if (selectedObj) {
      if (lockedSet.value.has(selectedObj.id)) {
        toolNotice.value = text(
          '当前选中区域已锁定，请解锁或切换到「新建独立区域」再涂抹。',
          'Selected region is locked. Unlock it or switch to New region mode.',
        )
        return null
      }
      if (!hiddenSet.value.has(selectedObj.id) && selectedObj.category_id === category.value) {
        return {
          isNew: false,
          object: selectedObj,
          pixels: instancePixels(selectedObj, width, height),
        }
      }
    }
  }
  return {
    isNew: true,
    object: {
      id: crypto.randomUUID(),
      category_id: category.value,
      bbox: null,
      polygons: [],
      holes: [],
      rle: null,
      keypoints: [],
      rotation: 0,
    },
    pixels: new Uint8Array(width * height),
  }
}

function colorForCategory(categoryId: number): string {
  return props.categories.find(c => c.id === categoryId)?.color ?? '#ff8230'
}

function pointerDown(event: PointerEvent) {
  if (event.button !== 0 || !image.value) return
  if (tool.value === 'pan') {
    viewport.startPan(event)
    return
  }
  canvas.value?.focus({ preventScroll: true })
  const point = imagePoint(event)
  toolNotice.value = ''

  // 1. Brush tool (Option A ownership + Shift straight-line scratch)
  if (tool.value === 'brush' && canDraw.value) {
    if (!isInsideImage(point)) return
    const target = resolvePaintTarget()
    if (!target) return
    const { width, height } = props.sample
    const curPixel = clampPixel(point)
    const basePixels = target.pixels.slice()
    const color = colorForCategory(target.object.category_id)
    const previewCanvas = createMaskPreviewCanvas(target.pixels, width, height, color)
    const anchorPixel = event.shiftKey && lastBrushPoint && !target.isNew ? lastBrushPoint : curPixel
    const bounds = paintMask(target.pixels, width, height, anchorPixel, curPixel, brushDiameter.value, 1, EMPTY_LOCKED)
    if (bounds) renderPixelsToCanvas(previewCanvas, target.pixels, color, bounds)
    activeBrush = {
      pointerId: event.pointerId,
      isNew: target.isNew,
      object: target.object,
      basePixels,
      pixels: target.pixels,
      previewCanvas,
      color,
      startPixel: anchorPixel,
      previousPixel: curPixel,
      changed: Boolean(bounds),
    }
    canvas.value?.setPointerCapture(event.pointerId)
    schedulePaint()
    return
  }

  // 2. Eraser tool (Option A scope: selected object only, or all unlocked visible objects when unselected)
  if (tool.value === 'erase' && canErase.value) {
    if (!isInsideImage(point)) return
    let targetObjects: AnnotationObject[] = []
    if (props.selected) {
      const selectedObj = props.draft.objects.find(o => o.id === props.selected)
      if (selectedObj && lockedSet.value.has(selectedObj.id)) {
        toolNotice.value = text('当前选中区域已锁定，解锁后再擦除。', 'Selected region is locked. Unlock before erasing.')
        return
      }
      if (selectedObj && !hiddenSet.value.has(selectedObj.id)) {
        targetObjects = [selectedObj]
      }
    } else {
      targetObjects = props.draft.objects.filter(
        o => !lockedSet.value.has(o.id) && !hiddenSet.value.has(o.id),
      )
    }
    if (!targetObjects.length) return
    const { width, height } = props.sample
    const curPixel = clampPixel(point)
    const targets: EraseTarget[] = targetObjects.map(obj => {
      const pixels = instancePixels(obj, width, height)
      const color = colorForCategory(obj.category_id)
      const previewCanvas = createMaskPreviewCanvas(pixels, width, height, color)
      const bounds = paintMask(pixels, width, height, curPixel, curPixel, brushDiameter.value, 0, EMPTY_LOCKED)
      if (bounds) renderPixelsToCanvas(previewCanvas, pixels, color, bounds)
      return { object: obj, pixels, previewCanvas, color, changed: Boolean(bounds) }
    })
    activeErase = { pointerId: event.pointerId, targets, previousPixel: curPixel }
    canvas.value?.setPointerCapture(event.pointerId)
    schedulePaint()
    return
  }

  // 3. Freehand lasso fill tool
  if (tool.value === 'lasso' && canDraw.value) {
    if (!isInsideImage(point)) return
    const target = resolvePaintTarget()
    if (!target) return
    const clamped: Point = [
      Math.max(0, Math.min(props.sample.width, point[0])),
      Math.max(0, Math.min(props.sample.height, point[1])),
    ]
    activeLasso = {
      pointerId: event.pointerId,
      target,
      color: colorForCategory(target.object.category_id),
      points: [clamped],
    }
    canvas.value?.setPointerCapture(event.pointerId)
    schedulePaint()
    return
  }

  // 4. Polygon drawing tool
  if (tool.value === 'polygon' && canDraw.value) {
    if (!isInsideImage(point)) return
    const rounded: Point = [roundCoord(point[0]), roundCoord(point[1])]
    const last = polygon.value.at(-1)
    if (!last || Math.hypot(rounded[0] - last[0], rounded[1] - last[1]) > 0.1) {
      polygon.value = [...polygon.value, rounded]
    }
    return
  }

  // 5. Select / drag polygon vertex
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
  const hit = [...props.draft.objects].reverse().find(
    object =>
      !hiddenSet.value.has(object.id) &&
      (object.polygons.some(coordinates => contains(coordinates, point)) ||
        (object.rle && isPixel && maskContains(object.rle, x, y))),
  )
  emit('select', hit?.id ?? null)
}

function pointerMove(event: PointerEvent) {
  if (!image.value) return
  const pt = imagePoint(event)
  hoverInImage.value = isInsideImage(pt)
  hoverPoint.value = [
    Math.max(0, Math.min(props.sample.width, pt[0])),
    Math.max(0, Math.min(props.sample.height, pt[1])),
  ]

  if (activeBrush?.pointerId === event.pointerId) {
    const { width, height } = props.sample
    const curPixel = clampPixel(pt)
    if (event.shiftKey) {
      activeBrush.pixels.set(activeBrush.basePixels)
      const bounds = paintMask(
        activeBrush.pixels,
        width,
        height,
        activeBrush.startPixel,
        curPixel,
        brushDiameter.value,
        1,
        EMPTY_LOCKED,
      )
      renderPixelsToCanvas(activeBrush.previewCanvas, activeBrush.pixels, activeBrush.color)
      activeBrush.changed = Boolean(bounds) || activeBrush.changed
    } else {
      const bounds = paintMask(
        activeBrush.pixels,
        width,
        height,
        activeBrush.previousPixel,
        curPixel,
        brushDiameter.value,
        1,
        EMPTY_LOCKED,
      )
      if (bounds) {
        renderPixelsToCanvas(activeBrush.previewCanvas, activeBrush.pixels, activeBrush.color, bounds)
        activeBrush.changed = true
      }
    }
    activeBrush.previousPixel = curPixel
    schedulePaint()
    return
  }

  if (activeErase?.pointerId === event.pointerId) {
    const { width, height } = props.sample
    const curPixel = clampPixel(pt)
    for (const target of activeErase.targets) {
      const bounds = paintMask(
        target.pixels,
        width,
        height,
        activeErase.previousPixel,
        curPixel,
        brushDiameter.value,
        0,
        EMPTY_LOCKED,
      )
      if (bounds) {
        renderPixelsToCanvas(target.previewCanvas, target.pixels, target.color, bounds)
        target.changed = true
      }
    }
    activeErase.previousPixel = curPixel
    schedulePaint()
    return
  }

  if (activeLasso?.pointerId === event.pointerId) {
    const clamped: Point = [
      Math.max(0, Math.min(props.sample.width, pt[0])),
      Math.max(0, Math.min(props.sample.height, pt[1])),
    ]
    const last = activeLasso.points.at(-1)
    if (!last || Math.hypot(clamped[0] - last[0], clamped[1] - last[1]) * viewport.scale.value >= 1.5) {
      activeLasso.points.push(clamped)
      schedulePaint()
    }
    return
  }

  if (!vertex) return
  vertex.point = [
    roundCoord(Math.max(0, Math.min(pt[0], props.sample.width))),
    roundCoord(Math.max(0, Math.min(pt[1], props.sample.height))),
  ]
  schedulePaint()
}

function pointerUp(event: PointerEvent) {
  // 1. Finish brush stroke
  if (activeBrush?.pointerId === event.pointerId) {
    const stroke = activeBrush
    activeBrush = null
    if (stroke.changed && stroke.pixels.includes(1)) {
      const encoded = rasterInstance(stroke.object, stroke.pixels, props.sample.width, props.sample.height)
      const counts = encoded.rle?.counts ?? []
      pendingBrushCommit = {
        id: encoded.id,
        countsKey: `${counts.length}:${counts[0] ?? 0}:${counts[Math.floor(counts.length / 2)] ?? 0}:${counts[counts.length - 1] ?? 0}`,
      }
      lastBrushPoint = stroke.previousPixel
      lastBrushObjectId = encoded.id
      const nextObjects = stroke.isNew
        ? [...props.draft.objects, encoded]
        : props.draft.objects.map(obj => (obj.id === encoded.id ? encoded : obj))
      emit('change', { ...props.draft, is_anomalous: true, objects: nextObjects })
      emit('select', encoded.id)
    }
    schedulePaint()
    return
  }

  // 2. Finish erase stroke (auto-remove emptied objects)
  if (activeErase?.pointerId === event.pointerId) {
    const stroke = activeErase
    activeErase = null
    const changedMap = new Map(stroke.targets.filter(t => t.changed).map(t => [t.object.id, t]))
    if (changedMap.size > 0) {
      const nextObjects: AnnotationObject[] = []
      let selectedRemoved = false
      for (const obj of props.draft.objects) {
        const edited = changedMap.get(obj.id)
        if (!edited) {
          nextObjects.push(obj)
          continue
        }
        if (edited.pixels.includes(1)) {
          nextObjects.push(rasterInstance(obj, edited.pixels, props.sample.width, props.sample.height))
        } else if (obj.id === props.selected) {
          selectedRemoved = true
        }
      }
      emit('change', { ...props.draft, objects: nextObjects })
      if (selectedRemoved) emit('select', null)
    }
    schedulePaint()
    return
  }

  // 3. Finish lasso fill
  if (activeLasso?.pointerId === event.pointerId) {
    const stroke = activeLasso
    activeLasso = null
    if (stroke.points.length >= 3) {
      const ring = stroke.points.flat()
      const changed = fillPolygonMask(stroke.target.pixels, props.sample.width, props.sample.height, ring, 1)
      if (changed && stroke.target.pixels.includes(1)) {
        const encoded = rasterInstance(
          stroke.target.object,
          stroke.target.pixels,
          props.sample.width,
          props.sample.height,
        )
        const nextObjects = stroke.target.isNew
          ? [...props.draft.objects, encoded]
          : props.draft.objects.map(obj => (obj.id === encoded.id ? encoded : obj))
        emit('change', { ...props.draft, is_anomalous: true, objects: nextObjects })
        emit('select', encoded.id)
      }
    }
    schedulePaint()
    return
  }

  // 4. Finish polygon vertex drag
  const edit = vertex
  vertex = null
  if (!edit || !editable.value || Math.hypot(edit.point[0] - edit.start[0], edit.point[1] - edit.start[1]) < 0.01) {
    schedulePaint()
    return
  }
  const source = props.draft.objects.find(object => object.id === edit.object)
  const original = source?.polygons[edit.polygon]
  if (!source || !original) return
  const points = [...original]
  points.splice(edit.offset, 2, roundCoord(edit.point[0]), roundCoord(edit.point[1]))
  replaceRing(source, edit.polygon, points)
}

function pointerLeave() {
  hoverPoint.value = null
  hoverInImage.value = false
}

function changeVertex(address: InstanceVertex, axis: 0 | 1, value: number) {
  if (!Number.isFinite(value)) return
  const source = props.draft.objects.find(object => object.id === props.selected)
  const original = source?.polygons[address.ring]
  const max = axis === 0 ? props.sample.width : props.sample.height
  const rounded = roundCoord(value)
  if (
    !source ||
    !original ||
    address.hole ||
    address.index >= original.length ||
    !Number.isFinite(rounded) ||
    rounded < 0 ||
    rounded > max ||
    original[address.index + axis] === rounded
  ) {
    return
  }
  const points = [...original]
  points[address.index + axis] = rounded
  replaceRing(source, address.ring, points)
}

function replaceRing(source: AnnotationObject, ring: number, points: number[]) {
  if (!editable.value || lockedSet.value.has(source.id) || hiddenSet.value.has(source.id) || area(points) <= 0.001) {
    schedulePaint()
    return
  }
  const rounded = points.map(roundCoord)
  const polygons = source.polygons.map((coordinates, index) => (index === ring ? rounded : coordinates))
  emit('change', {
    ...props.draft,
    objects: props.draft.objects.map(object => (object.id === source.id ? { ...source, polygons } : object)),
  })
}

function splitSelectedRegion() {
  if (!editable.value || !props.selected || lockedSet.value.has(props.selected)) return
  const target = props.draft.objects.find(o => o.id === props.selected)
  if (!target) return
  const { width, height } = props.sample
  const components = splitConnectedComponents(instancePixels(target, width, height), width, height)
  if (components.length <= 1) return
  const replacements = components.map((pixels, idx) =>
    rasterInstance(
      idx === 0 ? target : { ...target, id: crypto.randomUUID() },
      pixels,
      width,
      height,
    ),
  )
  const nextObjects: AnnotationObject[] = []
  for (const obj of props.draft.objects) {
    if (obj.id === target.id) nextObjects.push(...replacements)
    else nextObjects.push(obj)
  }
  emit('change', { ...props.draft, objects: nextObjects })
  emit('select', replacements[0]!.id)
}

function mergeSameClassRegions() {
  if (!editable.value || !props.selected || lockedSet.value.has(props.selected)) return
  const target = props.draft.objects.find(o => o.id === props.selected)
  if (!target) return
  const peers = props.draft.objects.filter(
    o => o.id !== target.id && o.category_id === target.category_id && !lockedSet.value.has(o.id),
  )
  if (!peers.length) return
  const { width, height } = props.sample
  const union = instancePixels(target, width, height)
  for (const peer of peers) {
    const peerPixels = instancePixels(peer, width, height)
    for (let i = 0; i < union.length; i++) {
      if (peerPixels[i]) union[i] = 1
    }
  }
  const peerIds = new Set(peers.map(p => p.id))
  const merged = rasterInstance(target, union, width, height)
  const nextObjects = props.draft.objects
    .filter(o => !peerIds.has(o.id))
    .map(o => (o.id === target.id ? merged : o))
  emit('change', { ...props.draft, objects: nextObjects })
  emit('select', merged.id)
}

function rleImage(object: AnnotationObject, color: string) {
  const cached = rleCache.get(object)
  if (cached && cached.color === color) return cached.canvas
  if (!object.rle) return undefined
  const result = document.createElement('canvas')
  const [height, width] = object.rle.size
  result.width = width
  result.height = height
  const ctx = result.getContext('2d')
  if (!ctx) return undefined
  ctx.fillStyle = color
  let position = 0
  object.rle.counts.forEach((count, index) => {
    const end = position + count
    while (index % 2 && position < end) {
      const y = position % height
      const length = Math.min(end - position, height - y)
      ctx.fillRect(Math.floor(position / height), y, 1, length)
      position += length
    }
    position = end
  })
  rleCache.set(object, { color, canvas: result })
  return result
}

function rleBbox(object: AnnotationObject): [number, number, number, number] | null {
  if (rleBboxCache.has(object)) return rleBboxCache.get(object) ?? null
  if (!object.rle) return null
  const bbox = describeInstanceMask(object, props.sample.width, props.sample.height).bbox
  rleBboxCache.set(object, bbox)
  return bbox
}

function paint() {
  const surface = canvas.value
  if (!surface) return
  const width = viewport.viewportWidth.value
  const height = viewport.viewportHeight.value
  const ratio = window.devicePixelRatio || 1
  surface.width = Math.round(width * ratio)
  surface.height = Math.round(height * ratio)
  const ctx = surface.getContext('2d')
  if (!ctx || !image.value) return
  ctx.scale(ratio, ratio)
  const origin = viewport.sourceToViewport(0, 0)
  const scale = viewport.scale.value
  const drawW = props.sample.width * scale
  const drawH = props.sample.height * scale
  ctx.drawImage(image.value, origin.x, origin.y, drawW, drawH)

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

  const activeEraseMap = activeErase
    ? new Map(activeErase.targets.map(t => [t.object.id, t]))
    : null

  for (const object of props.draft.objects) {
    if (hiddenSet.value.has(object.id)) continue
    if (activeBrush && !activeBrush.isNew && activeBrush.object.id === object.id) {
      ctx.save()
      ctx.imageSmoothingEnabled = scale < 1
      ctx.globalAlpha = opacity.value / 100
      ctx.drawImage(activeBrush.previewCanvas, origin.x, origin.y, drawW, drawH)
      ctx.restore()
      continue
    }
    const erasePreview = activeEraseMap?.get(object.id)
    if (erasePreview) {
      ctx.save()
      ctx.imageSmoothingEnabled = scale < 1
      ctx.globalAlpha = opacity.value / 100
      ctx.drawImage(erasePreview.previewCanvas, origin.x, origin.y, drawW, drawH)
      ctx.restore()
      continue
    }
    const cat = props.categories.find(candidate => candidate.id === object.category_id)
    const color = cat?.color ?? '#ff8230'
    const active = object.id === props.selected
    const isLocked = lockedSet.value.has(object.id)
    const mask = rleImage(object, color)
    if (mask) {
      ctx.save()
      ctx.imageSmoothingEnabled = scale < 1
      ctx.globalAlpha = opacity.value / 100
      ctx.drawImage(mask, origin.x, origin.y, drawW, drawH)
      ctx.restore()
    }
    for (const [index, points] of object.polygons.entries()) {
      const shape = [...points]
      if (vertex?.object === object.id && vertex.polygon === index) shape.splice(vertex.offset, 2, ...vertex.point)
      trace(shape, true)
      ctx.save()
      ctx.fillStyle = color
      ctx.strokeStyle = color
      ctx.lineWidth = active ? 3 : 2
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
    } else if (isLocked && object.rle) {
      const bbox = rleBbox(object)
      if (bbox) {
        const tl = viewport.sourceToViewport(bbox[0], bbox[1])
        const br = viewport.sourceToViewport(bbox[0] + bbox[2], bbox[1] + bbox[3])
        const badge = `${cat?.name ?? ''} 🔒`.trim()
        ctx.save()
        ctx.setLineDash([5, 3])
        ctx.strokeStyle = color
        ctx.lineWidth = active ? 2.5 : 1.5
        ctx.strokeRect(tl.x, tl.y, br.x - tl.x, br.y - tl.y)
        ctx.setLineDash([])
        ctx.font = '12px sans-serif'
        const bw = ctx.measureText(badge).width + 10
        const by = tl.y < 22 ? tl.y : tl.y - 20
        ctx.fillStyle = color
        ctx.fillRect(tl.x, by, bw, 20)
        ctx.fillStyle = '#fff'
        ctx.fillText(badge, tl.x + 5, by + 14)
        ctx.restore()
      }
    }
  }

  // New brush stroke preview (not yet in props.draft.objects)
  if (activeBrush?.isNew) {
    ctx.save()
    ctx.imageSmoothingEnabled = scale < 1
    ctx.globalAlpha = opacity.value / 100
    ctx.drawImage(activeBrush.previewCanvas, origin.x, origin.y, drawW, drawH)
    ctx.restore()
  }

  // Freehand lasso preview
  if (activeLasso && activeLasso.points.length >= 2) {
    trace(activeLasso.points.flat(), true)
    ctx.save()
    ctx.fillStyle = activeLasso.color
    ctx.strokeStyle = activeLasso.color
    ctx.lineWidth = 2
    ctx.setLineDash([5, 3])
    ctx.globalAlpha = Math.min(0.45, opacity.value / 100)
    ctx.fill()
    ctx.globalAlpha = 1
    ctx.stroke()
    ctx.restore()
  }

  // Polygon in-progress preview
  if (polygon.value.length) {
    trace(polygon.value.flat(), false)
    ctx.strokeStyle = activeColor.value
    ctx.lineWidth = 2
    ctx.stroke()
    for (const [x, y] of polygon.value) {
      const point = viewport.sourceToViewport(x, y)
      ctx.fillStyle = ctx.strokeStyle
      ctx.fillRect(point.x - 3, point.y - 3, 6, 6)
    }
  }

  // Crosshair HUD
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

  // Brush / Eraser live circular cursor matching exact image pixel diameter
  if (isBrushLikeTool.value && hoverPoint.value && hoverInImage.value && editable.value) {
    const vp = viewport.sourceToViewport(hoverPoint.value[0], hoverPoint.value[1])
    const radius = Math.max(2, (brushDiameter.value / 2) * scale)
    ctx.save()
    ctx.beginPath()
    ctx.arc(vp.x, vp.y, radius, 0, Math.PI * 2)
    ctx.lineWidth = 2.5
    ctx.strokeStyle = 'rgba(15, 23, 42, 0.72)'
    if (tool.value === 'erase') ctx.setLineDash([4, 3])
    ctx.stroke()
    ctx.beginPath()
    ctx.arc(vp.x, vp.y, radius, 0, Math.PI * 2)
    ctx.lineWidth = 1.25
    ctx.strokeStyle = tool.value === 'erase' ? '#ffffff' : activeColor.value
    if (tool.value === 'erase') ctx.setLineDash([4, 3])
    ctx.stroke()
    ctx.restore()
  }
}

defineExpose({
  fit: viewport.fitImage,
  zoom100: viewport.showOriginalSize,
  zoomIn: viewport.zoomIn,
  zoomOut: viewport.zoomOut,
  changeVertex,
  setTool,
  startTempPan,
  endTempPan,
  adjustBrushDiameter,
  setCategory,
  splitSelectedRegion,
  mergeSameClassRegions,
})
</script>

<template>
  <div class="anomaly-editor-tools">
    <div class="ann-context-bar">
      <strong>{{ text('图像结论', 'Image label') }}</strong>
      <Button
        size="sm"
        :variant="draft.is_anomalous === false ? 'primary' : 'secondary'"
        :aria-pressed="draft.is_anomalous === false"
        :disabled="!editable"
        @click="changeLabel(false)"
      >
        {{ text('正常', 'Normal') }}
      </Button>
      <AnnotationHelp
        :label="text('正常标签说明', 'Normal label help')"
        :content="text('切换为正常会清除缺陷区域。', 'Switching to normal clears defect regions.')"
      />
      <Button
        size="sm"
        :variant="draft.is_anomalous === true ? 'primary' : 'secondary'"
        :aria-pressed="draft.is_anomalous === true"
        :disabled="!editable"
        @click="changeLabel(true)"
      >
        {{ text('异常', 'Anomaly') }}
      </Button>
      <span class="annotation-muted">
        {{ text('缺陷区域', 'Defect regions') }} {{ draft.objects.length }} · {{ required ? text('必填', 'Required') : text('可选', 'Optional') }}
      </span>
      <span v-if="required && draft.is_anomalous && !draft.objects.length" class="annotation-muted" role="status">
        {{ text('缺少必填的缺陷区域。', 'A required defect region is missing.') }}
      </span>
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

    <div v-if="showContextToolsBar" class="ann-context-bar anomaly-brush-bar">
      <Select
        v-if="['brush', 'lasso', 'polygon'].includes(tool)"
        v-model="category"
        class="anomaly-brush-bar__class"
        floating
        :options="options"
        :aria-label="text('缺陷类别', 'Defect class')"
      />
      <template v-if="isBrushLikeTool">
        <AnnotationRangeSlider
          v-model="brushDiameter"
          :min="1"
          :max="128"
          :step="1"
          :label="tool === 'erase' ? text('橡皮大小', 'Eraser size') : text('画笔大小', 'Brush size')"
          unit=" px"
        />
        <div class="anomaly-size-presets" role="group" :aria-label="text('快捷笔刷直径', 'Brush size presets')">
          <button
            v-for="size in BRUSH_PRESETS"
            :key="size"
            type="button"
            class="anomaly-preset-chip"
            :class="{ 'is-active': brushDiameter === size }"
            @click="brushDiameter = size"
          >
            {{ size }}
          </button>
        </div>
      </template>
      <label
        v-if="tool === 'brush' || tool === 'lasso'"
        class="anomaly-mode-toggle"
        :title="text('关闭时默认续画到当前选中的同类别区域；开启后每次抬笔新建独立缺陷区域', 'When off, strokes continue on the selected same-class region; when on, each stroke creates a new region')"
      >
        <input v-model="brushNewRegion" type="checkbox" />
        <span>{{ text('新建独立区域', 'New region') }}</span>
      </label>
      <template v-if="tool === 'polygon'">
        <Button v-if="polygon.length" size="sm" :disabled="polygon.length < 3" @click="finishPolygon">
          {{ text('完成区域', 'Finish region') }}
        </Button>
        <Button v-if="polygon.length" size="sm" @click="cancelTransientInteractions">
          {{ text('取消绘制', 'Cancel drawing') }}
        </Button>
      </template>
      <AnnotationHelp
        v-if="toolHelpContent"
        :label="text('当前工具提示', 'Current tool tips')"
        :content="toolHelpContent"
      />
      <span v-if="toolNotice" class="anomaly-notice" role="alert">{{ toolNotice }}</span>
    </div>

    <div class="anomaly-stage">
      <div class="anomaly-rail" role="toolbar" :aria-label="text('缺陷区域工具', 'Defect region tools')">
        <button
          type="button"
          data-anomaly-tool="brush"
          :aria-label="text('画笔涂抹 (B)', 'Brush (B)')"
          :title="text('画笔涂抹 (B) · 按住左键直接涂抹瑕疵，Shift 拉直线', 'Brush (B) · Drag to paint defects, Shift for straight line')"
          :aria-pressed="tool === 'brush'"
          :disabled="!canDraw"
          @click="chooseTool('brush')"
        >
          <Brush :size="16" />
        </button>
        <button
          type="button"
          data-anomaly-tool="erase"
          :aria-label="text('橡皮擦 (E)', 'Eraser (E)')"
          :title="text('橡皮擦 (E) · 局部擦除缺陷掩膜', 'Eraser (E) · Erase defect mask pixels')"
          :aria-pressed="tool === 'erase'"
          :disabled="!canErase"
          @click="chooseTool('erase')"
        >
          <Eraser :size="16" />
        </button>
        <button
          type="button"
          data-anomaly-tool="lasso"
          :aria-label="text('自由套索填充 (L)', 'Freehand lasso fill (L)')"
          :title="text('自由套索填充 (L) · 按住左键画闭环松手自动填充', 'Freehand lasso fill (L) · Drag a closed loop to fill')"
          :aria-pressed="tool === 'lasso'"
          :disabled="!canDraw"
          @click="chooseTool('lasso')"
        >
          <Lasso :size="16" />
        </button>
        <button
          type="button"
          data-anomaly-tool="polygon"
          :aria-label="text('绘制多边形 (P)', 'Draw polygon (P)')"
          :title="text('绘制多边形 (P) · 逐点点击绘制规则轮廓', 'Draw polygon (P) · Click vertices for polygon contour')"
          :aria-pressed="tool === 'polygon'"
          :disabled="!canDraw"
          @click="chooseTool('polygon')"
        >
          <Pentagon :size="16" />
        </button>
        <button
          type="button"
          data-anomaly-tool="select"
          :aria-label="text('编辑区域 (V)', 'Edit region (V)')"
          :title="text('选择/编辑区域 (V)', 'Select / edit region (V)')"
          :aria-pressed="tool === 'select'"
          @click="chooseTool('select')"
        >
          <MousePointer2 :size="16" />
        </button>
        <button
          type="button"
          data-anomaly-tool="pan"
          :aria-label="text('平移 (Space)', 'Pan (Space)')"
          :title="text('平移画布 (按住 Space 临时平移)', 'Pan canvas (hold Space)')"
          :aria-pressed="tool === 'pan'"
          @click="chooseTool('pan')"
        >
          <Hand :size="16" />
        </button>
        <span class="anomaly-rail__sep" aria-hidden="true" />
        <button type="button" :aria-label="text('放大', 'Zoom in')" :title="text('放大', 'Zoom in')" @click="viewport.zoomIn()">
          <ZoomIn :size="16" />
        </button>
        <button type="button" :aria-label="text('缩小', 'Zoom out')" :title="text('缩小', 'Zoom out')" @click="viewport.zoomOut()">
          <ZoomOut :size="16" />
        </button>
        <button type="button" :aria-label="text('适应窗口', 'Fit view')" :title="text('适应窗口', 'Fit view')" @click="viewport.fitImage()">
          <Scan :size="16" />
        </button>
        <button
          type="button"
          :aria-label="text('切换十字准星 (X)', 'Crosshair (X)')"
          :title="text('切换十字准星 (X)', 'Crosshair (X)')"
          :aria-pressed="showCrosshair"
          @click="emit('toggleCrosshair')"
        >
          <Crosshair :size="16" />
        </button>
        <button
          type="button"
          :aria-label="text('复制所选 (Ctrl+D)', 'Duplicate (Ctrl+D)')"
          :title="text('复制所选 (Ctrl+D)', 'Duplicate (Ctrl+D)')"
          :disabled="!editable || !selected || lockedSet.has(selected)"
          @click="emit('duplicateSelected')"
        >
          <Copy :size="16" />
        </button>
        <button
          type="button"
          :aria-label="text('删除对象', 'Delete object')"
          :title="text('删除对象 (Delete)', 'Delete object (Delete)')"
          :disabled="!editable || !selected || lockedSet.has(selected)"
          @click="emit('deleteSelected')"
        >
          <Trash2 :size="16" />
        </button>
      </div>

      <div ref="viewportRef" class="anomaly-viewport" @wheel.prevent="viewport.handleWheel">
        <canvas
          ref="canvas"
          tabindex="0"
          :class="{
            'is-pan': tool === 'pan',
            'is-brush': isBrushLikeTool && editable && hoverInImage,
            'is-crosshair': tool === 'polygon' || tool === 'lasso',
          }"
          :aria-label="sample.file_name"
          @pointerdown="pointerDown"
          @pointermove="pointerMove"
          @pointerup="pointerUp"
          @pointerleave="pointerLeave"
          @pointercancel="cancelTransientInteractions"
          @lostpointercapture="cancelTransientInteractions"
          @dblclick="finishPolygon"
          @keydown.enter.prevent="finishPolygon"
          @keydown.esc.stop.prevent="cancelTransientInteractions"
        />
        <InlineError v-if="imageError" class="anomaly-viewport__error" :message="imageError" />
      </div>
    </div>

    <ConfirmDialog
      v-if="confirmNormal"
      :title="text('设为正常样本？', 'Mark the image as normal?')"
      :message="text(`这会清除当前样本的 ${draft.objects.length} 个缺陷区域。`, `This clears the ${draft.objects.length} defect region(s) in the current image.`)"
      :confirm-label="text('清除并设为正常', 'Clear and mark normal')"
      :cancel-label="text('取消', 'Cancel')"
      @confirm="applyLabel(false)"
      @cancel="confirmNormal = false"
    />
  </div>
</template>

<style scoped>
.anomaly-editor-tools {
  display: flex;
  flex-direction: column;
  flex: 1;
  gap: 8px;
  min-width: 0;
  min-height: 0;
}
.anomaly-brush-bar {
  flex-wrap: wrap;
  gap: 8px;
}
.anomaly-brush-bar__class {
  min-width: 112px;
  max-width: 180px;
}
.anomaly-size-presets {
  display: inline-flex;
  align-items: center;
  gap: 3px;
}
.anomaly-preset-chip {
  min-width: 26px;
  height: 24px;
  padding: 0 5px;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-sm);
  background: var(--am-surface-soft);
  color: var(--am-text);
  font-size: 11px;
  font-variant-numeric: tabular-nums;
  cursor: pointer;
}
.anomaly-preset-chip:hover {
  border-color: var(--am-border-strong);
  background: var(--am-hover-surface);
}
.anomaly-preset-chip.is-active {
  border-color: var(--am-brand-primary);
  background: var(--am-brand-soft);
  color: var(--am-brand-primary);
  font-weight: 600;
}
.anomaly-mode-toggle {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 12px;
  color: var(--am-text);
  cursor: pointer;
  white-space: nowrap;
}
.anomaly-notice {
  font-size: 12px;
  color: var(--am-danger-text, #dc2626);
  white-space: nowrap;
}
.anomaly-stage {
  display: flex;
  flex: 1;
  min-height: 0;
  gap: 8px;
}
.anomaly-rail {
  align-self: start;
  display: grid;
  gap: 2px;
  padding: 3px;
  flex: 0 0 auto;
  max-height: 100%;
  overflow-y: auto;
  scrollbar-width: thin;
  box-sizing: border-box;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-md);
  background: var(--am-surface);
}
.anomaly-rail button {
  display: grid;
  place-items: center;
  width: 31px;
  height: 31px;
  padding: 0;
  color: var(--am-text);
  background: transparent;
  border: 1px solid transparent;
  border-radius: var(--am-radius-sm);
  cursor: pointer;
}
.anomaly-rail button:hover:enabled,
.anomaly-rail button[aria-pressed='true'] {
  background: var(--am-brand-soft);
  color: var(--am-brand-primary);
}
.anomaly-rail button:disabled {
  opacity: 0.4;
  cursor: default;
}
.anomaly-rail__sep {
  height: 1px;
  margin: 2px 4px;
  background: var(--am-border);
}
.anomaly-viewport {
  border-radius: var(--am-radius-md);
  position: relative;
  flex: 1;
  min-width: 0;
  min-height: 0;
  overflow: hidden;
  border: 1px solid var(--am-border);
  background: var(--am-page);
}
.anomaly-viewport canvas {
  display: block;
  width: 100%;
  height: 100%;
  touch-action: none;
}
.anomaly-viewport canvas.is-pan {
  cursor: grab;
}
.anomaly-viewport canvas.is-brush {
  cursor: none;
}
.anomaly-viewport canvas.is-crosshair {
  cursor: crosshair;
}
.anomaly-viewport__error {
  position: absolute;
  inset: 8px auto auto 8px;
}
</style>
