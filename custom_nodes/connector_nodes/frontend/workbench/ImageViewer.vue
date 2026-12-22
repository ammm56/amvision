<template>
  <ConfirmDialog v-if="open && image" :title="image.title" :confirm-label="zh ? '应用' : 'Apply'"
    :cancel-label="zh ? '取消' : 'Cancel'" :confirm-disabled="!ready" @cancel="emit('close')" @confirm="apply">
    <p>{{ count === 1 ? (zh ? '单击设置中心' : 'Click to set center') : (zh ? '依次单击起点和终点' : 'Click start and end') }}</p>
    <div class="zoom">
      <button :disabled="zoom === 1" @click="resize(zoom / 2)">−</button>
      <button @click="resize(1)">{{ zh ? '适应窗口' : 'Fit' }}</button>
      <button :disabled="zoom === 16" @click="resize(zoom * 2)">+</button>
      <output>{{ zoom }}×</output>
    </div>
    <div ref="viewport" class="viewport">
    <svg :viewBox="'0 0 ' + image.width + ' ' + image.height"
      :style="{ width: zoom * 100 + '%', height: zoom * 100 + '%' }" @click="pick">
      <image :href="image.src" :width="image.width" :height="image.height" />
      <g v-for="item in image.overlays" :key="item.id" stroke="#13e2fe" fill="none">
        <polygon v-if="item.kind === 'polygon'" :points="item.pointsXy.join(' ')" />
        <line v-if="item.lineXyxy" :x1="item.lineXyxy[0]" :y1="item.lineXyxy[1]" :x2="item.lineXyxy[2]" :y2="item.lineXyxy[3]" />
        <circle v-if="item.kind === 'point'" :cx="item.pointsXy[0]?.[0]" :cy="item.pointsXy[0]?.[1]" :r="radius" />
      </g>
      <polyline :points="points.join(' ')" stroke="#ffca19" fill="none" />
      <circle v-for="([x,y], index) in points" :key="index" :cx="x" :cy="y" :r="radius" fill="#ffca19" />
    </svg>
    </div>
  </ConfirmDialog>
</template>
<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import ConfirmDialog from './ConfirmDialog.vue'

type Point = [number, number]
interface ReferenceImage {
  title: string
  src: string
  width: number
  height: number
  overlays: { id: string; kind: string; pointsXy: Point[]; lineXyxy?: number[] | null }[]
  interaction: { tools: { maxPoints: number }[] } | null
}
const props = defineProps<{ open: boolean; image?: ReferenceImage | null }>()
const emit = defineEmits<{ close: []; 'apply-interaction': [event: { pointsXy: Point[]; onApplied(ok: boolean): void }] }>()
const { locale } = useI18n()
const zh = computed(() => locale.value === 'zh-CN')
const points = ref<Point[]>([])
const count = computed(() => props.image?.interaction?.tools[0]?.maxPoints ?? 0)
const zoom = ref(1)
const viewport = ref<HTMLDivElement>()
const radius = computed(() => (props.image?.width ?? 0) / (250 * zoom.value))
const ready = computed(() => count.value > 0 && points.value.length === count.value &&
  (count.value === 1 || points.value[0]!.some((v, i) => v !== points.value[1]![i])))
watch(() => props.open, () => { points.value = []; zoom.value = 1 })
async function resize(scale: number) {
  const pane = viewport.value
  if (!pane) return
  const x = (pane.scrollLeft + pane.clientWidth / 2) / pane.scrollWidth
  const y = (pane.scrollTop + pane.clientHeight / 2) / pane.scrollHeight
  zoom.value = scale
  await nextTick()
  pane.scrollTo(x * pane.scrollWidth - pane.clientWidth / 2, y * pane.scrollHeight - pane.clientHeight / 2)
}
function pick(event: MouseEvent) {
  const matrix = (event.currentTarget as SVGSVGElement).getScreenCTM()
  if (!props.image || !matrix || !count.value) return
  const { x, y } = new DOMPoint(event.clientX, event.clientY).matrixTransform(matrix.inverse())
  if (x < 0 || y < 0 || x >= props.image.width || y >= props.image.height) return
  if (points.value.length === count.value) points.value = []
  points.value.push([x, y])
}
function apply() {
  if (ready.value) emit('apply-interaction', { pointsXy: points.value, onApplied(ok) { if (ok) emit('close') } })
}
</script>
<style scoped>
.zoom{display:flex;align-items:center;gap:8px;margin-bottom:8px}
.viewport{overflow:auto;height:60vh;overscroll-behavior:contain}
svg{display:block;cursor:crosshair;background:#15191d}
circle,line,polygon,polyline{vector-effect:non-scaling-stroke;stroke-width:2px}
</style>
