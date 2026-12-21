<template>
  <section class="mvs-rectangle">
    <h3>全幅框选 <small>{{ frame.width }} × {{ frame.height }} px · 拖动绘制，可重新框选</small></h3>
    <div class="mvs-view">
      <svg :viewBox="`0 0 ${frame.width} ${frame.height}`" preserveAspectRatio="none"
        :style="{ width: `min(100%, ${50 * frame.width / frame.height}vh)` }"
        role="img" aria-label="在全幅图像上拖动选择拍摄区域"
        @pointerdown.prevent="begin" @pointermove="move" @pointerup="finish" @pointercancel="abort" @lostpointercapture="abort">
        <image :href="src" :width="frame.width" :height="frame.height" preserveAspectRatio="none" />
        <template v-if="selection">
          <path :d="mask" fill-rule="evenodd" fill="rgba(0, 0, 0, .54)" />
          <rect :x="selection.x" :y="selection.y" :width="selection.rect.width" :height="selection.rect.height"
            fill="none" stroke="#28ffbf" stroke-width="2" vector-effect="non-scaling-stroke" />
        </template>
      </svg>
    </div>
    <div v-if="selection" class="mvs-tools">
      <strong>{{ selection.rect.width }} × {{ selection.rect.height }} px</strong>
      <span>X {{ selection.rect.offset_x }}　Y {{ selection.rect.offset_y }}</span>
      <button type="button" @click="box=null">清除</button>
      <button type="button" class="primary" :disabled="!!issue || pointer !== null" @click="emit('apply', selection.rect)">使用此 ROI</button>
    </div>
    <p v-if="issue" class="mvs-warning">{{ issue }}</p>
    <p v-else>{{ live ? '已按相机步进对齐。使用后将立即切换取景窗口。' : '已按传感器方向和相机步进对齐。使用后仅填入草稿，可继续调整数值。' }}</p>
  </section>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import type { ImageBboxTuple } from './limits'
type ImagePointTuple = [number, number]
import { limitIssue, selectWindow, type FullFrame, type WindowRect } from './limits'

const props = defineProps<{ src: string; frame: FullFrame; live?: boolean }>()
const emit = defineEmits<{ apply: [WindowRect] }>()
const box = ref<ImageBboxTuple | null>(null)
const pointer = ref<number | null>(null)
let start: ImagePointTuple = [0, 0]
const selection = computed(() => box.value ? selectWindow(box.value, props.frame) : null)
const issue = computed(() => {
  const { features } = props.frame
  if (['Width','Height','OffsetX','OffsetY'].some(k => features[k]?.access !== 'rw')) return '相机没有提供完整可写的窗口与偏移能力。'
  return selection.value ? limitIssue(features, selection.value.rect) : ''
})
const mask = computed(() => {
  const {x,y,rect} = selection.value!
  return `M0 0H${props.frame.width}V${props.frame.height}H0Z M${x} ${y}h${rect.width}v${rect.height}H${x}Z`
})
function point(e: PointerEvent): ImagePointTuple {
  const bounds = (e.currentTarget as SVGSVGElement).getBoundingClientRect()
  const fraction = (n: number) => Math.max(0, Math.min(n, 1))
  return [fraction((e.clientX-bounds.left)/bounds.width) * props.frame.width,
    fraction((e.clientY-bounds.top)/bounds.height) * props.frame.height]
}
function begin(e: PointerEvent) {
  if (e.button !== 0 || pointer.value !== null) return
  const svg = e.currentTarget as SVGSVGElement
  svg.setPointerCapture(e.pointerId)
  start = point(e)
  pointer.value = e.pointerId
  box.value = null
}
function move(e: PointerEvent) {
  if (e.pointerId !== pointer.value) return
  const [x,y] = point(e)
  box.value = Math.abs(start[0]-x) >= 1 && Math.abs(start[1]-y) >= 1 ? [...start,x,y] : null
}
function finish(e: PointerEvent) {
  if (e.pointerId !== pointer.value) return
  move(e)
  pointer.value = null
}
function abort(e: PointerEvent) {
  if (e.pointerId === pointer.value) {
    pointer.value = null
    box.value = null
  }
}
</script>

<style scoped>
.mvs-view { display:flex; justify-content:center; background:#101418; }
.mvs-view svg { display:block; height:auto; cursor:crosshair; touch-action:none; user-select:none; }
.mvs-view image { pointer-events:none; }
.mvs-tools strong { font-variant-numeric:tabular-nums; }
</style>
