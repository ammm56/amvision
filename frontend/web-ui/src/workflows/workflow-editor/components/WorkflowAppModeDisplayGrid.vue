<template>
  <section ref="grid" class="app-mode-displays" @keydown.esc="restore" :class="{ 'app-mode-displays--widgets': config.displays.every(d => widgets?.[d.node_id]) }">
    <article
      v-for="slot in config.displays"
      :key="identity(slot)"
      v-show="!expanded || expanded === identity(slot)"
      :style="panelStyle(slot)"
      class="app-mode-displays__slot"
      :class="[
        { 'is-expanded': expanded === identity(slot) },
        `app-mode-displays__slot--${slot.size}`,
        `app-mode-displays__slot--${display(slot)?.kind || 'empty'}`,
      ]"
    >
      <header>
        <strong :title="title(slot)">{{ title(slot) }}</strong>
        <Button
          v-if="widgets?.[slot.node_id] || display(slot)"
          size="sm"
          variant="secondary"
          type="button"
          :title="expanded ? pt('restore') : t('workflowEditor.appMode.openDisplay', { title: title(slot) })"
          :aria-label="expanded ? pt('restore') : t('workflowEditor.appMode.openDisplay', { title: title(slot) })"
          @click="open(slot)"
        >
          <Minimize2 v-if="expanded" :size="16" />
          <Maximize2 v-else :size="16" />
        </Button>
      </header>
      <WorkflowAppModeWidget
        v-if="widgets?.[slot.node_id]"
        :widget="widgets[slot.node_id]!"
        :current-run="currentRuns?.get(slot.node_id)"
        :title="title(slot)"
        :display="display(slot)"
        :disabled-reason="disabledReasons?.get(widgets[slot.node_id]!.entryId ?? '')"
        :disabled="!enabledEntries?.has(widgets[slot.node_id]!.entryId ?? '')"
        :busy="Boolean(pending)"
        :sent="sent === slot.node_id"
        @send="emit('send', slot.node_id, $event)"
      />
      <WorkflowNodePreviewDisplay
        v-else-if="display(slot)"
        :display="display(slot)!"
        :fallback-title="slot.title || slot.output_port"
        :tooltip="display(slot)!.title"
        @open-display="emit('openDisplay', $event)"
        @open-image="emit('openImage', $event)"
      />
      <div v-else class="app-mode-displays__empty">
        {{ hasRun ? t('workflowEditor.appMode.noCurrentOutput') : t('workflowEditor.appMode.waitingOutput') }}
      </div>
    </article>
  </section>
</template>

<script setup lang="ts">
import { panelStyle } from '../app-mode/workflow-app-mode'
import { nextTick, ref } from 'vue'
import { presentationMessages } from '../app-mode/presentation-messages'
import { Maximize2, Minimize2 } from '@lucide/vue'
import { useI18n } from 'vue-i18n'

import Button from '@/shared/ui/components/Button.vue'
import WorkflowAppModeWidget from './WorkflowAppModeWidget.vue'
import type { RuntimeWidget, WorkflowAppModeConfig, WorkflowAppModeDisplay } from '../app-mode/workflow-app-mode'
import type { PreviewNodeDisplay, PreviewViewerImage } from '../preview/useWorkflowPreviewDisplays'
import WorkflowNodePreviewDisplay from './WorkflowNodePreviewDisplay.vue'

const props = defineProps<{
  config: WorkflowAppModeConfig
  displays: Record<string, PreviewNodeDisplay>
  nodeTitles: Record<string, string>
  hasRun: boolean
  widgets?: Record<string, RuntimeWidget>
  currentRuns?: Map<string, string>
  enabledEntries?: Set<string>
  disabledReasons?: Map<string, string>
  pending?: string
  sent?: string
}>()
const emit = defineEmits<{
  send: [nodeId: string, value: string | boolean | number]
  openDisplay: [display: PreviewNodeDisplay]
  openImage: [image: PreviewViewerImage]
}>()
const { t } = useI18n()
const { t: pt } = useI18n({ useScope: 'local', messages: presentationMessages })
const grid = ref<HTMLElement>()
const expanded = ref('')
let scrollTop = 0

function restore() {
  if (!expanded.value) return
  expanded.value = ''
  void nextTick(() => {
    if (grid.value) grid.value.scrollTop = scrollTop
  })
}

function identity(slot: Pick<WorkflowAppModeDisplay, 'node_id' | 'output_port'>): string {
  return JSON.stringify([slot.node_id, slot.output_port])
}

function display(slot: WorkflowAppModeDisplay): PreviewNodeDisplay | null {
  return props.displays[identity(slot)] ?? null
}

function title(slot: WorkflowAppModeDisplay): string {
  return slot.title || props.nodeTitles[slot.node_id] || display(slot)?.title || slot.output_port
}

function open(slot: WorkflowAppModeDisplay): void {
  // 原位放大控件，保留输入、趋势历史和第三方界面实例。
  if (expanded.value) return restore()
  if (props.widgets?.[slot.node_id]) {
    scrollTop = grid.value?.scrollTop ?? 0
    expanded.value = identity(slot)
    return
  }
  const current = display(slot)
  if (current) emit('openDisplay', current)
}
</script>

<style scoped>
.app-mode-displays { container-type: inline-size; display: grid; grid-template-columns: repeat(12, minmax(0, 1fr)); grid-auto-rows: minmax(240px, 1fr); gap: var(--am-space-lg); align-content: stretch; width: 100%; height: 100%; min-width: 0; min-height: 0; overflow-x: hidden; overflow-y: auto; }
.app-mode-displays--widgets { grid-auto-rows: minmax(164px, 1fr); }
.app-mode-displays--widgets .app-mode-displays__slot > header { height: 44px; padding-block: 5px; }
.app-mode-displays__slot { grid-column: span var(--cols-4); grid-row: span var(--panel-rows); display: grid; grid-template-rows: auto minmax(0, 1fr); min-width: 0; min-height: 0; overflow: hidden; border: 1px solid var(--am-border); border-radius: var(--am-radius-md); background: var(--am-surface); color: var(--am-text); }
@container (width < 904px) { .app-mode-displays__slot { grid-column: span var(--cols-3); } }
@container (width < 684px) { .app-mode-displays__slot { grid-column: span var(--cols-2); } }
@container (width < 460px) { .app-mode-displays__slot { grid-column: 1 / -1; grid-row: auto; } }
.app-mode-displays__slot.is-expanded { grid-column: 1 / -1; grid-row: auto; }
.app-mode-displays__slot > header { display: flex; align-items: center; justify-content: space-between; gap: var(--am-space-md); min-height: 44px; padding: var(--am-space-md) var(--am-space-lg); border-bottom: 1px solid var(--am-border); color: var(--am-text-strong); }
.app-mode-displays__slot > header strong { min-width: 0; white-space: nowrap; text-overflow: ellipsis; overflow: hidden; }
.app-mode-displays__slot > header button { flex: 0 0 32px; width: 32px; height: 32px; padding: 0; }
.app-mode-displays__empty { display: grid; place-items: center; min-height: 0; padding: var(--am-space-lg); overflow: hidden; color: var(--am-text-muted); background: var(--am-surface-soft); text-align: center; }
.app-mode-displays :deep(.workflow-graph-node-preview) { height: 100%; min-height: 0; margin: 0; overflow: hidden; border: 0; border-radius: 0; }
.app-mode-displays :deep(.workflow-graph-node-preview__empty) { border-color: var(--am-border); }
.app-mode-displays__slot--image { align-self: stretch; }
.app-mode-displays__slot--image :deep(.workflow-graph-node-preview) { height: 100%; grid-template-rows: minmax(0, 1fr); }
.app-mode-displays__slot--image :deep(.workflow-graph-node-preview--results) { grid-template-rows:minmax(0,1fr) minmax(80px,30%); }
.app-mode-displays__slot--image :deep(.workflow-image-results) { max-height:none; }
.app-mode-displays__slot--image :deep(.workflow-graph-node-preview__image-frame) { width: 100%; height: 100%; min-height: 0; }
.app-mode-displays__slot--image :deep(.workflow-graph-node-preview__image-frame img) { display: block; width: 100%; height: 100%; min-height: 0; object-fit: contain; }
.app-mode-displays__slot--value :deep(.workflow-graph-node-preview) { position: relative; overflow: hidden; }
.app-mode-displays__slot--value :deep(.workflow-graph-node-preview__json) { position: absolute; inset: 6px; min-height: 0; max-height: none; overflow-y: auto; }
@media (max-height: 800px), (max-width: 1280px) {
  .app-mode-displays { gap: var(--am-space-md); }
  .app-mode-displays__slot > header { padding: 6px 12px; }
}
</style>
