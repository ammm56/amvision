<script setup lang="ts">
import { computed } from 'vue'
import { useAnnotationText } from '../composables/useAnnotationText'
import type { AnnotationType } from '../services/annotation.service'
import AnnotationHelp from './AnnotationHelp.vue'

const props = defineProps<{ taskType: AnnotationType; readOnly: boolean; interactive: boolean }>()
const { text } = useAnnotationText()
const modifier = /Mac|iPhone|iPad/.test(navigator.platform) ? '⌘' : 'Ctrl'
type Shortcut = [label: string, keys: string]

const groups = computed(() => {
  const boxes = ['detection', 'obb', 'pose'].includes(props.taskType)
  const anomaly = props.taskType === 'anomaly'
  const navigation: Shortcut[] = [[text('上一张 / 下一张', 'Previous / next image'), '← / →']]
  if (boxes || anomaly || props.taskType === 'classification') navigation.push([text('按住平移', 'Hold to pan'), 'Space'])
  if (anomaly) navigation.push([text('隐藏 / 显示标注对比原图', 'Toggle mask overlay'), 'H'])
  if (props.taskType !== 'semantic-segmentation') navigation.push([text('切换十字线', 'Toggle crosshair'), 'X'])
  const sections = [{ title: text('浏览', 'Navigate'), rows: navigation }]
  if (props.readOnly) return sections

  const edit: Shortcut[] = []
  if (boxes) {
    edit.push([text('选择对象', 'Select object'), 'V'], [text('绘制框', 'Draw box'), 'B'])
    if (props.taskType === 'pose') edit.push([text('标记关键点', 'Place keypoint'), 'P'])
    edit.push([text('多选对象', 'Select multiple'), text('Shift + 点击', 'Shift + click')])
  }
  if (anomaly) {
    edit.push(
      [text('画笔涂抹', 'Brush paint'), 'B'],
      [text('直线划痕画笔', 'Straight brush stroke'), text('Shift + 涂抹', 'Shift + drag')],
      [text('橡皮擦', 'Eraser'), 'E'],
      [text('缩小 / 放大笔刷', 'Resize brush'), '[ / ]'],
      [text('自由套索填充', 'Lasso fill'), 'L'],
      [text('绘制多边形', 'Draw polygon'), 'P'],
      [text('选择与编辑', 'Select / edit'), 'V'],
    )
  }
  if (boxes || anomaly || props.taskType === 'classification') edit.push([text('切换类别', 'Switch class'), '1–9'])
  if (props.taskType !== 'semantic-segmentation') {
    if (props.taskType === 'classification') edit.push([text('清除标签', 'Clear label'), 'Delete'])
    else edit.push([text('复制对象', 'Duplicate object'), modifier + ' + D'], [text('删除对象', 'Delete object'), 'Delete'])
  }
  if (props.interactive) edit.push([text('采纳候选', 'Accept candidate'), 'Enter'], [text('放弃候选', 'Discard candidate'), 'Esc'])
  if (edit.length) sections.push({ title: text('编辑', 'Edit'), rows: edit })
  sections.push({ title: text('草稿', 'Draft'), rows: [
    [text('撤销', 'Undo'), modifier + ' + Z'],
    [text('重做', 'Redo'), modifier + ' + Shift + Z'],
    [text('保存', 'Save'), modifier + ' + S'],
  ] })
  return sections
})
</script>

<template>
  <AnnotationHelp class="editor-shortcuts" :label="text('快捷键', 'Keyboard shortcuts')">
    <span v-for="group in groups" :key="group.title" class="shortcut-group">
      <strong class="shortcut-group__title">{{ group.title }}</strong>
      <span v-for="[label, keys] in group.rows" :key="label" class="shortcut-row">
        <span>{{ label }}</span><kbd>{{ keys }}</kbd>
      </span>
    </span>
  </AnnotationHelp>
</template>

<style scoped>
.editor-shortcuts :deep([role="tooltip"]) {
  white-space: normal;
  text-align: start;
  max-height: min(75vh, 540px);
  overflow-y: auto;
}
.shortcut-group { display: grid; gap: 4px; }
.shortcut-group + .shortcut-group { margin-top: 8px; padding-top: 8px; border-top: 1px solid var(--am-border); }
.shortcut-group__title { color: var(--am-text-muted); font-size: 12px; }
.shortcut-row { display: grid; grid-template-columns: minmax(0, 1fr) max-content; gap: 12px; align-items: center; }
.shortcut-row kbd {
  padding: 0 5px;
  border: 1px solid var(--am-border);
  border-radius: 4px;
  background: var(--am-surface-muted);
  font-family: var(--am-font-mono);
  font-size: 12px;
  line-height: 18px;
  white-space: nowrap;
}
</style>
