<template>
  <ConfirmDialog size="wide" panel-class="app-layout-dialog" scroll-body :title="t('workflowEditor.appMode.configTitle')" :confirm-label="t('workflowEditor.appMode.apply')" :cancel-label="t('common.cancel')" :confirm-disabled="!canApply" confirm-variant="primary" initial-focus="first-field" @cancel="emit('close')" @confirm="apply">
    <div class="app-mode-dialog">
      <label class="app-mode-dialog__title">
        <span>{{ t('workflowEditor.appMode.pageTitle') }}</span>
        <input v-model="title" data-dialog-initial-focus type="text" maxlength="128" :placeholder="applicationTitle" />
      </label>

      <div class="app-mode-dialog__workspace">
        <WorkflowAppModeLayout :panels="selectedDisplays" :active="active" @select="selectPanel" @reorder="reorder" @resize="resize" />
        <div ref="outputs" class="app-mode-dialog__outputs">
          <strong>{{ pt('standalone') }} · {{ selectedDisplays.length }} / {{ rows.length }}</strong>
          <p v-if="rows.length === 0">{{ t('workflowEditor.appMode.noPreviewOutputs') }}</p>
          <TransitionGroup name="app-mode-display-list" tag="div" class="app-mode-dialog__row-list">
            <div
              v-for="row in rows"
              :key="identity(row)"
              class="app-mode-dialog__row" :data-order="selectedIndex(row)"
              @focusin="active = row" @click="active = row"
              :class="{ 'app-mode-dialog__row--invalid': row.invalid, 'is-active': active === row && row.selected }"
            >
              <span class="app-mode-dialog__identity">
                <strong :title="row.node_title"><span v-if="row.selected">{{ selectedIndex(row) + 1 }} · </span>{{ row.node_title }}</strong>
                <small v-if="row.invalid">{{ t('workflowEditor.appMode.invalidReference') }}</small>
              </span>
              <label class="app-mode-dialog__selection">
                <input v-model="row.selected" type="checkbox" :aria-label="`${panelLabel(row)} · ${row.node_title} · ${row.node_id}`" />
                <span>{{ panelLabel(row) }}</span>
              </label>
              <div class="app-mode-dialog__panel-controls">
                <label class="app-mode-dialog__control">
                  <span>{{ pt('panelTitle') }}</span>
                  <input v-model="row.title" class="app-mode-dialog__display-title" type="text" maxlength="128" :placeholder="row.node_title" :aria-label="`${row.node_title} · ${row.node_id} · ${pt('panelTitle')}`" :disabled="!row.selected" />
                </label>
                <label class="app-mode-dialog__control">
                  <span>{{ pt('width') }}</span>
                  <Select v-model="row.size" :options="sizeOptions" :disabled="!row.selected" :aria-label="`${row.node_title} · ${row.node_id} · ${pt('width')}`" fit-options />
                </label>
                <label class="app-mode-dialog__control">
                  <span>{{ pt('height') }}</span>
                  <Select :model-value="row.rows ?? 1" :options="heightOptions" :disabled="!row.selected"
                    :aria-label="`${row.node_title} · ${row.node_id} · ${pt('height')}`" fit-options @update:model-value="row.rows = Number($event)" />
                </label>
                <span class="app-mode-dialog__order">
                  <button type="button" :aria-label="t('workflowEditor.appMode.moveUp')" :disabled="!row.selected || isFirstSelected(row)" @click="moveSelected(row, -1)">↑</button>
                  <button type="button" :aria-label="t('workflowEditor.appMode.moveDown')" :disabled="!row.selected || isLastSelected(row)" @click="moveSelected(row, 1)">↓</button>
                </span>
              </div>
              <div v-if="row.renderer === 'image-preview'" class="app-mode-dialog__usage">
                <span>{{ pt('presentation') }}</span>
                <template v-if="row.presentationSource">
                  <strong>{{ row.presentationSource.title }}</strong>
                  <span v-if="!row.presentationSource.enabled" class="app-mode-dialog__warning">{{ pt('disabled') }}</span>
                  <button type="button" :aria-label="`${pt('locate')} · ${row.presentationSource.title} · ${row.presentationSource.nodeId}`" @click="emit('locate', row.presentationSource.nodeId)">{{ pt('locate') }}</button>
                </template>
                <span v-else-if="!row.resultSource">{{ pt('imageOnly') }}</span>
                <template v-if="row.resultSource"><strong>{{ row.resultSource.title }}</strong><span v-if="!row.resultSource.enabled" class="app-mode-dialog__warning">{{ pt('disabled') }}</span><button type="button" @click="emit('locate',row.resultSource.nodeId)">{{ pt('locate') }}</button></template>
              </div>
              <div v-if="row.widget?.interactive" class="app-mode-dialog__usage">
                <template v-if="row.widget.entryId">
                  <strong>{{ pt('source') }} · {{ row.widget.entryId }}</strong>
                  <button type="button" @click="emit('locate', row.widget.entryId)">{{ pt('locate') }}</button>
                </template>
                <span v-else class="app-mode-dialog__warning">{{ pt('unbound') }}</span>
              </div>
              <div v-if="!row.widget && ['value-display','value-preview'].includes(row.renderer || '')" class="app-mode-dialog__usage-list" aria-live="polite">
                <div v-for="target in imageUses(row)" :key="target.nodeId" class="app-mode-dialog__usage">
                  <span>{{ pt(target.visible ? 'shownWith' : 'connectedHidden') }}</span>
                  <strong>{{ target.title }}</strong>
                  <span v-if="!target.enabled" class="app-mode-dialog__warning">{{ pt('disabled') }}</span>
                  <button type="button" :aria-label="`${pt('locate')} · ${target.title} · ${target.nodeId}`" @click="emit('locate', target.nodeId)">{{ pt('locate') }}</button>
                </div>
                <span v-if="!row.selected && !imageUses(row).some(target => target.visible)">{{ pt('notOnPage') }}</span>
              </div>
            </div>
          </TransitionGroup>
        </div>
      </div>

    </div>
    <template v-if="config" #leading-actions><Button variant="danger" @click="emit('remove')">{{ t('workflowEditor.appMode.remove') }}</Button></template>
  </ConfirmDialog>
</template>

<script setup lang="ts">
import { displayRole } from '../node-roles'
import { computed, nextTick, ref } from 'vue'
import { useI18n } from 'vue-i18n'

import Button from '@/shared/ui/components/Button.vue'
import ConfirmDialog from '@/shared/ui/components/ConfirmDialog.vue'
import Select from '@/shared/ui/components/Select.vue'
import WorkflowAppModeLayout from './WorkflowAppModeLayout.vue'
import { GRID_FORMAT, WORKFLOW_APP_MODE_FORMAT, needsGrid, panelWidths, panelSizes } from '../app-mode/workflow-app-mode'
import { presentationMessages } from '../app-mode/presentation-messages'
import type {
  WorkflowAppModeConfig,
  WorkflowAppModeDisplayCandidate,
  WorkflowAppModeDisplaySize,
} from '../app-mode/workflow-app-mode'

interface EditableDisplay extends WorkflowAppModeDisplayCandidate {
  selected: boolean
  invalid: boolean
}

const props = defineProps<{
  applicationTitle: string
  config: WorkflowAppModeConfig | null
  candidates: WorkflowAppModeDisplayCandidate[]
}>()

const emit = defineEmits<{
  locate: [nodeId: string]
  close: []
  remove: []
  apply: [config: WorkflowAppModeConfig]
}>()

const { t } = useI18n()
const { t: pt } = useI18n({ useScope: 'local', messages: presentationMessages })

const candidates = props.candidates.map(candidate => ({
  ...candidate,
  renderer: candidate.renderer ?? displayRole(candidate.node_type_id ?? ''),
}))
const candidatesByIdentity = new Map(candidates.map((candidate) => [identity(candidate), candidate]))
const configuredIdentities = new Set((props.config?.displays ?? []).map((display) => identity(display)))
const title = ref(props.config?.title ?? '')
const rows = ref<EditableDisplay[]>([
  ...(props.config?.displays ?? []).map((display) => {
    const candidate = candidatesByIdentity.get(identity(display))
    return {
      ...(candidate ?? {
        ...display,
        node_title: display.node_id,
        output_title: display.output_port,
      }),
      selected: true,
      invalid: !candidate,
      title: display.title,
      size: display.size,
      rows: display.rows ?? 1,
    }
  }),
  ...candidates
    .filter((candidate) => !configuredIdentities.has(identity(candidate)))
    .map((candidate) => ({ ...candidate, selected: false, invalid: false })),
])
const sizeOptions = panelSizes.map(value => ({ value, label: panelWidths[value] }))
const heightOptions = computed(() => [1, 2, 3].map(n => ({ value: n, label: pt('rowCount', { n }) })))
const outputs = ref<HTMLElement>()
const active = ref<EditableDisplay>()
const selectedDisplays = computed(() => rows.value.filter((row) => row.selected))
const hasInvalidSelection = computed(() => selectedDisplays.value.some(row => row.invalid || (row.widget?.interactive && !row.widget.entryId) || row.presentationSource?.enabled === false || row.resultSource?.enabled===false))
const canApply = computed(() => selectedDisplays.value.length > 0 && !hasInvalidSelection.value
  && title.value.trim().length <= 128
  && selectedDisplays.value.every(row => row.title.trim().length <= 128 && panelSizes.includes(row.size) && [1, 2, 3].includes(row.rows ?? 1)))

/** 用途只由当前连线和布局推导，绝不持久化另一套显示开关。 */
function imageUses(row: EditableDisplay) {
  return (row.connectedImages ?? []).map(target => {
    const imageRow = rows.value.find(item => item.node_id === target.nodeId && item.output_port === 'body')
    return {
      ...target,
      title: imageRow?.title.trim() || target.title,
      visible: Boolean(target.enabled && imageRow?.selected && !imageRow.invalid),
    }
  })
}

function panelLabel(row: EditableDisplay): string {
  if (row.widget?.interactive) return pt('controlPanel')
  if (row.renderer === 'image-preview') return pt('imagePanel')
  if (row.renderer === 'value-display') return pt(imageUses(row).some(target => target.visible) ? 'extraPanel' : 'separatePanel')
  return pt('dataPanel')
}

function identity(display: Pick<WorkflowAppModeDisplayCandidate, 'node_id' | 'output_port'>): string {
  return `${display.node_id}\u0000${display.output_port}`
}

function apply(): void {
  if (!canApply.value) return
  emit('apply', {
    format_id: selectedDisplays.value.some(needsGrid) ? GRID_FORMAT : WORKFLOW_APP_MODE_FORMAT,
    title: title.value.trim(),
    displays: selectedDisplays.value.map((row) => ({
      node_id: row.node_id,
      output_port: row.output_port,
      title: row.title.trim(),
      size: row.size,
      ...(row.rows && row.rows > 1 ? { rows: row.rows } : {}),
    })),
  })
}

function selectedIndex(row: EditableDisplay): number {
  return selectedDisplays.value.indexOf(row)
}

function isFirstSelected(row: EditableDisplay): boolean {
  return selectedIndex(row) <= 0
}

function isLastSelected(row: EditableDisplay): boolean {
  return selectedIndex(row) === selectedDisplays.value.length - 1
}

function moveSelected(row: EditableDisplay, direction: -1 | 1): void {
  const index = selectedIndex(row)
  reorder(index, index + direction)
}

function selectPanel(index: number) {
  active.value = selectedDisplays.value[index]
  outputs.value?.querySelector<HTMLElement>(`[data-order="${index}"]`)?.scrollIntoView?.({ block: 'nearest' })
}

function reorder(from: number, to: number) {
  const selected = selectedDisplays.value.slice()
  if (!selected[from] || !selected[to] || from === to) return
  selected.splice(to, 0, ...selected.splice(from, 1))
  let index = 0
  rows.value = rows.value.map(row => row.selected ? selected[index++]! : row)
  void nextTick(() => selectPanel(to))
}

function resize(index: number, size: WorkflowAppModeDisplaySize, height: number) {
  const row = selectedDisplays.value[index]
  if (!row) return
  active.value = row
  row.size = size
  row.rows = height
}
</script>

<style scoped>
:global(.confirm-dialog.confirm-dialog--wide.app-layout-dialog) { width: min(1200px, calc(100vw - 36px)); max-height: min(900px, calc(100dvh - 36px)); }
.app-mode-dialog__workspace { display: grid; grid-template-columns: minmax(0, 1fr) minmax(445px, 43%); gap: 20px; height: clamp(310px, calc(100dvh - 268px), 640px); }
.app-mode-dialog__outputs { grid-template-rows: 36px minmax(0, 1fr); min-height: 0; }
.app-mode-dialog__outputs > strong { align-self: center; }
.app-mode-dialog__row-list { align-content: start; padding-right: 4px; overflow-y: auto; }
.app-mode-dialog__row.is-active { border-color: var(--am-action-primary); }
.app-mode-dialog__order { padding-bottom: 4px; }
.app-mode-dialog__identity strong span { color: var(--am-text-muted); }
@media (max-width: 920px) {
  .app-mode-dialog__workspace { grid-template-columns: minmax(0, 1fr); height: auto; }
  .app-mode-dialog__workspace > section { max-height: 300px; }
  .app-mode-dialog__outputs { grid-template-rows: auto auto; }
  .app-mode-dialog__row-list { overflow: visible; }
}
.app-mode-dialog__usage, .app-mode-dialog__usage-list { grid-column: 1 / -1; min-width: 0; font-size: 13px; }
.app-mode-dialog__usage { display: flex; align-items: center; flex-wrap: wrap; gap: 6px 10px; }
.app-mode-dialog__usage-list { display: grid; gap: 8px; }
.app-mode-dialog__usage strong { overflow-wrap: anywhere; }
.app-mode-dialog__usage button { border: 0; border-radius: var(--am-radius-sm); background: transparent; color: var(--am-action-primary); cursor: pointer; padding: 4px 6px; }
.app-mode-dialog__usage button:focus-visible { outline: 2px solid var(--am-action-primary); outline-offset: 2px; }
.app-mode-dialog__warning { color: var(--am-danger-text); }
.app-mode-dialog__selection { display: flex; align-items: center; gap: 8px; font-size: 13px; cursor: pointer; }
.app-mode-dialog__panel-controls { grid-column: 1 / -1; display: grid; grid-template-columns: minmax(0, 1fr) 84px 78px auto; align-items: end; gap: 8px; }
.app-mode-dialog__panel-controls :deep(.ui-select__button) { min-height: 38px; }
.app-mode-dialog__control { display: grid; gap: 6px; min-width: 0; font-size: 12px; color: var(--am-text-muted); }
.app-mode-dialog { display: grid; gap: 16px; min-width: 0; color: var(--am-text); }
.app-mode-dialog__title { display: grid; gap: 8px; }
.app-mode-dialog__title > span, .app-mode-dialog__outputs > strong { font-size: 13px; font-weight: 700; }
.app-mode-dialog input[type='text'] { min-width: 0; width: 100%; height: 38px; padding: 0 10px; border: 1px solid var(--am-border-strong); border-radius: var(--am-radius-md); background: var(--am-input); color: var(--am-text); }
.app-mode-dialog__outputs, .app-mode-dialog__row-list { display: grid; gap: 12px; min-width: 0; }
.app-mode-dialog__outputs > p { margin: 0; padding: 12px; border: 1px solid var(--am-border); border-radius: var(--am-radius-md); background: var(--am-surface); color: var(--am-text-muted); }
.app-mode-dialog__row { display: grid; grid-template-columns: minmax(0, 1fr) auto; align-items: center; gap: 12px; padding: 12px; border: 1px solid var(--am-border); border-radius: var(--am-radius-md); background: var(--am-surface); }
.app-mode-dialog__row--invalid { border-color: var(--am-danger-border); background: var(--am-danger-surface); }
.app-mode-dialog__identity { min-width: 0; }
.app-mode-dialog__identity strong, .app-mode-dialog__identity small { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.app-mode-dialog__identity small { color: var(--am-text-muted); }
.app-mode-dialog__row--invalid .app-mode-dialog__identity small:last-child { color: var(--am-danger-text); }
.app-mode-dialog__order { display: flex; justify-content: flex-end; gap: 4px; }
.app-mode-dialog__order button { width: 28px; height: 28px; border: 1px solid var(--am-border); border-radius: var(--am-radius-sm); background: var(--am-surface); color: var(--am-text); cursor: pointer; }
.app-mode-dialog__order button:hover:not(:disabled) { border-color: var(--am-action-primary); background: var(--am-row-hover); }
.app-mode-dialog__order button:disabled { opacity: .35; cursor: default; }
.app-mode-display-list-move { transition: transform 180ms cubic-bezier(0.2, 0.8, 0.2, 1); }
@media (max-width: 720px) {
  .app-mode-dialog__row { grid-template-columns: minmax(0, 1fr); }
  .app-mode-dialog__panel-controls { grid-template-columns: 1fr 1fr; }
  .app-mode-dialog__control:first-child, .app-mode-dialog__order { grid-column: 1 / -1; }
}
@media (prefers-reduced-motion: reduce) { .app-mode-display-list-move { transition: none; } }
</style>
