<script setup lang="ts">
import { computed, ref } from 'vue'
import { useAnnotationText } from '../composables/useAnnotationText'

type SplitRatios = [number, number, number]
type Boundary = 0 | 1

interface SplitDrag {
  pointerId: number
  startX: number
  offset: number
  boundary: Boundary | null
  before: SplitRatios
}

const ratios = defineModel<SplitRatios>({ required: true })
const props = defineProps<{ disabled?: boolean }>()
const { text } = useAnnotationText()
const band = ref<HTMLDivElement>()
const handles = ref<HTMLInputElement[]>([])
const drag = ref<SplitDrag | null>(null)
const boundaries = computed(() => [ratios.value[0], ratios.value[0] + ratios.value[1]] as const)
const total = computed(() => Math.round(ratios.value.reduce((sum, ratio) => sum + ratio, 0) * 10) / 10)
const splits = computed(() => [
  { key: 'train', label: text('训练集', 'Train') },
  { key: 'validation', label: text('验证集', 'Validation') },
  { key: 'test', label: text('测试集', 'Test') },
])

function adjust(boundary: Boundary, position: number) {
  const [train, validation] = boundaries.value
  const absolute = Math.round(position)
  const start = boundary === 0 ? Math.max(0, Math.min(validation, absolute)) : train
  const end = boundary === 1 ? Math.min(100, Math.max(train, absolute)) : validation
  if (start !== train || end !== validation) ratios.value = [start, end - start, 100 - end]
}

function adjustFromKeyboard(event: Event, boundary: Boundary) {
  if (props.disabled) return
  const input = event.currentTarget as HTMLInputElement
  if (Number.isFinite(input.valueAsNumber)) adjust(boundary, input.valueAsNumber)
}

function focusHandle(boundary: Boundary) {
  handles.value.find(input => input.dataset.boundary === String(boundary))?.focus({ preventScroll: true })
}

function pointerPosition(event: PointerEvent): number | undefined {
  const rect = band.value?.getBoundingClientRect()
  if (!rect?.width) return undefined
  return (event.clientX - rect.left) * 100 / rect.width
}

function startDrag(event: PointerEvent) {
  if (props.disabled || event.button !== 0 || drag.value) return
  const position = pointerPosition(event)
  if (position === undefined || !band.value) return

  const [first, second] = boundaries.value
  const nearest: Boundary = Math.abs(position - first) <= Math.abs(position - second) ? 0 : 1
  const nearHandle = Math.abs(position - boundaries.value[nearest]) * band.value.getBoundingClientRect().width / 100 <= 8
  const boundary = first === second
    ? nearHandle ? null : position < first ? 0 : 1
    : nearest

  drag.value = {
    pointerId: event.pointerId,
    startX: event.clientX,
    offset: nearHandle ? position - boundaries.value[nearest] : 0,
    boundary,
    before: [...ratios.value],
  }
  const rail = event.currentTarget as HTMLElement
  rail.setPointerCapture(event.pointerId)
  if (boundary !== null) {
    focusHandle(boundary)
    if (!nearHandle) adjust(boundary, position)
  }
}

function moveDrag(event: PointerEvent) {
  const gesture = drag.value
  if (!gesture || props.disabled || event.pointerId !== gesture.pointerId) return
  const position = pointerPosition(event)
  if (position === undefined) return

  if (gesture.boundary === null) {
    const movement = event.clientX - gesture.startX
    if (Math.abs(movement) < 2) return
    // 两个边界重合时，向左拉出训练边界，向右拉出验证边界。
    gesture.boundary = movement < 0 ? 0 : 1
    focusHandle(gesture.boundary)
  }
  adjust(gesture.boundary, position - gesture.offset)
}

function finishDrag(event: PointerEvent) {
  if (drag.value?.pointerId !== event.pointerId) return
  moveDrag(event)
  if (drag.value?.boundary === null) focusHandle(0)
  drag.value = null
}

function clearDrag(event: PointerEvent) {
  if (drag.value?.pointerId === event.pointerId) drag.value = null
}
</script>

<template>
  <fieldset class="ann-split" :disabled="disabled">
    <legend>
      <span class="ann-split__heading">
        <span>{{ text('划分比例', 'Split ratios') }}</span>
        <span class="ann-split__total">{{ text('合计', 'Total') }} {{ total }}%</span>
      </span>
    </legend>
    <div
      class="ann-split__rail"
      @pointerdown="startDrag"
      @pointermove="moveDrag"
      @pointerup="finishDrag"
      @pointercancel="clearDrag"
      @lostpointercapture="clearDrag"
    >
      <div
        ref="band"
        class="ann-split__band"
        :style="{ '--train-end': boundaries[0] + '%', '--validation-end': boundaries[1] + '%' }"
      >
        <div
          v-for="(position, index) in boundaries"
          :key="index"
          class="ann-split__handle"
          :class="{
            'ann-split__handle--first': index === 0,
            'ann-split__handle--overlap': boundaries[0] === boundaries[1],
            'is-dragging': drag?.boundary === index,
          }"
          :style="{ '--position': position + '%' }"
        >
          <input
            ref="handles"
            type="range"
            :min="index === 0 ? 0 : boundaries[0]"
            :max="index === 0 ? boundaries[1] : 100"
            :step="disabled ? 'any' : 1"
            :value="position"
            :data-boundary="index"
            :aria-label="index === 0 ? text('训练集结束位置', 'Training boundary') : text('验证集结束位置', 'Validation boundary')"
            :aria-valuetext="position + '%'"
            @input="adjustFromKeyboard($event, index as Boundary)"
          />
          <span class="ann-split__grip" aria-hidden="true">{{ drag?.boundary === index ? '↔' : '' }}</span>
        </div>
      </div>
    </div>
    <div class="ann-split__labels">
      <div v-for="(split, index) in splits" :key="split.key" class="ann-split__label" :class="'ann-split__label--' + split.key">
        <span class="ann-split__swatch" aria-hidden="true" />
        <span>{{ split.label }}</span>
        <span class="ann-split__value">
          <span v-if="drag && drag.before[index] !== ratios[index]" class="ann-split__previous" aria-hidden="true"><del>{{ drag.before[index] }}%</del> → </span>
          {{ ratios[index] }}%
        </span>
      </div>
    </div>
  </fieldset>
</template>

<style scoped>
.ann-split {
  --split-train: var(--ann-publish-split-train, var(--am-brand-primary));
  --split-validation: var(--ann-publish-split-validation, #7195c4);
  --split-test: var(--ann-publish-split-test, #a28bd2);
  min-width: 0;
  margin: 0;
  padding: 0;
  border: 0;
  font-size: 13px;
  font-variant-numeric: tabular-nums;
}
.ann-split legend { width: 100%; padding: 0; }
.ann-split__heading { display: flex; justify-content: space-between; gap: 6px; color: var(--am-text-muted); }
.ann-split__total { white-space: nowrap; }
.ann-split__rail {
  display: grid;
  align-items: center;
  min-height: 32px;
  padding-inline: 7px;
  cursor: ew-resize;
  touch-action: pan-y;
  user-select: none;
}
.ann-split:disabled .ann-split__rail { cursor: default; touch-action: auto; }
.ann-split__band {
  position: relative;
  height: 8px;
  border-radius: 4px;
  background: linear-gradient(to right,
    var(--split-train) 0 var(--train-end),
    var(--split-validation) var(--train-end) var(--validation-end),
    var(--split-test) var(--validation-end) 100%);
}
.ann-split__handle {
  position: absolute;
  inset: 50% auto auto var(--position);
  transform: translate(-50%, -50%);
  pointer-events: none;
}
.ann-split__handle--overlap { translate: 0 4px; }
.ann-split__handle--overlap.ann-split__handle--first { translate: 0 -4px; }
.ann-split__handle:focus-within,
.ann-split__handle.is-dragging { z-index: 1; }
.ann-split__handle input {
  position: absolute;
  inset: 0;
  width: 100%;
  margin: 0;
  opacity: 0;
  direction: ltr;
}
.ann-split__grip {
  display: grid;
  place-items: center;
  width: 13px;
  height: 21px;
  border: 1px solid var(--am-text-muted);
  border-radius: 4px;
  background: var(--am-surface);
  color: var(--am-text);
  font-size: 11px;
  line-height: 1;
}
.ann-split__grip:empty::after {
  content: '';
  width: 3px;
  height: 8px;
  border-inline: 1px solid var(--am-border);
}
.ann-split__handle.is-dragging .ann-split__grip { border-color: var(--am-text); }
.ann-split__handle input:focus-visible + .ann-split__grip {
  outline: 2px solid var(--am-focus-ring);
  outline-offset: 2px;
}
.ann-split:disabled .ann-split__grip { border-color: var(--am-border); background: var(--am-surface-muted); }
.ann-split__labels { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); align-items: start; gap: 4px; }
.ann-split__label { display: flex; align-items: baseline; flex-wrap: wrap; gap: 1px 4px; min-width: 0; }
.ann-split__swatch { width: 7px; height: 7px; border-radius: 2px; background: var(--split-color); }
.ann-split__label--train { --split-color: var(--split-train); }
.ann-split__label--validation { --split-color: var(--split-validation); }
.ann-split__label--test { --split-color: var(--split-test); }
.ann-split__value { white-space: nowrap; }
.ann-split__previous { color: var(--am-text-muted); }
</style>
