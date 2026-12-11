<script setup lang="ts">
import {
  Copy,
  Crosshair,
  Hand,
  LocateFixed,
  Maximize,
  MousePointer2,
  Sparkles,
  Square,
  Trash2,
  ZoomIn,
  ZoomOut,
} from '@lucide/vue'
import { useAnnotationText } from '../composables/useAnnotationText'
import type { AnnotationType } from '../services/annotation.service'

const props = defineProps<{
  taskType: AnnotationType
  tool: 'select' | 'box' | 'pan' | 'point'
  readonly: boolean
  hasSelection: boolean
  showCrosshair?: boolean
  canDuplicate?: boolean
  assistSupported?: boolean
  assistActive?: boolean
}>()

const emit = defineEmits<{
  'update:tool': [value: 'select' | 'box' | 'pan' | 'point']
  zoomIn: []
  zoomOut: []
  fit: []
  deleteSelected: []
  toggleCrosshair: []
  duplicateSelected: []
  toggleAssist: []
}>()

const { text } = useAnnotationText()

const supportsBox = ['detection', 'obb', 'pose'].includes(props.taskType)
const supportsPoint = props.taskType === 'pose'
</script>

<template>
  <nav class="ann-tool-rail" :aria-label="text('画布工具', 'Canvas tools')">
    <button
      type="button"
      class="ann-rail-btn"
      :class="{ 'is-active': tool === 'select' }"
      :aria-pressed="tool === 'select'"
      :title="text('选择与编辑 (V)', 'Select (V)')"
      :aria-label="text('选择', 'Select')"
      @click="emit('update:tool', 'select')"
    >
      <MousePointer2 :size="17" />
    </button>

    <button
      v-if="supportsBox"
      type="button"
      class="ann-rail-btn"
      :class="{ 'is-active': tool === 'box' }"
      :aria-pressed="tool === 'box'"
      :disabled="readonly"
      :title="taskType === 'obb' ? text('绘制旋转框 (B)', 'Draw oriented box (B)') : text('绘制矩形框 (B)', 'Draw box (B)')"
      :aria-label="text('绘制框', 'Draw box')"
      @click="emit('update:tool', 'box')"
    >
      <Square :size="17" />
    </button>

    <button
      v-if="supportsPoint"
      type="button"
      class="ann-rail-btn"
      :class="{ 'is-active': tool === 'point' }"
      :aria-pressed="tool === 'point'"
      :disabled="readonly || !hasSelection"
      :title="text('放置关键点 (P)', 'Place keypoint (P)')"
      :aria-label="text('放置关键点', 'Place keypoint')"
      @click="emit('update:tool', 'point')"
    >
      <Crosshair :size="17" />
    </button>

    <button
      type="button"
      class="ann-rail-btn"
      :class="{ 'is-active': tool === 'pan' }"
      :aria-pressed="tool === 'pan'"
      :title="text('抓手平移 (按住 Space)', 'Pan (Hold Space)')"
      :aria-label="text('平移', 'Pan')"
      @click="emit('update:tool', 'pan')"
    >
      <Hand :size="17" />
    </button>

    <span class="ann-rail-sep" aria-hidden="true" />

    <button
      type="button"
      class="ann-rail-btn"
      :title="text('放大', 'Zoom in')"
      :aria-label="text('放大', 'Zoom in')"
      @click="emit('zoomIn')"
    >
      <ZoomIn :size="17" />
    </button>
    <button
      type="button"
      class="ann-rail-btn"
      :title="text('缩小', 'Zoom out')"
      :aria-label="text('缩小', 'Zoom out')"
      @click="emit('zoomOut')"
    >
      <ZoomOut :size="17" />
    </button>
    <button
      type="button"
      class="ann-rail-btn"
      :title="text('适应窗口', 'Fit image')"
      :aria-label="text('适应窗口', 'Fit image')"
      @click="emit('fit')"
    >
      <Maximize :size="17" />
    </button>
    <button
      type="button"
      class="ann-rail-btn"
      :class="{ 'is-active': showCrosshair }"
      :aria-pressed="Boolean(showCrosshair)"
      :title="text('十字辅助线 (X)', 'Crosshair guides (X)')"
      :aria-label="text('十字辅助线', 'Crosshair guides')"
      @click="emit('toggleCrosshair')"
    >
      <LocateFixed :size="17" />
    </button>

    <template v-if="!readonly">
      <span class="ann-rail-sep" aria-hidden="true" />
      <button
        type="button"
        class="ann-rail-btn"
        :disabled="!canDuplicate"
        :title="text('复制选中对象 (Ctrl+D)', 'Duplicate selected (Ctrl+D)')"
        :aria-label="text('复制选中对象', 'Duplicate selected')"
        @click="emit('duplicateSelected')"
      >
        <Copy :size="17" />
      </button>
      <button
        v-if="assistSupported"
        type="button"
        class="ann-rail-btn"
        :class="{ 'is-active': assistActive }"
        :aria-pressed="Boolean(assistActive)"
        :title="text('交互式 AI 辅助', 'Interactive AI assist')"
        :aria-label="text('交互式 AI 辅助', 'Interactive AI assist')"
        @click="emit('toggleAssist')"
      >
        <Sparkles :size="17" />
      </button>
      <button
        type="button"
        class="ann-rail-btn is-danger"
        :disabled="!hasSelection"
        :title="text('删除选中对象 (Delete)', 'Delete selected (Delete)')"
        :aria-label="text('删除选中对象', 'Delete selected')"
        @click="emit('deleteSelected')"
      >
        <Trash2 :size="17" />
      </button>
    </template>
  </nav>
</template>

<style scoped>
.ann-tool-rail {
  display: flex;
  flex-direction: column;
  align-items: center;
  align-self: start;
  gap: 6px;
  padding: 8px 4px;
  width: 44px;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-md);
  background: var(--am-surface);
  flex-shrink: 0;
  max-height: 100%;
  overflow-y: auto;
  overflow-x: hidden;
  scrollbar-width: none;
  overscroll-behavior: contain;
}
.ann-tool-rail::-webkit-scrollbar { display: none; }
.ann-rail-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 34px;
  height: 34px;
  flex: none;
  border: 1px solid transparent;
  border-radius: 6px;
  background: transparent;
  color: var(--am-text);
  cursor: pointer;
  transition:
    background-color var(--am-motion-fast),
    color var(--am-motion-fast),
    border-color var(--am-motion-fast);
}
.ann-rail-btn:hover:not(:disabled) {
  background: var(--am-hover-surface);
}
.ann-rail-btn.is-active {
  background: var(--am-action-soft);
  border-color: var(--am-brand-primary);
  color: var(--am-brand-primary);
}
.ann-rail-btn.is-danger:hover:not(:disabled) {
  color: #dc2626;
}
.ann-rail-btn:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}
.ann-rail-sep {
  width: 24px;
  height: 1px;
  background: var(--am-border);
  margin: 2px 0;
  flex: none;
}
@container annotation-center (width < 510px) {
  .ann-tool-rail { width: 38px; gap: 3px; padding: 4px 3px; }
  .ann-rail-btn { width: 30px; height: 30px; }
}
</style>
