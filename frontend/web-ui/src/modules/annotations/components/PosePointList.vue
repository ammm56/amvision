<script setup lang="ts">
import type { AnnotationObject, Rules } from '../services/annotation.service'
import { useAnnotationText } from '../composables/useAnnotationText'
import Select from '@/shared/ui/components/Select.vue'

const props = defineProps<{
  object: AnnotationObject
  rules: Rules
  revision: number
  index: number
  readonly: boolean
}>()

const emit = defineEmits<{
  select: [index: number]
  visibility: [index: number, value: number]
}>()

const { text } = useAnnotationText()
</script>

<template>
  <section class="pose-rows">
    <div class="pose-rows__head">
      <strong>{{ text('关键点编辑', 'Keypoints') }}</strong>
      <small class="annotation-muted">{{ text(`规则 r${revision}`, `Rules r${revision}`) }}</small>
    </div>
    <div v-for="(name, i) in rules.keypoint_names" :key="i" class="pose-row" :class="{ 'is-active': index === i }">
      <button
        type="button"
        class="pose-row__btn"
        :aria-pressed="index === i"
        :disabled="readonly"
        @click="emit('select', i)"
      >
        <span class="pose-row__ord">{{ i + 1 }}</span>
        <span class="pose-row__name" :title="name">{{ name }}</span>
      </button>
      <small class="pose-row__coord">
        {{
          object.keypoints[i]?.[2]
            ? object.keypoints[i]!.slice(0, 2).map(n => Math.round(n)).join(', ')
            : '—'
        }}
      </small>
      <Select
        floating
        :model-value="object.keypoints[i]?.[2] ?? 0"
        :disabled="readonly"
        :aria-label="name + ' ' + text('可见性', 'Visibility')"
        :options="[
          { value: 2, label: text('可见', 'Visible'), disabled: !props.object.keypoints[i]?.[2] },
          { value: 1, label: text('遮挡', 'Occluded'), disabled: !props.object.keypoints[i]?.[2] },
          { value: 0, label: text('缺失', 'Missing') },
        ]"
        @update:model-value="emit('visibility', i, Number($event))"
      />
    </div>
  </section>
</template>

<style scoped>
.pose-rows {
  display: grid;
  gap: 6px;
  margin-block: 4px;
}
.pose-rows__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 12px;
}
.pose-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto 86px;
  gap: 6px;
  align-items: center;
  padding: 3px;
  border-radius: 5px;
}
.pose-row.is-active {
  background: var(--am-action-soft);
}
.pose-row__btn {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  padding: 5px 6px;
  background: var(--am-surface);
  color: inherit;
  border: 1px solid var(--am-border);
  border-radius: 4px;
  font: inherit;
  font-size: 12px;
  text-align: left;
  cursor: pointer;
}
.pose-row__btn[aria-pressed='true'] {
  border-color: var(--am-brand-primary);
  color: var(--am-brand-primary);
  font-weight: 600;
}
.pose-row__ord {
  font-weight: 600;
  opacity: 0.75;
}
.pose-row__name {
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.pose-row__coord {
  font-size: 11px;
  color: var(--am-text-muted);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
.pose-row :deep(.ui-select__button) {
  min-height: 28px;
  padding: 2px 8px;
  font-size: 12px;
}
</style>
