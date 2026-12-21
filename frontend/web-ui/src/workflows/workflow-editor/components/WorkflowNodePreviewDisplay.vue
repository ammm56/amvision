<template>
  <div
    class="workflow-graph-node-preview"
    :class="{ 'workflow-graph-node-preview--fields': display.payload.type === 'value-display',
      'workflow-graph-node-preview--extension': binding && display.kind === 'value',
      'workflow-graph-node-preview--results':Boolean(display.image?.results) }"
    :title="tooltip"
    @mousedown.stop
    @dblclick.stop="emit('open-display', display)"
  >
    <UiSelect v-if="props.display.variants && props.display.variants.length > 1" v-model="selectedOutput" :aria-label="t('workflowEditor.editor.previewOutputPort')" @click.stop :options="[...(props.display.variants ?? []).flatMap((item) => [{ value: item.outputName, label: String(item.outputName), disabled: false }])]" floating />
    <small v-if="display.payload.paged" class="workflow-graph-node-preview__empty">{{ t('workflowEditor.editor.previewValuePaged') }}</small>
    <small v-if="display.stale" class="workflow-graph-node-preview__empty">{{ t('workflowEditor.editor.previousPreviewResult') }}</small>
    <ExtensionOutlet v-if="binding" :key="display.nodeId + ':' + display.outputName"
      :binding="binding" :snapshot="snapshot" @wheel.stop>
      <template v-if="display.kind === 'value'" #fallback>
        <pre class="json-view workflow-graph-node-preview__json">{{ display.formattedValue }}</pre>
      </template>
    </ExtensionOutlet>
    <template v-if="!binding || display.kind !== 'value'">
    <div
      v-if="display.kind === 'image' && display.image?.src"
      class="workflow-graph-node-preview__image-frame"
      :style="imageFrameStyle(display.image)"
    >
      <img
        :src="display.image.src"
        :alt="display.image.title || fallbackTitle"
        draggable="false"
        @load="loadedSrc = display.image?.src ?? null"
      />
      <div v-if="loadedSrc === display.image.src && display.image.presentation" class="workflow-image-information">
        <WorkflowValueDisplay :payload="display.image.presentation" overlay />
      </div>
      <svg
        v-if="readOverlayViewBox(display.image) && (display.image.overlays.length > 0 || selectedShape)"
        class="workflow-graph-node-preview__overlay"
        :viewBox="readOverlayViewBox(display.image)"
        preserveAspectRatio="xMidYMid meet"
        aria-hidden="true"
      >
        <ImageResultGeometry :shape="selectedShape" />
        <template v-for="(overlay, index) in display.image.overlays" :key="overlayKey(overlay, index)">
          <polygon
            v-if="overlay.pointsXy.length >= 2"
            class="workflow-graph-node-preview__overlay-shape workflow-graph-node-preview__overlay-shape--polygon"
            :points="overlayPoints(overlay)"
          />
          <rect
            v-else-if="overlay.bboxXyxy"
            class="workflow-graph-node-preview__overlay-shape workflow-graph-node-preview__overlay-shape--bbox"
            :x="overlay.bboxXyxy[0]"
            :y="overlay.bboxXyxy[1]"
            :width="bboxWidth(overlay)"
            :height="bboxHeight(overlay)"
          />
          <line
            v-else-if="overlay.lineXyxy"
            class="workflow-graph-node-preview__overlay-shape workflow-graph-node-preview__overlay-shape--line"
            :x1="overlay.lineXyxy[0]"
            :y1="overlay.lineXyxy[1]"
            :x2="overlay.lineXyxy[2]"
            :y2="overlay.lineXyxy[3]"
          />
          <circle
            v-else-if="overlay.circle"
            :class="[
              'workflow-graph-node-preview__overlay-shape',
              'workflow-graph-node-preview__overlay-shape--circle',
              readOverlayKindClass(overlay.kind),
            ]"
            :cx="overlay.circle.centerX"
            :cy="overlay.circle.centerY"
            :r="overlay.circle.radius"
          />
          <template v-if="overlay.circle && overlay.kind === 'selected-circle'">
            <line
              class="workflow-graph-node-preview__overlay-shape workflow-graph-node-preview__overlay-shape--selected-center"
              :x1="overlay.circle.centerX - Math.max(4, overlay.circle.radius * 0.18)"
              :y1="overlay.circle.centerY"
              :x2="overlay.circle.centerX + Math.max(4, overlay.circle.radius * 0.18)"
              :y2="overlay.circle.centerY"
            />
            <line
              class="workflow-graph-node-preview__overlay-shape workflow-graph-node-preview__overlay-shape--selected-center"
              :x1="overlay.circle.centerX"
              :y1="overlay.circle.centerY - Math.max(4, overlay.circle.radius * 0.18)"
              :x2="overlay.circle.centerX"
              :y2="overlay.circle.centerY + Math.max(4, overlay.circle.radius * 0.18)"
            />
          </template>
        </template>
      </svg>
    </div>
    <CloudPreviewPanel v-else-if="display.kind === 'cloud' && display.cloudProjectId" :payload="display.payload" :project-id="display.cloudProjectId" :run-id="display.previewRunId" />
    <div v-else-if="display.kind === 'gallery'" class="workflow-graph-node-preview__gallery">
      <button
        v-for="item in display.galleryItems"
        :key="`${item.nodeId}-${item.objectKey || item.caption}`"
        type="button"
        class="workflow-graph-node-preview__gallery-item"
        @mousedown.stop
        @click.stop="emit('open-image', item)"
      >
        <img v-if="item.src" :src="item.src" :alt="item.caption" draggable="false" />
        <span v-else class="workflow-graph-node-preview__empty">{{ item.statusText }}</span>
      </button>
    </div>
    <WorkflowPreviewTable
      v-else-if="display.kind === 'table'"
      :columns="display.columns"
      :rows="display.rows"
      :empty-text="display.emptyText"
      :max-rows="4"
      compact
    />
    <WorkflowValueDisplay v-else-if="display.payload.type === 'value-display'" :payload="display.payload" @wheel.stop />
    <pre
      v-else-if="display.kind === 'value'"
      class="json-view workflow-graph-node-preview__json"
    >{{ display.formattedValue }}</pre>
    <div v-else class="workflow-graph-node-preview__empty">{{ display.statusText }}</div>
    </template>
    <WorkflowResultTable v-if="display.image?.results" v-model="display.image.selectedResultId" class="workflow-image-results" :table="display.image.results" />
  </div>
</template>

<script setup lang="ts">
import UiSelect from '@/shared/ui/components/Select.vue'
import { useTranslation } from '@/platform/i18n'
import { computed, ref, watch } from 'vue'
import WorkflowPreviewTable from './WorkflowPreviewTable.vue'
import CloudPreviewPanel from '../point-cloud/CloudPreviewPanel.vue'
import WorkflowValueDisplay from './WorkflowValueDisplay.vue'
import WorkflowResultTable from './WorkflowResultTable.vue'
import ExtensionOutlet from '@/platform/extensions/ExtensionOutlet.vue'
import { resolveOutputBinding } from '../preview/extension-output'
import ImageResultGeometry from '@/shared/ui/image-viewer/ImageResultGeometry.vue'
import {selectedResultShape} from '@/shared/ui/image-viewer/result-geometry'
import type { PreviewImageOverlay, PreviewNodeDisplay, PreviewViewerImage } from '../preview/useWorkflowPreviewDisplays'
import type { StyleValue } from 'vue'

const props = defineProps<{
  display: PreviewNodeDisplay
  tooltip: string
  fallbackTitle: string
}>()
const { t } = useTranslation()
const selectedOutput = ref(props.display.outputName)
const loadedSrc = ref<string | null>(null)
watch(() => props.display.variants, (items) => {
  if (!items?.some(item => item.outputName === selectedOutput.value)) selectedOutput.value = props.display.outputName
})
const display = computed(() => props.display.variants?.find(item => item.outputName === selectedOutput.value) ?? props.display)
const binding = computed(() => {
  const item = display.value
  if (item.stale || !item.extensionSource) return null
  return resolveOutputBinding(item.extensionSource, item.nodeTypeId, item.outputName, !!item.previewRunId)
})
const snapshot = computed(() => {
  const item = display.value
  // 图片与点云仍由宿主按原协议管理和释放，不将原始字节传给独立应用。
  const payload = item.kind === 'cloud' || item.kind === 'image' || item.kind === 'gallery'
    ? { type: item.payload.type, state: item.payload.state, pointCount: item.payload.point_count }
    : item.kind === 'table' ? { type: item.payload.type, rows: item.rows.slice(0, 100), columns: item.columns, rowCount: item.rowCount }
    : item.payload
  return { nodeId: item.nodeId, nodeType: item.nodeTypeId, outputName: item.outputName,
    projectId: item.extensionProjectId, runId: item.previewRunId ?? item.workflowRunId, payload, readonly: true }
})
const selectedShape=computed(()=>selectedResultShape(display.value.image?.results,display.value.image?.selectedResultId))

const emit = defineEmits<{
  'open-display': [display: PreviewNodeDisplay]
  'open-image': [image: PreviewViewerImage]
}>()

function readOverlayKindClass(kind: string): string {
  const normalizedKind = kind
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
  return normalizedKind ? `workflow-graph-node-preview__overlay-shape--kind-${normalizedKind}` : ''
}

function readOverlayViewBox(image: PreviewViewerImage | null): string {
  const width = image?.sourceWidth ?? image?.width ?? 0
  const height = image?.sourceHeight ?? image?.height ?? 0
  return width > 0 && height > 0 ? `0 0 ${width} ${height}` : ''
}

function imageFrameStyle(image: PreviewViewerImage | null): StyleValue {
  const width = image?.displayWidth ?? image?.width ?? image?.sourceWidth ?? 0
  const height = image?.displayHeight ?? image?.height ?? image?.sourceHeight ?? 0
  return width > 0 && height > 0 ? { aspectRatio: `${width} / ${height}` } : undefined
}

function overlayKey(overlay: PreviewImageOverlay, index: number): string {
  return `${overlay.kind}:${overlay.id ?? index}`
}

function overlayPoints(overlay: PreviewImageOverlay): string {
  return overlay.pointsXy.map(([pointX, pointY]) => `${pointX},${pointY}`).join(' ')
}

function bboxWidth(overlay: PreviewImageOverlay): number {
  return overlay.bboxXyxy ? Math.max(0, overlay.bboxXyxy[2] - overlay.bboxXyxy[0]) : 0
}

function bboxHeight(overlay: PreviewImageOverlay): number {
  return overlay.bboxXyxy ? Math.max(0, overlay.bboxXyxy[3] - overlay.bboxXyxy[1]) : 0
}
</script>

<style scoped>
.workflow-graph-node-preview--extension {
  grid-template-columns: minmax(0, 1fr);
  min-width: 0;
  max-height: 160px;
  overflow: auto;
  box-sizing: border-box;
}
.workflow-graph-node-preview--fields { display: flex; flex-direction: column; min-width: 0; box-sizing: border-box; overflow: hidden; }
.workflow-graph-node-preview--fields > .value-display { min-height: 0; min-width: 0; overflow: auto; border: 0; padding: 4px; background: transparent; }
.workflow-graph-node-preview__image-frame { position: relative; }
.workflow-image-results { max-height:220px; }
.workflow-image-information { position: absolute; top: 8px; bottom: 8px; left: 8px; right: 8px; z-index: 2; pointer-events: none; }
</style>
