<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { Brush, CircleDashed, CircleMinus, CirclePlus, Copy, CopyPlus, Crosshair, Ellipsis, Eraser, Hand, Merge, MousePointer2, Pentagon, Scan, Split, SquareMinus, ZoomIn, ZoomOut } from '@lucide/vue'
import Button from '@/shared/ui/components/Button.vue'
import Select from '@/shared/ui/components/Select.vue'
import AnnotationCanvas from './AnnotationCanvas.vue'
import AnnotationRangeSlider from './AnnotationRangeSlider.vue'
import { useAnnotationText } from '../composables/useAnnotationText'
import type { AnnotationObject, AnnotationSample, Category, Draft } from '../services/annotation.service'
import type { InteractivePromptPoint } from '../services/auto-annotation.service'
import { holesInside, instancePixels, polygonArea, rasterInstance, roundCoord, splitInstance, type InstancePoint, type InstanceVertex } from '../services/instance-mask'
import { paintMask } from '../services/semantic-mask'

const props = withDefaults(
  defineProps<{
    job: string
    sample: AnnotationSample
    draft: Draft
    categories: Category[]
    readonly: boolean
    selected: string | null
    showCrosshair?: boolean
    lockedIds?: string[]
    hiddenIds?: string[]
    assistMode?: 'off' | 'point' | 'box'
    assistPoints?: InteractivePromptPoint[]
    assistBox?: [number, number, number, number] | null
    previewObjects?: AnnotationObject[]
  }>(),
  {
    showCrosshair: false,
    lockedIds: () => [],
    hiddenIds: () => [],
    assistMode: 'off',
    assistPoints: () => [],
    assistBox: null,
    previewObjects: () => [],
  },
)
const emit = defineEmits<{ change: [draft: Draft]; select: [id: string | null]; scale: [value: number]; toggleCrosshair: []; duplicateSelected: []; assistPoint: [point: InteractivePromptPoint]; assistBox: [box: [number, number, number, number]] }>()
const { text } = useAnnotationText()
type Tool = 'select' | 'new' | 'region' | 'hole' | 'insert' | 'remove' | 'remove-ring' | 'split' | 'merge' | 'brush' | 'erase' | 'pan'
const vertex = defineModel<InstanceVertex | null>('vertex', { default: null })
const icons = { select:MousePointer2, new:Pentagon, region:CopyPlus, hole:CircleDashed, insert:CirclePlus,
  remove:CircleMinus, 'remove-ring':SquareMinus, brush:Brush, erase:Eraser, split:Split, merge:Merge, pan:Hand }
const canvas = ref<InstanceType<typeof AnnotationCanvas> | null>(null)
const overlay = ref<HTMLCanvasElement | null>(null)
const tool = ref<Tool>(props.readonly ? 'pan' : 'select')
const category = ref(props.categories.find(entry => entry.enabled)?.id ?? 0)
const points = ref<InstancePoint[]>([])
const pointerEditing = ref(false)
const editing = computed(() => pointerEditing.value || points.value.length > 0)
const hover = ref<InstancePoint | null>(null)
const pointerHover = ref<InstancePoint | null>(null)
const scale = ref(1)
const diameter = ref(24)
const moreTools = ref(false)
const feedback = ref('')
const prepared = computed<Draft>(() => ({ ...props.draft, objects: [] }))
const selectedObject = computed(() => props.draft.objects.find(obj => obj.id === props.selected))
const lockedSet = computed(() => new Set(props.lockedIds ?? []))
const hiddenSet = computed(() => new Set(props.hiddenIds ?? []))
const selectedLocked = computed(() => !!selectedObject.value && lockedSet.value.has(selectedObject.value.id))
const writable = computed(() => !props.readonly && props.draft.disposition !== 'skipped')
const tools = computed<{ value: Tool; label: string; needsSelection?: boolean }[]>(() => [
  { value: 'select', label: text('选取及移动顶点', 'Select and move vertex') },
  { value: 'new', label: text('新建实例', 'New instance') },
  { value: 'region', label: text('添加区域', 'Add region'), needsSelection: true },
  { value: 'hole', label: text('添加孔洞', 'Add hole'), needsSelection: true },
  { value: 'insert', label: text('插入顶点', 'Insert vertex'), needsSelection: true },
  { value: 'remove', label: text('移除顶点', 'Remove vertex'), needsSelection: true },
  { value: 'remove-ring', label: text('移除轮廓', 'Remove contour'), needsSelection: true },
  { value: 'brush', label: text('画笔', 'Brush'), needsSelection: true },
  { value: 'erase', label: text('橡皮', 'Eraser'), needsSelection: true },
  { value: 'split', label: text('拆分独立区域', 'Split disconnected region'), needsSelection: true },
  { value: 'merge', label: text('合并同类实例', 'Merge instances of this class'), needsSelection: true },
])
const drawing = computed(() => ['new', 'region', 'hole'].includes(tool.value))
const brushing = computed(() => tool.value === 'brush' || tool.value === 'erase')
const unlocked = new Set<number>()
let frame = 0
let scratch: HTMLCanvasElement | null = null
let vertexDrag: { object: AnnotationObject; hole: boolean; ring: number; index: number; pointer: number } | null = null
let brush: { object: AnnotationObject; pixels: Uint8Array; pointer: number; previous: InstancePoint; changed: boolean; path: InstancePoint[] } | null = null
let assistBoxDrag: { start: InstancePoint; current: InstancePoint } | null = null

watch(() => [vertex.value, props.draft, props.selected, props.categories, props.lockedIds, props.hiddenIds, props.showCrosshair, points.value, hover.value, pointerHover.value, props.readonly, props.assistMode, props.assistPoints, props.assistBox, props.previewObjects], schedulePaint, { deep: true, flush: 'post' })
watch(overlay, schedulePaint)
watch(() => props.sample.id, () => { cancel(); unlocked.clear(); feedback.value = '' })
watch(() => props.selected, () => { cancel(); vertex.value = null })
watch(() => props.readonly, value => { if (value) selectTool('pan') })
onBeforeUnmount(() => cancelAnimationFrame(frame))

function selectTool(next: Tool) {
  cancel()
  tool.value = next
  feedback.value = ''
}

function cancel() {
  pointerEditing.value = false
  points.value = []
  hover.value = null
  vertexDrag = null
  brush = null
  schedulePaint()
}

function cancelVertexDrag() {
  if (!vertexDrag && !brush) return
  pointerEditing.value = false
  vertexDrag = null
  brush = null
  schedulePaint()
}

function scaled(value: number) { return value * scale.value }
function schedulePaint() {
  if (frame) return
  frame = requestAnimationFrame(() => { frame = 0; paint() })
}

function path(ctx: CanvasRenderingContext2D, points: number[], closed: boolean) {
  if (points.length < 2 || !canvas.value) return
  ctx.beginPath()
  for (let i = 0; i < points.length; i += 2) {
    const p = canvas.value.sourceToViewport(points[i]!, points[i + 1]!)
    if (i === 0) ctx.moveTo(p.x, p.y)
    else ctx.lineTo(p.x, p.y)
  }
  if (closed) ctx.closePath()
}

function drawMask(ctx: CanvasRenderingContext2D, obj: AnnotationObject, color: string) {
  const origin = canvas.value!.sourceToViewport(0, 0)
  ctx.clearRect(0, 0, ctx.canvas.width, ctx.canvas.height)
  ctx.fillStyle = color
  if (obj.rle) {
    let offset = 0, foreground = false
    const height = props.sample.height
    for (const count of obj.rle.counts) {
      if (foreground) {
        let i = offset
        while (i < offset + count) {
          const row = i % height
          const length = Math.min(height - row, offset + count - i)
          ctx.fillRect(origin.x + scaled(Math.floor(i / height)), origin.y + scaled(row), scaled(1), scaled(length))
          i += length
        }
      }
      offset += count
      foreground = !foreground
    }
  }
  for (const ring of obj.polygons) { path(ctx, ring, true); ctx.fill('evenodd') }
  ctx.globalCompositeOperation = 'destination-out'
  for (const ring of obj.holes ?? []) { path(ctx, ring, true); ctx.fill('evenodd') }
  ctx.globalCompositeOperation = 'source-over'
  if (brush?.object.id === obj.id) {
    ctx.save()
    if (tool.value === 'erase') ctx.globalCompositeOperation = 'destination-out'
    ctx.strokeStyle = color
    ctx.lineWidth = scaled(diameter.value)
    ctx.lineCap = 'round'
    ctx.lineJoin = 'round'
    path(ctx, brush.path.flat(), false)
    ctx.stroke()
    ctx.restore()
  }
}

function paint() {
  const element = overlay.value
  if (!element || !canvas.value) return
  const width = element.clientWidth, height = element.clientHeight
  if (!width || !height) return
  const dpr = window.devicePixelRatio || 1
  element.width = Math.round(width * dpr)
  element.height = Math.round(height * dpr)
  scratch ??= document.createElement('canvas')
  scratch.width = element.width
  scratch.height = element.height
  const ctx = element.getContext('2d'), maskCtx = scratch.getContext('2d')
  if (!ctx || !maskCtx) return
  ctx.scale(dpr, dpr)
  maskCtx.scale(dpr, dpr)
  for (const source of props.draft.objects) {
    if (hiddenSet.value.has(source.id)) continue
    const obj = vertexDrag?.object.id === source.id ? vertexDrag.object : source
    const current = obj.id === props.selected
    const isLocked = lockedSet.value.has(obj.id)
    const matchedCat = props.categories.find(entry => entry.id === obj.category_id)
    const color = matchedCat?.color ?? '#3385ff'
    drawMask(maskCtx, obj, color)
    ctx.globalAlpha = current ? 0.55 : 0.35
    ctx.drawImage(scratch, 0, 0, width, height)
    ctx.globalAlpha = 1
    ctx.save()
    ctx.strokeStyle = color
    if (isLocked) ctx.setLineDash([5, 3])
    const activeRing = (vertex.value && ringAt(obj, vertex.value.hole, vertex.value.ring)) ?? obj.polygons[0] ?? obj.holes?.[0]
    for (const ring of [...obj.polygons, ...(obj.holes ?? [])]) {
      path(ctx, ring, true)
      ctx.stroke()
      if (current && writable.value && !isLocked && ring === activeRing) {
        for (let i = 0; i < ring.length; i += 2) {
          const point = canvas.value.sourceToViewport(ring[i]!, ring[i + 1]!)
          const selected = vertex.value?.index === i
          ctx.fillStyle = selected ? color : 'white'
          ctx.fillRect(point.x - 3, point.y - 3, 6, 6)
          ctx.strokeRect(point.x - 3, point.y - 3, 6, 6)
          if (selected) {
            ctx.font = '12px sans-serif'
            ctx.fillText(`P${String(i / 2 + 1).padStart(2, '0')}`, point.x + 6, point.y - 6)
          }
        }
      }
    }
    ctx.restore()
    if (isLocked && obj.polygons[0]?.length >= 2) {
      const anchor = canvas.value.sourceToViewport(obj.polygons[0][0]!, obj.polygons[0][1]!)
      const badge = `${matchedCat?.name ?? ''} 🔒`.trim()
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
  if (points.value.length) {
    const stroke = hover.value ? [...points.value, hover.value] : points.value
    ctx.setLineDash([4, 3])
    ctx.strokeStyle = '#fff'
    path(ctx, stroke.flat(), false)
    ctx.stroke()
    const p = canvas.value.sourceToViewport(...points.value[0]!)
    ctx.strokeRect(p.x - 3, p.y - 3, 6, 6)
  }
  if (props.previewObjects.length) {
    for (const obj of props.previewObjects) {
      drawMask(maskCtx, obj, '#0ea5e9')
      ctx.save()
      ctx.globalAlpha = 0.42
      ctx.drawImage(scratch, 0, 0, width, height)
      ctx.globalAlpha = 1
      ctx.setLineDash([6, 4])
      ctx.lineWidth = 2
      ctx.strokeStyle = '#0ea5e9'
      for (const ring of [...obj.polygons, ...(obj.holes ?? [])]) { path(ctx, ring, true); ctx.stroke() }
      ctx.restore()
    }
  }
  const activeBox = assistBoxDrag
    ? [Math.min(assistBoxDrag.start[0], assistBoxDrag.current[0]), Math.min(assistBoxDrag.start[1], assistBoxDrag.current[1]), Math.max(assistBoxDrag.start[0], assistBoxDrag.current[0]), Math.max(assistBoxDrag.start[1], assistBoxDrag.current[1])]
    : props.assistBox
  if (activeBox && canvas.value) {
    const tl = canvas.value.sourceToViewport(activeBox[0]!, activeBox[1]!)
    const br = canvas.value.sourceToViewport(activeBox[2]!, activeBox[3]!)
    ctx.save()
    ctx.setLineDash([4, 3])
    ctx.lineWidth = 2
    ctx.strokeStyle = '#10b981'
    ctx.strokeRect(tl.x, tl.y, br.x - tl.x, br.y - tl.y)
    ctx.restore()
  }
  if (canvas.value) {
    for (const pt of props.assistPoints) {
      const vp = canvas.value.sourceToViewport(pt.x, pt.y)
      ctx.save()
      ctx.fillStyle = pt.label === 'positive' ? '#10b981' : '#ef4444'
      ctx.strokeStyle = '#ffffff'
      ctx.lineWidth = 2
      ctx.beginPath()
      ctx.arc(vp.x, vp.y, 6, 0, 2 * Math.PI)
      ctx.fill()
      ctx.stroke()
      ctx.fillStyle = '#ffffff'
      ctx.font = 'bold 11px sans-serif'
      ctx.textAlign = 'center'
      ctx.textBaseline = 'middle'
      ctx.fillText(pt.label === 'positive' ? '+' : '-', vp.x, vp.y + 0.5)
      ctx.restore()
    }
  }
  if (props.showCrosshair && pointerHover.value && canvas.value) {
    const vp = canvas.value.sourceToViewport(pointerHover.value[0], pointerHover.value[1])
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
    const coord = `${Math.round(pointerHover.value[0])}, ${Math.round(pointerHover.value[1])}`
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

function pointer(event: PointerEvent) { return canvas.value?.pointerToSource(event) }
function objectCopy(obj: AnnotationObject): AnnotationObject { return JSON.parse(JSON.stringify(obj)) as AnnotationObject }

function saveObjects(objects: AnnotationObject[], selected: string) {
  emit('change', { ...props.draft, disposition: 'normal', reason: '', objects })
  emit('select', selected)
  feedback.value = ''
}

function replace(obj: AnnotationObject, extra?: AnnotationObject) {
  const objects = props.draft.objects.map(current => current.id === obj.id ? { ...obj, bbox: null } : current)
  if (extra) objects.push(extra)
  saveObjects(objects, extra?.id ?? obj.id)
}

function resolvePixels(obj: AnnotationObject) { return instancePixels(obj, props.sample.width, props.sample.height) }

function validate(obj: AnnotationObject) {
  if ([...obj.polygons, ...(obj.holes ?? [])].some(ring => polygonArea(ring) <= 0.0005)) {
    feedback.value = text('轮廓需要三个有效顶点和非零面积。', 'A ring needs three valid vertices and nonzero area.')
    return false
  }
  if (!holesInside(obj, props.sample.width, props.sample.height)) {
    feedback.value = text('孔洞必须位于实例内部。', 'Holes must stay inside the instance.')
    return false
  }
  if (resolvePixels(obj).includes(1)) return true
  feedback.value = text('实例至少需要一个前景像素。', 'An instance requires at least one foreground pixel.')
  return false
}

function closeRing() {
  if (!writable.value || !drawing.value || points.value.length < 3) return
  const previous = selectedObject.value
  if (tool.value !== 'new' && (!previous || lockedSet.value.has(previous.id))) return
  if (tool.value === 'new' && !props.categories.some(entry => entry.enabled && entry.id === category.value)) {
    feedback.value = text('请选择启用的类别。', 'Select an enabled class.')
    return
  }
  const obj: AnnotationObject = tool.value === 'new' ? {
    id: crypto.randomUUID(), category_id: category.value, bbox: null, polygons: [], holes: [], rle: null, keypoints: [], rotation: 0,
  } : objectCopy(previous!)
  const ring = points.value.flat().map(roundCoord)
  if (tool.value === 'hole') (obj.holes ??= []).push(ring)
  else obj.polygons.push(ring)
  if (!validate(obj)) return
  if (tool.value === 'new') saveObjects([...props.draft.objects, obj], obj.id)
  else {
    const hole = tool.value === 'hole'
    vertex.value = { hole, ring: (hole ? obj.holes! : obj.polygons).length - 1, index: 0 }
    replace(obj)
  }
  selectTool('select')
}

function hit(point: InstancePoint, exclude?: string): AnnotationObject | undefined {
  const { width, height } = props.sample
  const x = Math.min(width - 1, Math.floor(point[0])), y = Math.min(height - 1, Math.floor(point[1]))
  return [...props.draft.objects].reverse().find(obj => !hiddenSet.value.has(obj.id) && obj.id !== exclude && resolvePixels(obj)[y * width + x])
}

function ringAt(obj: AnnotationObject, hole: boolean, ring: number) { return (hole ? obj.holes : obj.polygons)?.[ring] }

function changeVertex(address: InstanceVertex, axis: 0 | 1, value: number) {
  const original = selectedObject.value
  const max = axis === 0 ? props.sample.width : props.sample.height
  if (!original || !writable.value || selectedLocked.value || !Number.isFinite(value) || value < 0 || value > max) return
  const next = objectCopy(original)
  const ring = ringAt(next, address.hole, address.ring)
  const rounded = roundCoord(value)
  if (!ring || address.index >= ring.length || ring[address.index + axis] === rounded) return
  ring[address.index + axis] = rounded
  if (validate(next)) replace(next)
}

function nearest(obj: AnnotationObject, point: InstancePoint, edge = false) {
  let result: { hole: boolean; ring: number; index: number; point: InstancePoint } | null = null
  let best = 7 / scale.value
  for (const hole of [false, true]) {
    const rings = (hole ? obj.holes : obj.polygons) ?? []
    for (const [ri, ring] of rings.entries()) {
      for (let i = 0; i < ring.length; i += 2) {
        const x = ring[i]!, y = ring[i + 1]!
        let candidate: InstancePoint = [x, y]
        if (edge) {
          const dx = ring[(i + 2) % ring.length]! - x, dy = ring[(i + 3) % ring.length]! - y
          const length = dx * dx + dy * dy
          const ratio = length > 0 ? Math.max(0, Math.min(1, ((point[0] - x) * dx + (point[1] - y) * dy) / length)) : 0
          candidate = [x + dx * ratio, y + dy * ratio]
        }
        const distance = Math.hypot(point[0] - candidate[0], point[1] - candidate[1])
        if (distance < best) { best = distance; result = { hole, ring: ri, index: i, point: candidate } }
      }
    }
  }
  return result
}

function down(event: PointerEvent) {
  if (props.readonly || tool.value === 'pan') {
    if (event.button === 0) canvas.value?.startPan(event)
    return
  }
  const point = pointer(event)
  if (!point || !writable.value) return
  const bounds = overlay.value?.getBoundingClientRect()
  const origin = canvas.value?.sourceToViewport(0, 0)
  if (bounds && origin) {
    const x = event.clientX - bounds.left - origin.x, y = event.clientY - bounds.top - origin.y
    if (x < 0 || y < 0 || x > scaled(props.sample.width) || y > scaled(props.sample.height)) return
  }
  overlay.value?.focus({ preventScroll: true })
  if (props.assistMode !== 'off') {
    if (props.assistMode === 'point' && (event.button === 0 || event.button === 2)) {
      emit('assistPoint', { x: point[0], y: point[1], label: event.button === 2 || event.altKey ? 'negative' : 'positive' })
      return
    }
    if (props.assistMode === 'box' && event.button === 0) {
      overlay.value?.setPointerCapture(event.pointerId)
      assistBoxDrag = { start: point, current: point }
      schedulePaint()
      return
    }
  }
  if (event.button !== 0) return
  if (drawing.value) {
    if (tool.value !== 'new' && selectedLocked.value) {
      feedback.value = text('对象已锁定，解锁后再编辑。', 'Unlock this object before editing.')
      return
    }
    const first = points.value[0]
    if (first && points.value.length >= 3 && Math.hypot(first[0] - point[0], first[1] - point[1]) <= 6 / scale.value) closeRing()
    else points.value = [...points.value, point]
    return
  }
  const obj = selectedObject.value
  if (obj && lockedSet.value.has(obj.id) && tool.value !== 'select') {
    feedback.value = text('对象已锁定，解锁后再编辑。', 'Unlock this object before editing.')
    return
  }
  if (obj && !lockedSet.value.has(obj.id) && brushing.value) {
    if (brush) return
    const pixel: InstancePoint = [Math.min(props.sample.width - 1, Math.floor(point[0])), Math.min(props.sample.height - 1, Math.floor(point[1]))]
    overlay.value?.setPointerCapture(event.pointerId)
    brush = { object: obj, pixels: resolvePixels(obj), pointer: event.pointerId, previous: pixel, changed: false, path: [point] }
    pointerEditing.value = true
    move(event)
    return
  }
  if (obj && !lockedSet.value.has(obj.id) && ['select', 'insert', 'remove', 'remove-ring'].includes(tool.value)) {
    const handle = nearest(obj, point, tool.value === 'insert' || tool.value === 'remove-ring')
    if (handle) {
      vertex.value = { hole:handle.hole, ring:handle.ring, index:handle.index }
      const next = objectCopy(obj)
      const ring = ringAt(next, handle.hole, handle.ring)!
      if (tool.value === 'insert') {
        const index = handle.index + 2
        ring.splice(index, 0, roundCoord(handle.point[0]), roundCoord(handle.point[1]))
        if (validate(next)) {
          vertex.value = { hole: handle.hole, ring: handle.ring, index }
          replace(next)
        }
      }
      else if (tool.value === 'remove') {
        if (ring.length > 6) {
          ring.splice(handle.index, 2)
          if (validate(next)) {
            vertex.value = { hole: handle.hole, ring: handle.ring, index: Math.min(handle.index, ring.length - 2) }
            replace(next)
          }
        }
        else feedback.value = text('轮廓至少保留三个顶点。', 'Keep at least three vertices in a ring.')
      } else if (tool.value === 'remove-ring') {
        const rings = handle.hole ? next.holes : next.polygons
        rings?.splice(handle.ring, 1)
        if (validate(next)) { vertex.value = null; replace(next) }
      } else {
        overlay.value?.setPointerCapture(event.pointerId)
        vertexDrag = { object: next, hole: handle.hole, ring: handle.ring, index: handle.index, pointer: event.pointerId }
        pointerEditing.value = true
      }
      return
    }
  }
  if (obj && !lockedSet.value.has(obj.id) && tool.value === 'split') {
    const original = resolvePixels(obj)
    const region = splitInstance(original, props.sample.width, props.sample.height, point)
    if (region) replace(rasterInstance(obj, original, props.sample.width, props.sample.height),
      rasterInstance({ ...obj, id: crypto.randomUUID() }, region, props.sample.width, props.sample.height))
    else feedback.value = text('请选择可拆出的独立区域。', 'Select a disconnected region to split.')
  } else if (obj && tool.value === 'merge') {
    const other = hit(point, obj.id)
    if (!other || other.category_id !== obj.category_id) {
      feedback.value = text('请选择另一个同类别实例。', 'Select another instance of the same class.')
      return
    }
    if (lockedSet.value.has(other.id)) {
      feedback.value = text('对象已锁定，解锁后再编辑。', 'Unlock this object before editing.')
      return
    }
    const pixels = resolvePixels(obj), incoming = resolvePixels(other)
    incoming.forEach((value, i) => { if (value) pixels[i] = 1 })
    const merged = rasterInstance(obj, pixels, props.sample.width, props.sample.height)
    vertex.value = null
    saveObjects(props.draft.objects.filter(item => item.id !== other.id).map(item => item.id === obj.id ? merged : item), obj.id)
  } else if (tool.value === 'select') emit('select', hit(point)?.id ?? null)
}

function move(event: PointerEvent) {
  const point = pointer(event)
  if (!point) return
  pointerHover.value = [
    Math.max(0, Math.min(props.sample.width, point[0])),
    Math.max(0, Math.min(props.sample.height, point[1])),
  ]
  if (assistBoxDrag) {
    assistBoxDrag.current = point
    schedulePaint()
    return
  }
  if (drawing.value && points.value.length) hover.value = point
  if (brush?.pointer === event.pointerId) {
    const { width, height } = props.sample
    const pixel: InstancePoint = [Math.min(width - 1, Math.floor(point[0])), Math.min(height - 1, Math.floor(point[1]))]
    const bounds = paintMask(brush.pixels, width, height, { x: brush.previous[0], y: brush.previous[1] },
      { x: pixel[0], y: pixel[1] }, diameter.value, tool.value === 'erase' ? 0 : 1, unlocked)
    brush.changed ||= Boolean(bounds)
    brush.previous = pixel
    brush.path.push(point)
    schedulePaint()
    return
  }
  const drag = vertexDrag
  if (drag?.pointer !== event.pointerId) return
  ringAt(drag.object, drag.hole, drag.ring)?.splice(drag.index, 2, roundCoord(point[0]), roundCoord(point[1]))
  schedulePaint()
}

function up(event: PointerEvent) {
  if (assistBoxDrag) {
    const x1 = Math.min(assistBoxDrag.start[0], assistBoxDrag.current[0])
    const y1 = Math.min(assistBoxDrag.start[1], assistBoxDrag.current[1])
    const x2 = Math.max(assistBoxDrag.start[0], assistBoxDrag.current[0])
    const y2 = Math.max(assistBoxDrag.start[1], assistBoxDrag.current[1])
    assistBoxDrag = null
    if (x2 - x1 >= 2 && y2 - y1 >= 2) emit('assistBox', [x1, y1, x2, y2])
    schedulePaint()
    return
  }
  if (brush?.pointer === event.pointerId) {
    move(event)
    const data = brush
    brush = null
    pointerEditing.value = false
    if (data.changed && data.pixels.includes(1)) {
      vertex.value = null
      replace(rasterInstance(data.object, data.pixels, props.sample.width, props.sample.height))
    }
    else if (data.changed) feedback.value = text('清除最后的像素请使用删除对象。', 'Use Delete object to remove its last pixels.')
    schedulePaint()
    return
  }
  if (vertexDrag?.pointer !== event.pointerId) return
  move(event)
  const obj = vertexDrag.object
  vertexDrag = null
  pointerEditing.value = false
  if (validate(obj)) replace(obj)
  schedulePaint()
}

function scaledView(value: number) { scale.value = value; emit('scale', value); schedulePaint() }
defineExpose({ editing, fit: () => canvas.value?.fit(), zoom100: () => canvas.value?.zoom100(), zoomIn: () => canvas.value?.zoomIn(), zoomOut: () => canvas.value?.zoomOut(), changeVertex })
</script>

<template>
  <div class="instance-tools">
    <div class="ann-context-bar">
      <strong>{{ assistMode === 'point' ? text('点提示', 'Point prompt') : assistMode === 'box' ? text('框提示', 'Box prompt') : readonly || tool === 'pan' ? text('平移', 'Pan') : tools.find(entry => entry.value === tool)?.label }}</strong>
      <span v-if="!readonly && tool === 'new'" class="annotation-muted">{{ text('类别', 'Class') }}</span>
      <Select v-if="tool === 'new'" v-model="category" floating :aria-label="text('实例类别', 'Instance class')" :options="categories.filter(c => c.enabled).map(c => ({value:c.id,label:c.name}))"/>
      <Button v-if="drawing" size="sm" variant="primary" :disabled="points.length < 3" @click="closeRing">{{text('闭合轮廓', 'Close contour')}}</Button>
      <AnnotationRangeSlider
        v-if="brushing"
        v-model="diameter"
        :min="1"
        :max="128"
        :label="text('画笔直径', 'Brush diameter')"
        unit=" px"
      />
      <span v-if="feedback" class="annotation-muted" role="status">{{feedback}}</span>
    </div>
    <div class="instance-stage">
      <div v-if="writable" class="instance-rail" role="toolbar" :aria-label="text('实例分割工具','Instance tools')">
        <button v-for="entry in tools" :key="entry.value" type="button" :title="entry.label" :aria-label="entry.label"
          :aria-pressed="tool === entry.value" :disabled="(entry.needsSelection && !selectedObject) || (entry.value === 'new' && !categories.some(c => c.enabled))"
          @click="selectTool(entry.value)"><component :is="icons[entry.value]" :size="16" /></button>
        <button type="button" :aria-pressed="tool === 'pan'" :title="text('平移','Pan')" :aria-label="text('平移','Pan')" @click="selectTool('pan')"><Hand :size="16" /></button>
        <button type="button" :title="text('放大','Zoom in')" :aria-label="text('放大','Zoom in')" @click="canvas?.zoomIn()"><ZoomIn :size="16" /></button>
        <button type="button" :title="text('缩小','Zoom out')" :aria-label="text('缩小','Zoom out')" @click="canvas?.zoomOut()"><ZoomOut :size="16" /></button>
        <button type="button" :title="text('更多工具','More tools')" :aria-label="text('更多工具','More tools')" :aria-expanded="moreTools" @click="moreTools = !moreTools"><Ellipsis :size="16" /></button>
      </div>
      <div v-if="writable" v-show="moreTools" class="instance-more">
        <Button size="sm" @click="canvas?.fit()"><Scan :size="14" />{{ text('适应窗口','Fit view') }}</Button>
      <Button size="sm" :variant="showCrosshair ? 'primary' : 'secondary'" :aria-pressed="showCrosshair" :aria-label="text('切换十字准星 (X)', 'Crosshair (X)')" @click="emit('toggleCrosshair')">
        <Crosshair :size="14" />
        {{ text('十字线', 'Crosshair') }}
      </Button>
      <Button size="sm" variant="secondary" :disabled="!selectedObject || selectedLocked" :aria-label="text('复制所选 (Ctrl+D)', 'Duplicate (Ctrl+D)')" @click="emit('duplicateSelected')">
        <Copy :size="14" />
        {{ text('复制', 'Duplicate') }}
      </Button>
      </div>
    <div class="instance-view" @wheel.prevent="canvas?.handleWheel($event)">
      <AnnotationCanvas ref="canvas" :job="job" :sample="sample" :draft="prepared" :categories="[]" :category="0" tool="pan" readonly :selected="null" @scale="scaledView"/>
      <canvas ref="overlay" class="instance-overlay" :class="{'instance-pan': readonly || tool === 'pan'}" tabindex="0" :aria-label="text('实例分割画布','Instance segmentation canvas')"
        @contextmenu.prevent @pointerdown="down" @pointermove="move" @pointerup="up" @pointerleave="pointerHover = null" @pointercancel="cancel" @lostpointercapture="cancelVertexDrag" @keydown.esc="cancel" @keydown.enter.prevent="closeRing"/>
    </div>
    </div>
  </div>
</template>

<style scoped>
.instance-tools { display:flex; flex-direction:column; gap:8px; min-height:240px; }
.instance-stage { position:relative; display:flex; align-items:stretch; gap:8px; flex:1; min-height:0; }
.instance-rail { display:flex; flex-direction:column; align-self:flex-start; align-items:center; padding:3px; gap:2px; width:44px; max-height:100%; box-sizing:border-box; overflow:auto; scrollbar-width:thin; border:1px solid var(--am-border); background:var(--am-surface); border-radius:var(--am-radius-md); }
.instance-rail button { flex:0 0 30px; width:32px; display:grid; place-items:center; color:var(--am-text); background:transparent; border:0; border-radius:4px; cursor:pointer; }
.instance-rail button:hover,.instance-rail button[aria-pressed=true] { background:var(--am-brand-soft); color:var(--am-brand-primary); }
.instance-rail button:disabled { opacity:.4; cursor:default; }
.instance-more { position:absolute; z-index:5; left:48px; bottom:8px; background:var(--am-surface); padding:6px; border:1px solid var(--am-border); border-radius:var(--am-radius-md); }
.instance-view { position:relative; display:grid; min-width:0; flex:1; min-height:0; border:1px solid var(--am-border); border-radius:var(--am-radius-md); overflow:hidden; }
.instance-overlay { position:absolute; inset:0; width:100%; height:100%; cursor:crosshair; touch-action:none; }
.instance-overlay.instance-pan { cursor:grab; }
</style>
