<template>
  <section class="layout-preview" :aria-label="pt('layout')">
    <header>
      <strong>{{ pt('layout') }}</strong>
      <Select v-model="columns" :options="options" :aria-label="pt('layout')" fit-options />
    </header>
    <div class="layout-preview__canvas">
      <div ref="grid" class="layout-preview__grid" :data-columns="columns">
        <div v-for="(panel, index) in panels" :key="JSON.stringify([panel.node_id, panel.output_port])"
          class="tile" :data-index="index" :style="panelStyle(panel)"
          :class="{ chosen: active === panel, target: target === index, invalid: panel.invalid }">
          <button type="button" class="tile-main" :title="panel.title || panel.node_title"
            :aria-pressed="active === panel" @click="focusPanel(panel)" @pointerdown="start($event, index, false)"
            @pointermove="move" @pointerup="finish" @pointercancel="cancel" @lostpointercapture="cancel"
            @keydown.alt.up.prevent="reorder(index, index - 1)" @keydown.alt.down.prevent="reorder(index, index + 1)">
            <span><GripVertical :size="14" />{{ index + 1 }}</span>
            <strong>{{ panel.title || panel.node_title }}</strong>
          </button>
          <button v-if="columns === 4" class="resize" type="button"
            :aria-label="pt('resize') + ' · ' + (panel.title || panel.node_title)" :title="pt('resize')"
            @pointerdown="start($event, index, true)" @pointermove="move" @pointerup="finish"
            @pointercancel="cancel" @lostpointercapture="cancel"
            @keydown.left.prevent="step(index, -1, 0)" @keydown.right.prevent="step(index, 1, 0)"
            @keydown.up.prevent="step(index, 0, -1)" @keydown.down.prevent="step(index, 0, 1)">
            <MoveDiagonal2 :size="14" />
          </button>
        </div>
      </div>
      <p v-if="!panels.length">{{ pt('emptyLayout') }}</p>
    </div>
    <small v-if="columns === 4">{{ pt('layoutHint') }}</small>
  </section>
</template>

<script setup lang="ts">
import { GripVertical, MoveDiagonal2 } from '@lucide/vue'
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import Select from '@/shared/ui/components/Select.vue'
import { presentationMessages } from '../app-mode/presentation-messages'
import { panelColumns, panelSizes, panelStyle, type WorkflowAppModeDisplayCandidate, type WorkflowAppModeDisplaySize } from '../app-mode/workflow-app-mode'

type Panel = WorkflowAppModeDisplayCandidate & { invalid: boolean }
const props = defineProps<{ panels: Panel[]; active?: Panel }>()
const emit = defineEmits<{
  select: [index: number]
  reorder: [from: number, to: number]
  resize: [index: number, size: WorkflowAppModeDisplaySize, rows: number]
}>()
const { t: pt } = useI18n({ useScope: 'local', messages: presentationMessages })
const columns = ref(4)
const options = computed(() => [4, 3, 2, 1].map(n => ({ value: n, label: pt('columns', { n }) })))
const grid = ref<HTMLElement>()
const target = ref(-1)
let drag: { pointer: number; index: number; resize: boolean; x: number; y: number; size: WorkflowAppModeDisplaySize; rows: number } | undefined

function focusPanel(panel: Panel) {
  emit('select', props.panels.indexOf(panel))
}
function reorder(from: number, to: number) {
  if (to >= 0 && to < props.panels.length && from !== to) emit('reorder', from, to)
}
function step(index: number, dx: number, dy: number) {
  const panel = props.panels[index]!
  emit('resize', index, panelSizes[panelSizes.indexOf(panel.size) + dx] ?? panel.size,
    Math.max(1, Math.min(3, (panel.rows ?? 1) + dy)))
}
function start(event: PointerEvent, index: number, resize: boolean) {
  if (!event.isPrimary || event.button !== 0 || drag) return
  const button = event.currentTarget as HTMLElement
  button.setPointerCapture(event.pointerId)
  const panel = props.panels[index]!
  drag = { pointer: event.pointerId, index, resize, x: event.clientX, y: event.clientY, size: panel.size, rows: panel.rows ?? 1 }
  emit('select', index)
}
function move(event: PointerEvent) {
  if (!drag || event.pointerId !== drag.pointer || !grid.value) return
  const { index, resize, x, y, size, rows } = drag
  if (!resize) {
    const tile = document.elementFromPoint(event.clientX, event.clientY)?.closest<HTMLElement>('.tile')
    target.value = tile && grid.value.contains(tile) && Number(tile.dataset.index) !== index ? Number(tile.dataset.index) : -1
    return
  }
  const style = getComputedStyle(grid.value)
  const gap = parseFloat(style.columnGap)
  const width = panelColumns[size] + 12 * (event.clientX - x) / (grid.value.clientWidth + gap)
  const next = panelSizes.reduce((a, b) => Math.abs(width - panelColumns[a]) < Math.abs(width - panelColumns[b]) ? a : b)
  const height = rows + Math.round((event.clientY - y) / (parseFloat(style.gridAutoRows) + gap))
  emit('resize', index, next, Math.max(1, Math.min(3, height)))
}
function finish(event: PointerEvent) {
  if (!drag || drag.pointer !== event.pointerId) return
  if (!drag.resize) reorder(drag.index, target.value)
  drag = undefined
  target.value = -1
}
function cancel(event: PointerEvent) {
  if (!drag || event.pointerId !== drag.pointer) return
  if (drag.resize) emit('resize', drag.index, drag.size, drag.rows)
  target.value = -1
  drag = undefined
}
</script>

<style scoped>
.layout-preview { display: grid; grid-template-rows: auto minmax(0, 1fr) auto; gap: 10px; min-width: 0; min-height: 0; }
header { display: flex; justify-content: space-between; align-items: center; gap: 8px; font-size: 13px; }
header > :last-child { width: auto; min-width: 120px; }
.layout-preview__canvas {
  min-height: 0; overflow: auto; padding: 12px;
  background: var(--am-surface-soft); border: 1px solid var(--am-border); border-radius: var(--am-radius-md);
}
.layout-preview__grid { display: grid; grid-template-columns: repeat(12, minmax(0, 1fr)); grid-auto-rows: 78px; gap: 8px; }
.tile {
  position: relative; min-width: 0; grid-column: span var(--cols-4); grid-row: span var(--panel-rows);
  border: 1px solid var(--am-border-strong); border-radius: var(--am-radius-md); background: var(--am-surface);
}
[data-columns="3"] .tile { grid-column: span var(--cols-3); }
[data-columns="2"] .tile { grid-column: span var(--cols-2); }
[data-columns="1"] .tile { grid-column: 1/-1; grid-row: auto; }
.tile.chosen, .tile:hover { border-color: var(--am-action-primary); }
.tile.chosen { background: var(--am-row-hover); }
.tile.target { outline: 2px solid var(--am-action-primary); }
.tile.invalid { border-color: var(--am-danger-border); }
.tile button { background: transparent; font: inherit; border: 0; padding: 0; color: var(--am-text); touch-action: none; }
.tile-main { display: grid; width: 100%; height: 100%; align-content: center; gap: 5px; cursor: grab; text-align: start; user-select: none; }
.tile button:focus-visible { outline: 2px solid var(--am-action-primary); outline-offset: -2px; }
.tile-main:active { cursor: grabbing; }
.tile-main span { display: flex; align-items: center; gap: 3px; margin-left: 6px; font-size: 12px; color: var(--am-text-muted); }
.tile-main strong { margin: 0 12px 9px 9px; font-size: 13px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.tile .resize { position: absolute; bottom: 0; right: 0; display: grid; place-items: center; width: 24px; height: 24px; cursor: nwse-resize; color: var(--am-text-muted); }
.tile .resize:hover, .chosen .resize { color: var(--am-action-primary); }
small, p { color: var(--am-text-muted); }
p { text-align: center; }
</style>
