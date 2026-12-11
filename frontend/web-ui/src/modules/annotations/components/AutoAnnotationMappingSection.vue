<script setup lang="ts">
import { Plus, Sparkles, Trash2 } from '@lucide/vue'
import Button from '@/shared/ui/components/Button.vue'
import Select from '@/shared/ui/components/Select.vue'
import ResourceTable from '@/shared/ui/data-display/ResourceTable.vue'
import StatusBadge from '@/shared/ui/data-display/StatusBadge.vue'
import { useAnnotationText } from '../composables/useAnnotationText'
import type {
  AutoAnnotationSource,
  WorkflowAutoAnnotationSource,
} from '../services/auto-annotation.service'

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

function mappingSummaryLabel(value: string | undefined) {
  if (!value) return text('待配置', 'Unmapped')
  if (value === 'ignore') return text('忽略', 'Ignore')
  return text('映射', 'Mapped')
}

function mappingTone(value: string | undefined) {
  if (!value) return 'warning'
  if (value === 'ignore') return 'neutral'
  return 'success'
}
</script>

<template>
  <div class="ann-auto-mapping">
    <template v-if="sourceKind === 'workflow-app' && workflowSource">
      <div v-if="workflowSource.text_inputs.length" class="ann-wf-prompts">
        <div class="ann-panel-heading">
          <strong>{{ text('文本 / 提示输入（全批次共用）', 'Text / prompt inputs') }}</strong>
          <Button
            v-if="hasCategories"
            size="sm"
            variant="ghost"
            @click="emit('fillFromCategories')"
          >
            <Sparkles :size="14" />
            {{ text('从作业类别填充提示与映射', 'Fill prompts & mappings') }}
          </Button>
        </div>
        <div class="ann-wf-prompts__grid">
          <label v-for="item in workflowSource.text_inputs" :key="item.binding_id" class="field">
            <span>
              {{ item.label || item.binding_id }}
              <template v-if="item.required"> ({{ text('必填', 'Required') }})</template>
            </span>
            <input
              :value="workflowTextInputs[item.binding_id] ?? ''"
              type="text"
              :placeholder="text('输入提示词或分类文本', 'Enter prompt or text')"
              :aria-label="`${text('文本输入', 'Text input')} ${item.label || item.binding_id}`"
              @input="emit('setWorkflowTextInput', item.binding_id, ($event.target as HTMLInputElement).value)"
            />
          </label>
        </div>
      </div>

      <div class="ann-mapping-section">
        <div class="ann-panel-heading">
          <strong>{{ text('类别映射', 'Class mapping') }}</strong>
          <div class="ann-row-actions">
            <Button size="sm" variant="ghost" @click="emit('seedWorkflowMappings')">
              <Sparkles :size="14" />
              {{ text('重置为作业类别', 'Reset to job classes') }}
            </Button>
            <Button size="sm" variant="secondary" @click="emit('addWorkflowMappingRow')">
              <Plus :size="14" />
              {{ text('添加映射', 'Add mapping') }}
            </Button>
          </div>
        </div>

        <ResourceTable class="ann-table-wrap ann-table" :label="text('Workflow 类别映射表', 'Workflow category mapping table')">
          <colgroup>
            <col style="width: auto" />
            <col style="width: 35%" />
            <col style="width: 58px" />
            <col style="width: 38px" />
          </colgroup>
          <thead>
            <tr>
              <th>{{ text('应用输出类别值', 'Output value') }}</th>
              <th>{{ text('目标标注类别', 'Target class') }}</th>
              <th>{{ text('状态', 'Status') }}</th>
              <th>{{ text('操作', 'Action') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in workflowMappings" :key="row.id">
              <td>
                <input
                  v-model="row.outputKey"
                  type="text"
                  class="ann-inline-input"
                  :placeholder="text('与输出字段值一致，如 bolt', 'Output value, e.g. bolt')"
                  :aria-label="text('应用输出类别值', 'Output category value')"
                  @input="emit('changed')"
                />
              </td>
              <td>
                <Select
                  :model-value="row.target"
                  floating
                  :options="targetCategoryOptions"
                  :aria-label="`${text('目标类别', 'Target class')} ${row.outputKey || row.id}`"
                  @update:model-value="row.target = String($event); emit('changed')"
                />
              </td>
              <td>
                <StatusBadge
                  :tone="mappingTone(row.target)"
                  :label="mappingSummaryLabel(row.target)"
                />
              </td>
              <td class="ann-actions-cell">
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
              </td>
            </tr>
          </tbody>
        </ResourceTable>
      </div>
    </template>

    <template v-else-if="sourceKind === 'deployment' && source">
      <div class="ann-mapping-section">
        <div class="ann-panel-heading">
          <strong>{{ text('类别映射', 'Class mapping') }}</strong>
          <Button size="sm" variant="ghost" @click="emit('resetAutoMapping')">
            <Sparkles :size="14" />
            {{ text('按同名自动匹配', 'Auto-match names') }}
          </Button>
        </div>

        <ResourceTable class="ann-table-wrap ann-table" :label="text('模型类别映射表', 'Category mapping table')">
          <colgroup>
            <col style="width: auto" />
            <col style="width: 44%" />
            <col style="width: 66px" />
          </colgroup>
          <thead>
            <tr>
              <th>{{ text('模型输出类别', 'Model class') }}</th>
              <th>{{ text('目标标注类别', 'Target class') }}</th>
              <th>{{ text('状态', 'Status') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="(name, id) in source.labels" :key="id">
              <td :title="name"><strong class="ann-ellipsis">{{ name }}</strong></td>
              <td>
                <Select
                  :model-value="mapping[id] ?? ''"
                  floating
                  :options="targetCategoryOptions"
                  :aria-label="`${text('映射类别', 'Map class')} ${name}`"
                  @update:model-value="emit('updateDeploymentMapping', Number(id), String($event))"
                />
              </td>
              <td>
                <StatusBadge
                  :tone="mappingTone(mapping[id])"
                  :label="mappingSummaryLabel(mapping[id])"
                />
              </td>
            </tr>
          </tbody>
        </ResourceTable>
      </div>
    </template>
  </div>
</template>

<style scoped>
.ann-auto-mapping {
  display: grid;
  gap: 16px;
  min-width: 0;
}
.ann-wf-prompts {
  display: grid;
  gap: 8px;
}
.ann-wf-prompts__grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 12px;
}
.ann-mapping-section {
  display: grid;
  gap: 8px;
}
.ann-panel-heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
}
.ann-mapping-section :deep(.resource-table th),
.ann-mapping-section :deep(.resource-table td) { padding: 6px 4px; }
.ann-mapping-section :deep(.ui-select) { min-width:0; }
.ann-inline-input {
  width: 100%;
  min-width: 0;
  box-sizing: border-box;
}
</style>
