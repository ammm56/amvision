<script setup lang="ts">
import { computed } from 'vue'
import { ArrowRight, Plus, RotateCcw, Sparkles, Trash2 } from '@lucide/vue'
import Button from '@/shared/ui/components/Button.vue'
import Select from '@/shared/ui/components/Select.vue'
import { useAnnotationText } from '../composables/useAnnotationText'
import type { AutoAnnotationSource, WorkflowAutoAnnotationSource } from '../services/auto-annotation.service'

export interface WorkflowMappingRow {
  id: number
  outputKey: string
  target: string
}

const props = defineProps<{
  sourceKind: 'deployment' | 'workflow-app'
  workflowSource?: WorkflowAutoAnnotationSource
  source?: AutoAnnotationSource
  hasCategories: boolean
  workflowTextInputs: Record<string, string>
  workflowMappings: WorkflowMappingRow[]
  mapping: Record<number, string>
  targetCategoryOptions: Array<{ value: string; label: string }>
}>()

const emit = defineEmits<{
  setWorkflowTextInput: [bindingId: string, value: string]
  fillFromCategories: []
  seedWorkflowMappings: []
  addWorkflowMappingRow: []
  removeWorkflowMappingRow: [rowId: number]
  updateDeploymentMapping: [modelClassId: number, target: string]
  resetAutoMapping: []
  changed: []
}>()

const { text } = useAnnotationText()
const useWorkflow = computed(() => props.sourceKind === 'workflow-app' && Boolean(props.workflowSource))
const unmapped = computed(() => useWorkflow.value
  ? props.workflowMappings.filter(row => !row.outputKey.trim() || !row.target).length
  : props.source?.labels?.filter((_, id) => !props.mapping[id]).length ?? 0)
</script>

<template>
  <div class="ann-auto-mapping">
    <section v-if="useWorkflow && workflowSource?.text_inputs.length" class="ann-mapping-group">
      <strong>{{ text('批次提示词', 'Batch prompts') }}</strong>
      <label v-for="item in workflowSource.text_inputs" :key="item.binding_id" class="ann-mapping-field">
        <span>{{ item.label || item.binding_id }}<template v-if="item.required"> · {{ text('必填', 'Required') }}</template></span>
        <textarea
          :value="workflowTextInputs[item.binding_id] ?? ''"
          rows="2"
          :aria-label="`${text('文本输入', 'Text input')} ${item.label || item.binding_id}`"
          @input="emit('setWorkflowTextInput', item.binding_id, ($event.target as HTMLTextAreaElement).value)"
        />
      </label>
      <Button v-if="hasCategories" size="sm" variant="ghost" class="ann-fill-prompts" @click="emit('fillFromCategories')">
        <Sparkles :size="14" />
        {{ text('从作业类别填充', 'Fill from job classes') }}
      </Button>
    </section>

    <section class="ann-mapping-group">
      <header class="ann-mapping-head">
        <strong>{{ text('类别映射', 'Class mapping') }}</strong>
        <small v-if="unmapped" class="ann-mapping-pending">{{ text(`${unmapped} 项待配置`, `${unmapped} unmapped`) }}</small>
        <div class="ann-mapping-actions">
          <template v-if="useWorkflow">
            <Button size="sm" variant="ghost" icon-only :title="text('重置为作业类别', 'Reset to job classes')" :aria-label="text('重置为作业类别', 'Reset to job classes')" @click="emit('seedWorkflowMappings')">
              <RotateCcw :size="14" />
            </Button>
            <Button size="sm" variant="ghost" icon-only :title="text('添加映射', 'Add mapping')" :aria-label="text('添加映射', 'Add mapping')" @click="emit('addWorkflowMappingRow')">
              <Plus :size="14" />
            </Button>
          </template>
          <Button v-else size="sm" variant="ghost" icon-only :title="text('同名匹配', 'Auto-match names')" :aria-label="text('按同名自动匹配', 'Auto-match names')" @click="emit('resetAutoMapping')">
            <Sparkles :size="14" />
          </Button>
        </div>
      </header>

      <div class="ann-mapping-labels" :class="{ 'ann-mapping-row--workflow': useWorkflow }" aria-hidden="true">
        <span>{{ useWorkflow ? text('应用输出值', 'Output value') : text('模型输出', 'Model output') }}</span>
        <span>{{ text('标注类别', 'Target class') }}</span>
      </div>
      <ul v-if="useWorkflow" class="ann-mapping-list" :aria-label="text('Workflow 类别映射', 'Workflow category mapping')">
        <li v-for="row in workflowMappings" :key="row.id" class="ann-mapping-row ann-mapping-row--workflow">
          <input
            v-model="row.outputKey"
            type="text"
            :placeholder="text('输出值', 'Output value')"
            :aria-label="text('应用输出类别值', 'Output category value')"
            @input="emit('changed')"
          />
          <ArrowRight :size="13" aria-hidden="true" />
          <Select
            :model-value="row.target"
            floating
            :options="targetCategoryOptions"
            :aria-label="`${text('目标类别', 'Target class')} ${row.outputKey || row.id}`"
            @update:model-value="row.target = String($event); emit('changed')"
          />
          <Button
            size="sm"
            variant="ghost"
            icon-only
            :disabled="workflowMappings.length <= 1"
            :title="text('删除映射行', 'Remove row')"
            :aria-label="text('删除映射行', 'Remove row')"
            @click="emit('removeWorkflowMappingRow', row.id)"
          >
            <Trash2 :size="14" />
          </Button>
        </li>
      </ul>
      <ul v-else-if="source" class="ann-mapping-list" :aria-label="text('模型类别映射', 'Model category mapping')">
        <li v-for="(name, id) in source.labels" :key="id" class="ann-mapping-row">
          <span class="ann-ellipsis" :title="name">{{ name }}</span>
          <ArrowRight :size="13" aria-hidden="true" />
          <Select
            :model-value="mapping[id] ?? ''"
            floating
            :options="targetCategoryOptions"
            :aria-label="`${text('映射类别', 'Map class')} ${name}`"
            @update:model-value="emit('updateDeploymentMapping', Number(id), String($event))"
          />
        </li>
      </ul>
    </section>
  </div>
</template>

<style scoped>
.ann-auto-mapping,
.ann-mapping-group,
.ann-mapping-field,
.ann-mapping-list {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  min-inline-size: 0;
  gap: 8px;
}
.ann-auto-mapping { gap: 12px; }
.ann-mapping-group { padding-block-start: 12px; border-block-start: 1px solid var(--am-border); }
.ann-mapping-field > span, .ann-mapping-labels { color: var(--am-text-muted); font-size: 12px; }
.ann-mapping-field textarea { width: 100%; min-inline-size: 0; resize: vertical; }
.ann-fill-prompts { justify-self: start; min-inline-size: 0; white-space: normal; }
.ann-mapping-head, .ann-mapping-actions { display: flex; align-items: center; flex-wrap: wrap; gap: 4px; }
.ann-mapping-actions { margin-inline-start: auto; }
.ann-mapping-actions .ui-button, .ann-mapping-row .ui-button { min-width: 24px; width: 24px; }
.ann-mapping-pending { color: var(--am-warning-text); }
.ann-mapping-list { margin: 0; padding: 0; list-style: none; }
.ann-mapping-labels, .ann-mapping-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 13px minmax(0, 1.2fr);
  align-items: center;
  gap: 5px;
  min-inline-size: 0;
}
.ann-mapping-labels > :last-child { grid-column: 3; }
.ann-mapping-row--workflow { grid-template-columns: minmax(0, 1fr) 13px minmax(0, 1fr) auto; }
.ann-mapping-row svg { color: var(--am-text-muted); }
.ann-mapping-row input {
  inline-size: 100%;
  min-inline-size: 0;
  padding-inline: 6px;
}
.ann-mapping-row :deep(.ui-select) { min-inline-size: 0; }
.ann-mapping-row :deep(.ui-select__button) { padding-inline: 6px; gap: 4px; }
</style>
