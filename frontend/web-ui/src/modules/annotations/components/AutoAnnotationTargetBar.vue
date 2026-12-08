<script setup lang="ts">
import { BookmarkPlus, ExternalLink, RefreshCw, Trash2 } from '@lucide/vue'
import Button from '@/shared/ui/components/Button.vue'
import Select from '@/shared/ui/components/Select.vue'
import StatusBadge from '@/shared/ui/data-display/StatusBadge.vue'
import TabList, { type TabListItem } from '@/shared/ui/navigation/TabList.vue'
import { useAnnotationText } from '../composables/useAnnotationText'
import type {
  AutoAnnotationSource,
  WorkflowAutoAnnotationSource,
} from '../services/auto-annotation.service'
import {
  formatWorkflowModelSessionBadge,
  isCpuWorkflowSession,
} from '../services/auto-annotation.service'

const props = defineProps<{
  sourceKind: 'deployment' | 'workflow-app'
  sourceTabs: TabListItem[]
  selectedTemplateId: string
  templateOptions: Array<{ value: string; label: string; description?: string }>
  valid: boolean
  busy: boolean
  loading: boolean
  workflowSupportedTask: boolean
  supportedTask: boolean
  workflowRuntimeId: string
  workflowSource?: WorkflowAutoAnnotationSource
  workflowSourceOptions: Array<{ value: string; label: string; description?: string }>
  workflowSourceOffset: number
  workflowSourcesCount: number
  sourceId: string
  source?: AutoAnnotationSource
  sourceOptions: Array<{ value: string; label: string; description?: string }>
  sourceOffset: number
  sourcesCount: number
}>()

const emit = defineEmits<{
  'update:sourceKind': [value: 'deployment' | 'workflow-app']
  'update:workflowRuntimeId': [value: string]
  'update:sourceId': [value: string]
  'update:workflowSourceOffset': [value: number]
  'update:sourceOffset': [value: number]
  applyTemplate: [id: string]
  openSaveTemplate: []
  removeSelectedTemplate: []
  refresh: []
  openExternal: []
}>()

const { text } = useAnnotationText()
</script>

<template>
  <div class="ann-target-bar">
    <!-- 第一行：来源页签 + 模板与全局动作（同一水平对齐基线） -->
    <div class="ann-target-bar__row">
      <TabList
        :model-value="sourceKind"
        :tabs="sourceTabs"
        :label="text('自动标注来源', 'Auto-label source kind')"
        variant="soft"
        @update:model-value="emit('update:sourceKind', $event as 'deployment' | 'workflow-app')"
      />

      <div class="ann-target-bar__actions">
        <div class="ann-template-bar">
          <Select
            :model-value="selectedTemplateId"
            floating
            :options="templateOptions"
            :aria-label="text('配置模板', 'Configuration template')"
            @update:model-value="emit('applyTemplate', String($event))"
          />
          <Button size="sm" variant="secondary" :disabled="!valid || busy" @click="emit('openSaveTemplate')">
            <BookmarkPlus :size="14" />
            {{ text('保存为模板', 'Save template') }}
          </Button>
          <Button
            v-if="selectedTemplateId"
            size="sm"
            variant="secondary"
            icon-only
            :disabled="busy"
            :title="text('删除所选模板', 'Delete template')"
            @click="emit('removeSelectedTemplate')"
          >
            <Trash2 :size="14" />
          </Button>
        </div>
        <Button size="sm" variant="secondary" :disabled="loading" @click="emit('refresh')">
          <RefreshCw :size="14" />
          {{ text('刷新', 'Refresh') }}
        </Button>
        <Button size="sm" variant="secondary" @click="emit('openExternal')">
          <ExternalLink :size="14" />
          {{ sourceKind === 'workflow-app' ? text('前往应用', 'Workflow Apps') : text('查看部署', 'Deployments') }}
        </Button>
      </div>
    </div>

    <!-- 第二行：目标实例选择器 + 同行版本/设备状态徽章 -->
    <div
      v-if="(sourceKind === 'workflow-app' && workflowSupportedTask) || (sourceKind === 'deployment' && supportedTask)"
      class="ann-target-bar__target-row"
    >
      <div class="ann-target-bar__picker">
        <template v-if="sourceKind === 'workflow-app'">
          <Select
            :model-value="workflowRuntimeId"
            floating
            :options="workflowSourceOptions"
            :aria-label="text('本地 Workflow 应用', 'Workflow app instance')"
            @update:model-value="emit('update:workflowRuntimeId', String($event))"
          />
          <Button
            v-if="workflowSourceOffset > 0"
            size="sm"
            variant="ghost"
            @click="emit('update:workflowSourceOffset', Math.max(0, workflowSourceOffset - 20))"
          >
            {{ text('上一页', 'Prev') }}
          </Button>
          <Button
            v-if="workflowSourcesCount === 20"
            size="sm"
            variant="ghost"
            @click="emit('update:workflowSourceOffset', workflowSourceOffset + 20)"
          >
            {{ text('下一页', 'Next') }}
          </Button>
        </template>
        <template v-else>
          <Select
            :model-value="sourceId"
            floating
            :options="sourceOptions"
            :aria-label="text('训练部署', 'Training deployment')"
            @update:model-value="emit('update:sourceId', String($event))"
          />
          <Button
            v-if="sourceOffset > 0"
            size="sm"
            variant="ghost"
            @click="emit('update:sourceOffset', Math.max(0, sourceOffset - 20))"
          >
            {{ text('上一页', 'Prev') }}
          </Button>
          <Button
            v-if="sourcesCount === 20"
            size="sm"
            variant="ghost"
            @click="emit('update:sourceOffset', sourceOffset + 20)"
          >
            {{ text('下一页', 'Next') }}
          </Button>
        </template>
      </div>

      <div v-if="sourceKind === 'workflow-app' && workflowSource" class="ann-target-bar__meta">
        <span>{{ text('应用名称', 'App') }}: <strong>{{ workflowSource.name }}</strong></span>
        <span>{{ text('版本', 'Version') }}: <strong>{{ workflowSource.display_version || workflowSource.workflow_app_version_id || '—' }}</strong></span>
        <StatusBadge
          with-dot
          :tone="workflowSource.ready ? 'success' : 'danger'"
          :label="workflowSource.ready ? text('运行中 · 可用', 'Running · Ready') : text('未启动', 'Stopped')"
        />
        <StatusBadge
          v-for="sess in workflowSource.model_sessions ?? []"
          :key="`${sess.loader_node_id}:${sess.model_asset_id}`"
          :tone="isCpuWorkflowSession(sess) ? 'warning' : 'info'"
          :label="formatWorkflowModelSessionBadge(sess)"
        />
      </div>

      <div v-else-if="sourceKind === 'deployment' && source" class="ann-target-bar__meta">
        <span>{{ text('模型版本', 'Model version') }}: <strong>{{ source.model_version_id }}</strong></span>
        <span>{{ text('后端', 'Backend') }}: <strong>{{ source.backend }}</strong></span>
        <span>{{ text('设备', 'Device') }}: <strong>{{ source.device }}</strong></span>
        <StatusBadge
          with-dot
          :tone="source.ready ? 'success' : 'danger'"
          :label="source.ready ? text('已就绪', 'Ready') : text('未启动', 'Unavailable')"
        />
      </div>
    </div>
  </div>
</template>

<style scoped>
.ann-target-bar {
  display: grid;
  gap: 12px;
  padding-bottom: 14px;
  border-bottom: 1px solid var(--am-border);
}
.ann-target-bar__row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px 14px;
}
.ann-target-bar__target-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px 16px;
}
.ann-target-bar__picker {
  display: flex;
  align-items: center;
  gap: 8px;
  flex: 0 1 360px;
  min-width: 240px;
}
.ann-target-bar__picker :deep(.ui-select) {
  flex: 1;
  min-width: 0;
}
.ann-target-bar__actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}
.ann-template-bar {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}
.ann-template-bar :deep(.ui-select) {
  min-width: 220px;
}
.ann-target-bar__actions :deep(.ui-select__trigger),
.ann-target-bar__picker :deep(.ui-select__trigger) {
  min-height: 34px;
  height: 34px;
}
.ann-target-bar__actions :deep(.ui-button) {
  min-height: 34px;
}
.ann-target-bar__meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 14px;
  font-size: 12px;
  color: var(--am-text-muted);
}
.ann-target-bar__meta strong {
  color: var(--am-text-strong);
}
</style>
