import { computed, ref, toRaw } from 'vue'
import { ApiError } from '@/shared/api/error'
import {readResultTable,type ResultTable} from '@/shared/ui/image-viewer/result-geometry'
import {resultColumnFormats,type ResultColumn,type ResultColumnFormat} from '@/shared/ui/image-viewer/result-format'
import { resolveOutputBinding, type OutputSource } from './extension-output'

import { translate } from '@/platform/i18n'
import { readProjectObjectContentBlob } from '../services/workflow-runtime.service'
import type { WorkflowJsonObject, WorkflowPreviewRun } from '../types'

export interface PreviewDisplayContext extends OutputSource {
  project_id: string
  workflow_run_id?: string
  preview_run_id?: string
  signal?: AbortSignal
  readonly?: boolean
  scheduleImageRead?: <T>(read: () => Promise<T>) => Promise<T>
  readMemoryBlob?: (blobId: string, mediaType: string) => Promise<Blob>
}

export interface PreviewImageCircleOverlay {
  centerX: number
  centerY: number
  radius: number
}

export interface PreviewImageOverlay {
  kind: string
  pickable?: boolean
  id: string | null
  label: string | null
  pointsXy: Array<[number, number]>
  bboxXyxy: [number, number, number, number] | null
  lineXyxy: [number, number, number, number] | null
  circle: PreviewImageCircleOverlay | null
  targetParameters: string[]
  parameters: Record<string, unknown>
}

export interface PreviewImageInteractionControl {
  parameterName: string
  label: string
  control: string
  min: number | null
  max: number | null
  step: number | null
  value: unknown
  defaultValue: unknown
  options: PreviewImageInteractionControlOption[]
}

export interface PreviewImageInteractionControlOption {
  value: string
  label: string
}

export interface PreviewImageInteractionTool {
  tool: string
  label: string | null
  targetParameters: string[]
  clearParameters: string[]
  minPoints: number | null
  maxPoints: number | null
  angleToleranceDeg: number | null
  searchPaddingRatio: number | null
  searchPaddingMin: number | null
  applyParameters: Record<string, unknown>
  brushSize: number | null
  maskObjectKey: string | null
  sourceIdentity: string | null
  maskSrc: string | null
  collection: boolean
  pointLabel: string | null
  initialPointsXy: Array<[number, number]>
  initialBboxesXyxy: Array<[number, number, number, number]>
  initialPolygonsXy: Array<Array<[number, number]>>
}

export interface PreviewImageInteraction {
  mode: string
  coordinateSpace: string
  controls: PreviewImageInteractionControl[]
  tools: PreviewImageInteractionTool[]
}

export interface PreviewImageInteractionApplyEvent {
  nodeId: string
  tool: string
  coordinateSpace: string
  targetParameters: string[]
  clearParameterNames?: string[]
  parameters?: Record<string, unknown>
  angleToleranceDeg?: number | null
  searchPaddingRatio?: number | null
  searchPaddingMin?: number | null
  bboxXyxy?: [number, number, number, number]
  bboxesXyxy?: Array<[number, number, number, number]>
  templateBboxXyxy?: [number, number, number, number]
  searchBboxXyxy?: [number, number, number, number]
  pointsXy?: Array<[number, number]>
  polygonsXy?: Array<Array<[number, number]>>
  circle?: PreviewImageCircleOverlay
  lineXyxy?: [number, number, number, number]
  pairLinesXyxy?: Array<[number, number, number, number]>
  maskDataUrl?: string
  maskSourceIdentity?: string
  onApplied?: (success: boolean) => void
}

export interface PreviewViewerImage {
  results?:ResultTable|null
  selectedResultId?:string|null
  presentation?: WorkflowJsonObject | null
  loadSource?: () => Promise<string | null>
  nodeId: string
  title: string
  src: string | null
  displaySrc: string | null
  sourceSrc: string | null
  statusText: string
  transportKind: string
  mediaType: string
  width: number | null
  height: number | null
  objectKey: string | null
  displayWidth: number | null
  displayHeight: number | null
  displayObjectKey: string | null
  sourceWidth: number | null
  sourceHeight: number | null
  sourceObjectKey: string | null
  displayScale: number | null
  previewImageKind: string | null
  overlays: PreviewImageOverlay[]
  interaction: PreviewImageInteraction | null
}

export interface PreviewGalleryItemView extends PreviewViewerImage {
  caption: string
  cropIndex: number | null
}

export type PreviewTableColumnView = ResultColumn

export interface PreviewTableViewerState {
  title: string
  columns: PreviewTableColumnView[]
  rows: WorkflowJsonObject[]
  rowCount: number | null
  emptyText: string | null
}

export interface PreviewJsonViewerState {
  title: string
  value: unknown
  statusText: string | null
}

interface PreviewNodeOutput {
  stale?: boolean
  nodeId: string
  nodeTypeId: string
  outputName: string
  payload: WorkflowJsonObject
}

export interface PreviewNodeDisplayRefreshOptions {
  markStale?: boolean
  retainedNodeIds?: string[]
  incremental?: boolean
  reopenImageViewerNodeId?: string | null
  keyByOutput?: boolean
  onReady?: () => void
  isCurrent?: () => boolean
}

interface PreviewImageObjectUrlRevokeOptions {
  closeImageViewer?: boolean
}

type PreviewNodeDisplayKind = 'image' | 'table' | 'gallery' | 'value' | 'cloud'

export interface PreviewNodeDisplay {
  extensionSource?: OutputSource
  extensionProjectId?: string
  workflowRunId?: string
  cloudProjectId?: string
  previewRunId?: string
  variants?: PreviewNodeDisplay[]
  stale?: boolean
  nodeId: string
  nodeTypeId: string
  outputName: string
  title: string
  kind: PreviewNodeDisplayKind
  payload: WorkflowJsonObject
  statusText: string
  formattedValue: string
  image: PreviewViewerImage | null
  galleryItems: PreviewGalleryItemView[]
  columns: PreviewTableColumnView[]
  rows: WorkflowJsonObject[]
  rowCount: number | null
  emptyText: string | null
}

export function useWorkflowPreviewDisplays() {
  const previewNodeDisplays = ref<Record<string, PreviewNodeDisplay>>({})
  const activeImageViewer = ref<PreviewViewerImage | null>(null)
  const activePreviewTable = ref<PreviewTableViewerState | null>(null)
  const activePreviewJson = ref<PreviewJsonViewerState | null>(null)
  let previewImageObjectUrls: string[] = []
  const objectUrlBytes = new Map<string, number>()
  let retainedBytes = 0
  function retainUrl(url: string, bytes = 0, enforceLimit = false): void {
    if (enforceLimit && retainedBytes + bytes > 512 * 1024 ** 2) {
      URL.revokeObjectURL(url)
      throw new Error('preview_browser_memory_capacity')
    }
    objectUrlBytes.set(url, bytes)
    retainedBytes += bytes
  }
  function revokeUrl(url: string): void {
    retainedBytes -= objectUrlBytes.get(url) ?? 0
    objectUrlBytes.delete(url)
    URL.revokeObjectURL(url)
  }
  let displayGeneration = 0
  let imageRequestController: AbortController | null = null
  const incrementalRevisions = new Map<string, number>()
  const incrementalUrls = new Map<string, string[]>()
  const incrementalImageQueue = createImageReadQueue(4)
  const registerPreviewImageObjectUrl = (objectUrl: string, bytes = 0): void => {
    retainUrl(objectUrl, bytes)
    previewImageObjectUrls.push(objectUrl)
  }

  const hasPreviewNodeDisplays = computed(() => Object.keys(previewNodeDisplays.value).length > 0)

  async function refreshPreviewNodeDisplays(
    previewRun: WorkflowPreviewRun,
    options: PreviewNodeDisplayRefreshOptions = {},
  ): Promise<void> {
    if (options.markStale) {
      const retained = options.retainedNodeIds ? new Set(options.retainedNodeIds) : null
      for (const [key, display] of Object.entries(previewNodeDisplays.value)) {
        if (retained && !retained.has(display.nodeId)) {
          incrementalRevisions.set(key, (incrementalRevisions.get(key) ?? 0) + 1)
          incrementalUrls.get(key)?.forEach(revokeUrl)
          incrementalUrls.delete(key)
          delete previewNodeDisplays.value[key]
          if (activeImageViewer.value?.nodeId === display.nodeId) activeImageViewer.value = null
        } else display.stale = true
      }
      return
    }
    if (options.incremental) {
      await updateDisplayOutputs(previewRun, readPreviewDisplayOutputs(previewRun), options)
      return
    }
    await refreshDisplayOutputs(previewRun, readPreviewDisplayOutputs(previewRun), options)
  }

  async function updateDisplayOutputs(context: PreviewDisplayContext, outputs: PreviewNodeOutput[], options: PreviewNodeDisplayRefreshOptions): Promise<void> {
    const generation = displayGeneration
    await Promise.all(outputs.map(async output => {
      const key = JSON.stringify([output.nodeId, output.outputName])
      const revision = (incrementalRevisions.get(key) ?? 0) + 1
      incrementalRevisions.set(key, revision)
      const urls: string[] = []
      let installed = false
      let failed = false
      const current = () => !failed && generation === displayGeneration && options.isCurrent?.() !== false && incrementalRevisions.get(key) === revision
      let display: PreviewNodeDisplay | null
      try {
        display = await buildPreviewNodeDisplay({ ...context, scheduleImageRead: incrementalImageQueue }, output, (url, bytes) => {
          // 已显示的上次结果仍可按需读取源图；替换/释放后才失去 URL 所有权。
          if (installed ? incrementalUrls.get(key) === urls : current()) { retainUrl(url, bytes, true); urls.push(url) }
          else revokeUrl(url)
        })
      } catch (error) {
        failed = true
        urls.forEach(revokeUrl)
        throw error
      }
      if (!current() || !display) { urls.forEach(revokeUrl); return }
      const previous = previewNodeDisplays.value[key]
      const oldUrls = incrementalUrls.get(key) ?? []
      incrementalUrls.set(key, urls)
      installed = true
      previewNodeDisplays.value[key] = display
      // 只替换发生更新的节点；用户已关闭的 Viewer 不因节点事件自动打开。
      if (activeImageViewer.value && previous && (toRaw(activeImageViewer.value) === toRaw(previous.image) || previous.galleryItems.some(item => toRaw(item) === toRaw(activeImageViewer.value)))) {
        if (display.image?.src) openImageViewer(display.image)
        else closeImageViewer()
      }
      oldUrls.forEach(revokeUrl)
    }))
  }

  async function refreshDisplayOutputs(
    context: PreviewDisplayContext,
    outputs: PreviewNodeOutput[],
    options: PreviewNodeDisplayRefreshOptions = {},
  ): Promise<void> {
    if (options.isCurrent?.() === false) return
    const reopenImageViewerNodeId = readDisplayText(options.reopenImageViewerNodeId)
    const preservedViewer = reopenImageViewerNodeId && activeImageViewer.value?.nodeId === reopenImageViewerNodeId
      ? activeImageViewer.value : null
    // 新图就绪前保留查看器仍在使用的 URL，避免重跑期间显示失效图片。
    cancelPendingDisplayRefresh()
    if (!preservedViewer && !options.onReady) revokePreviewImageObjectUrls()
    imageRequestController = new AbortController()
    const displayContext = { ...context, signal: imageRequestController.signal, scheduleImageRead: createImageReadQueue(4) }
    const generation = displayGeneration
    const nextUrls: string[] = []
    const nextDisplays: Record<string, PreviewNodeDisplay> = {}
    const previewDisplays = await Promise.all(
      outputs.map((displayOutput) => (
        buildPreviewNodeDisplay(displayContext, displayOutput, (url, bytes) => { retainUrl(url, bytes); nextUrls.push(url) })
      )),
    )
    if (generation !== displayGeneration || options.isCurrent?.() === false) {
      nextUrls.forEach((url) => revokeUrl(url))
      return
    }
    if (options.onReady && !preservedViewer) revokePreviewImageObjectUrls()
    previewImageObjectUrls.forEach((url) => revokeUrl(url))
    previewImageObjectUrls = nextUrls
    for (const previewDisplay of previewDisplays) {
      if (previewDisplay) {
        const key = options.keyByOutput ? JSON.stringify([previewDisplay.nodeId, previewDisplay.outputName]) : previewDisplay.nodeId
        nextDisplays[key] = previewDisplay
      }
    }
    previewNodeDisplays.value = nextDisplays
    options.onReady?.()
    if (preservedViewer && activeImageViewer.value === preservedViewer) {
      const refreshedImage = (nextDisplays[reopenImageViewerNodeId]
        ?? Object.values(nextDisplays).find(item => item.nodeId === reopenImageViewerNodeId))?.image ?? null
      if (refreshedImage?.src) openImageViewer(refreshedImage)
      else activeImageViewer.value = null
    }
  }

  function cancelPendingDisplayRefresh(): void {
    displayGeneration += 1
    imageRequestController?.abort()
    imageRequestController = null
  }

  function revokePreviewImageObjectUrls(options: PreviewImageObjectUrlRevokeOptions = {}): void {
    cancelPendingDisplayRefresh()
    for (const objectUrl of previewImageObjectUrls) {
      revokeUrl(objectUrl)
    }
    previewImageObjectUrls = []
    for (const urls of incrementalUrls.values()) urls.forEach(revokeUrl)
    incrementalUrls.clear()
    incrementalRevisions.clear()
    previewNodeDisplays.value = {}
    closePreviewTableViewer()
    closePreviewJsonViewer()
    if (options.closeImageViewer !== false) closeImageViewer()
  }

  function getPreviewNodeDisplay(nodeId: string): PreviewNodeDisplay | null {
    const variants = Object.values(previewNodeDisplays.value).filter(item => item.nodeId === nodeId)
    return variants.length > 1 ? { ...variants[0]!, variants } : variants[0] ?? null
  }

  function readPreviewNodeDisplayTooltip(display: PreviewNodeDisplay | null): string {
    if (!display) return ''
    if (display.kind === 'table') {
      return display.rows.length > 0
        ? translate('workflowEditor.feedback.openFullTable')
        : (display.statusText || translate('workflowEditor.feedback.noTableData'))
    }
    if (display.kind === 'gallery') {
      return display.galleryItems.length > 0 ? translate('workflowEditor.feedback.openFirstGalleryImage') : display.statusText
    }
    if (display.kind === 'image') {
      return display.image?.src ? translate('workflowEditor.feedback.openPreviewImage') : display.statusText
    }
    return display.statusText
  }

  function openPreviewDisplayViewer(display: PreviewNodeDisplay | null): void {
    if (!display) return
    if (display.payload.type === 'value-display') return
    if (display.kind === 'value') {
      openPreviewJsonViewer(
        display.title,
        Object.prototype.hasOwnProperty.call(display.payload, 'value') ? display.payload.value : null,
        display.statusText,
      )
      return
    }
    if (display.kind === 'table') {
      openPreviewTableViewer(display)
      return
    }
    openPrimaryPreviewImage(display)
  }

  function openImageViewer(image: PreviewViewerImage | null): void {
    if (!image?.src) return
    activeImageViewer.value = image
    const viewer = activeImageViewer.value
    if (image.loadSource) void image.loadSource().then((source) => {
      if (source && activeImageViewer.value === viewer) viewer.sourceSrc = source
    }).catch((error) => {
      if (activeImageViewer.value === viewer) viewer.statusText = error instanceof Error ? error.message : String(error)
    })
  }

  function synchronizePreviewImageInteractionParameters(
    nodeId: string,
    parameters: Record<string, unknown>,
    image: PreviewViewerImage | null = null,
  ): boolean {
    const normalizedNodeId = nodeId.trim()
    if (!normalizedNodeId) return false
    return updatePreviewInteractionParameterDrafts(
      image ?? getPreviewNodeDisplay(normalizedNodeId)?.image ?? null,
      parameters,
    )
  }

  async function replaceMaskInteractionTool(
    projectId: string,
    nodeId: string,
    objectKey: string,
  ): Promise<void> {
    const normalizedProjectId = projectId.trim()
    const normalizedNodeId = nodeId.trim()
    const normalizedObjectKey = objectKey.trim()
    if (!normalizedProjectId || !normalizedNodeId || !normalizedObjectKey) return
    const displayImage = getPreviewNodeDisplay(normalizedNodeId)?.image ?? null
    const activeImage = activeImageViewer.value?.nodeId === normalizedNodeId
      ? activeImageViewer.value
      : null
    if (
      !hasMaskInteractionTool(displayImage)
      && !hasMaskInteractionTool(activeImage)
    ) return
    const maskBlob = await readProjectObjectContentBlob(
      normalizedProjectId,
      normalizedObjectKey,
    )
    const maskSrc = URL.createObjectURL(maskBlob)
    registerPreviewImageObjectUrl(maskSrc, maskBlob.size)
    updateMaskInteractionTool(displayImage, normalizedObjectKey, maskSrc)
    if (activeImage !== displayImage) {
      updateMaskInteractionTool(activeImage, normalizedObjectKey, maskSrc)
    }
  }

  function openPreviewJsonViewer(title: string, value: unknown, statusText: string | null = null): void {
    activePreviewJson.value = {
      title,
      value,
      statusText,
    }
  }

  function openPreviewTableViewer(display: PreviewNodeDisplay | null): void {
    if (!display || display.kind !== 'table') return
    activePreviewTable.value = {
      title: display.title,
      columns: display.columns,
      rows: display.rows,
      rowCount: display.rowCount,
      emptyText: display.emptyText,
    }
  }

  function openPrimaryPreviewImage(display: PreviewNodeDisplay | null): void {
    openImageViewer(display?.image ?? null)
  }

  function closeImageViewer(): void {
    activeImageViewer.value = null
  }

  function closePreviewTableViewer(): void {
    activePreviewTable.value = null
  }

  function closePreviewJsonViewer(): void {
    activePreviewJson.value = null
  }

  return {
    previewNodeDisplays,
    activeImageViewer,
    activePreviewTable,
    activePreviewJson,
    hasPreviewNodeDisplays,
    refreshPreviewNodeDisplays,
    refreshDisplayOutputs,
    cancelPendingDisplayRefresh,
    revokePreviewImageObjectUrls,
    getPreviewNodeDisplay,
    readPreviewNodeDisplayTooltip,
    openPreviewDisplayViewer,
    openImageViewer,
    synchronizePreviewImageInteractionParameters,
    replaceMaskInteractionTool,
    openPreviewJsonViewer,
    closeImageViewer,
    closePreviewTableViewer,
    closePreviewJsonViewer,
  }
}

function hasMaskInteractionTool(image: PreviewViewerImage | null): boolean {
  return Boolean(image?.interaction?.tools.some((tool) => tool.tool === 'mask'))
}

export function updateMaskInteractionTool(
  image: PreviewViewerImage | null,
  objectKey: string,
  maskSrc: string,
): boolean {
  const tools = image?.interaction?.tools ?? []
  let updated = false
  for (const tool of tools) {
    if (tool.tool !== 'mask') continue
    tool.maskObjectKey = objectKey
    tool.maskSrc = maskSrc
    updated = true
  }
  return updated
}

export function updatePreviewInteractionParameterDrafts(
  image: PreviewViewerImage | null,
  parameters: Record<string, unknown>,
): boolean {
  const tools = image?.interaction?.tools ?? []
  let updated = false
  for (const tool of tools) {
    if (tool.tool === 'positive-point') {
      tool.initialPointsXy = readPointPairs(parameters.positive_points_xy)
      updated = true
      continue
    }
    if (tool.tool === 'negative-point') {
      tool.initialPointsXy = readPointPairs(parameters.negative_points_xy)
      updated = true
      continue
    }
    if (tool.tool === 'bbox' && tool.collection) {
      tool.initialBboxesXyxy = readNumberTuple4Array(parameters.bboxes_xyxy)
      updated = true
      continue
    }
    if (tool.tool === 'polygon' && tool.collection) {
      tool.initialPolygonsXy = readPointPairGroups(parameters.polygons_xy)
      updated = true
    }
  }
  return updated
}

function readPreviewDisplayOutputs(previewRun: WorkflowPreviewRun): PreviewNodeOutput[] {
  const outputIndex = new Map<string, PreviewNodeOutput>()
  const registerDisplayOutput = (displayOutput: PreviewNodeOutput): void => {
    const nodeId = readDisplayText(displayOutput.nodeId)
    const nodeTypeId = readDisplayText(displayOutput.nodeTypeId)
    const outputName = readDisplayText(displayOutput.outputName)
    if (!nodeId || !nodeTypeId || !outputName || !isPreviewJsonObject(displayOutput.payload)) return
    const key = `${nodeId}:${nodeTypeId}:${outputName}`
    outputIndex.set(key, {
      nodeId,
      nodeTypeId,
      outputName,
      payload: displayOutput.payload,
      stale: displayOutput.stale,
    })
  }
  for (const record of previewRun.node_records) {
    const nodeId = readDisplayText(record.node_id)
    const nodeTypeId = readDisplayText(record.node_type_id)
    const outputs = record.outputs
    if (!nodeId || !nodeTypeId || !isPreviewJsonObject(outputs)) continue
    for (const [outputName, payload] of Object.entries(outputs)) {
      if (!isPreviewJsonObject(payload)) continue
      const previewType = readDisplayText(payload.type)
      if (!previewType.endsWith('-preview') && previewType !== 'value-display') continue
      registerDisplayOutput({
        stale: record.stale === true,
        nodeId,
        nodeTypeId,
        outputName,
        payload,
      })
    }
  }
  return [...outputIndex.values()]
}

async function buildPreviewNodeDisplay(
  previewRun: PreviewDisplayContext,
  displayOutput: PreviewNodeOutput,
  registerObjectUrl: (objectUrl: string, byteLength?: number) => void,
): Promise<PreviewNodeDisplay | null> {
  // 大表的控制事件只带摘要；用同次内存描述符补全，不能把摘要对象渲染为结果行。
  const descriptor = displayOutput.payload.value_descriptor
  const summary=displayOutput.payload.value
  const measurementReport=displayOutput.payload.type==='value-preview' && isPreviewJsonObject(summary)
    && ['sampled-flatness','terminal-coplanarity','measured-surface-sections'].includes(String(summary.kind))
  if ((measurementReport || ['table-preview', 'point-cloud-preview'].includes(String(displayOutput.payload.type))) && displayOutput.payload.paged && isPreviewJsonObject(descriptor)
    && descriptor.transport_kind === 'preview-memory' && typeof descriptor.blob_id === 'string' && previewRun.readMemoryBlob) {
    const blob = await previewRun.readMemoryBlob(descriptor.blob_id, 'application/json')
    // 三维正文沿 Runtime 既有 64 MiB 传输上限；表格仍保持原 16 MiB 上限。
    const cloud = displayOutput.payload.type === 'point-cloud-preview'
    if (blob.size > (cloud ? 64 : 16) * 1024 * 1024) throw new Error(cloud ? 'cloud_preview_capacity' : 'preview_table_capacity')
    const complete: unknown = JSON.parse(await blob.text())
    if (!isPreviewJsonObject(complete) || complete.type !== displayOutput.payload.type
      || measurementReport && (!isPreviewJsonObject(complete.value) || complete.value.kind!==summary.kind)
      || complete.type === 'table-preview' && !Array.isArray(complete.rows)) throw new Error('preview_display_invalid')
    displayOutput = { ...displayOutput, payload: complete }
  }
  const payload = displayOutput.payload
  const contribution = !displayOutput.stale && resolveOutputBinding(
    previewRun, displayOutput.nodeTypeId, displayOutput.outputName, !!previewRun.preview_run_id,
  )
  const source = {
    extensionProjectId: previewRun.project_id,
    previewRunId: previewRun.preview_run_id, workflowRunId: previewRun.workflow_run_id, stale: displayOutput.stale,
    extensionSource: contribution ? { package_digests: previewRun.package_digests } : undefined,
  }
  const previewType = readDisplayText(payload.type)
  if (previewType === 'point-cloud-preview') {
    return { nodeId: displayOutput.nodeId, nodeTypeId: displayOutput.nodeTypeId, outputName: displayOutput.outputName,
      title: displayOutput.nodeId, kind: 'cloud', payload, statusText: String(payload.state), formattedValue: '',
      image: null, galleryItems: [], columns: [], rows: [], rowCount: null, emptyText: null,
      cloudProjectId: previewRun.project_id, ...source }
  }
  const display = previewType === 'image-preview' ? await buildImagePreviewNodeDisplay(previewRun, displayOutput, registerObjectUrl)
    : previewType === 'table-preview' ? buildTablePreviewNodeDisplay(displayOutput)
    : previewType === 'gallery-preview' ? await buildGalleryPreviewNodeDisplay(previewRun, displayOutput, registerObjectUrl)
    : ['value-preview','value-display'].includes(previewType) ? buildValuePreviewNodeDisplay(displayOutput) : null
  return display ? { ...display, ...source } : null
}

async function buildImagePreviewNodeDisplay(
  previewRun: PreviewDisplayContext,
  displayOutput: PreviewNodeOutput,
  registerObjectUrl: (objectUrl: string, byteLength?: number) => void,
): Promise<PreviewNodeDisplay | null> {
  const payload = displayOutput.payload
  if (!isPreviewJsonObject(payload.image)) return null
  const title = readDisplayText(payload.title) || displayOutput.nodeId
  const image = await buildPreviewViewerImage(previewRun, payload.image, title, displayOutput.nodeId, registerObjectUrl, payload)
  return {
    nodeId: displayOutput.nodeId,
    nodeTypeId: displayOutput.nodeTypeId,
    outputName: displayOutput.outputName,
    title,
    kind: 'image',
    payload,
    statusText: image.statusText,
    formattedValue: '',
    image,
    galleryItems: [],
    columns: [],
    rows: [],
    rowCount: 1,
    emptyText: null,
  }
}

function buildTablePreviewNodeDisplay(displayOutput: PreviewNodeOutput): PreviewNodeDisplay {
  const payload = displayOutput.payload
  const columns = Array.isArray(payload.columns)
    ? payload.columns.flatMap((column) => {
      if (!isPreviewJsonObject(column)) return []
      const key = readDisplayText(column.key)
      if (!key) return []
      const format=resultColumnFormats.includes(column.format as ResultColumnFormat)?column.format as ResultColumnFormat:undefined
      return [{ key, label: readDisplayText(column.label) || key,format }]
    })
    : []
  const rows: WorkflowJsonObject[] = Array.isArray(payload.rows)
    ? payload.rows.map((row) => (isPreviewJsonObject(row) ? row : { value: row }))
    : []
  const rowCount = readDisplayNumber(payload.row_count) ?? rows.length
  const emptyText = readDisplayText(payload.empty_text) || null
  return {
    nodeId: displayOutput.nodeId,
    nodeTypeId: displayOutput.nodeTypeId,
    outputName: displayOutput.outputName,
    title: readDisplayText(payload.title) || displayOutput.nodeId,
    kind: 'table',
    payload,
    statusText: payload.paged ? translate('workflowEditor.editor.previewValuePaged') : rows.length > 0
      ? translate('workflowEditor.editor.tableDimensions', { columns: columns.length, rows: rowCount })
      : emptyText || translate('workflowEditor.editor.tableDimensions', { columns: columns.length, rows: 0 }),
    formattedValue: '',
    image: null,
    galleryItems: [],
    columns,
    rows,
    rowCount,
    emptyText,
  }
}

async function buildGalleryPreviewNodeDisplay(
  previewRun: PreviewDisplayContext,
  displayOutput: PreviewNodeOutput,
  registerObjectUrl: (objectUrl: string, byteLength?: number) => void,
): Promise<PreviewNodeDisplay> {
  const payload = displayOutput.payload
  const rawItems = Array.isArray(payload.items) ? payload.items : []
  const galleryItems = (await Promise.all(rawItems.map(async (rawItem, itemIndex): Promise<PreviewGalleryItemView | null> => {
    if (!isPreviewJsonObject(rawItem) || !isPreviewJsonObject(rawItem.image)) return null
    const caption = readDisplayText(rawItem.caption) || `Image ${itemIndex + 1}`
    const image = await buildPreviewViewerImage(previewRun, rawItem.image, caption, displayOutput.nodeId, registerObjectUrl, rawItem)
    return {
      ...image,
      title: caption,
      caption,
      cropIndex: readDisplayNumber(rawItem.crop_index),
    }
  }))).filter((item): item is PreviewGalleryItemView => item !== null)
  const totalCount = readDisplayNumber(payload.total_count) ?? galleryItems.length
  return {
    nodeId: displayOutput.nodeId,
    nodeTypeId: displayOutput.nodeTypeId,
    outputName: displayOutput.outputName,
    title: readDisplayText(payload.title) || displayOutput.nodeId,
    kind: 'gallery',
    payload,
    statusText: galleryItems.length > 0
      ? translate('workflowEditor.feedback.galleryCount', { shown: galleryItems.length, total: totalCount })
      : translate('workflowEditor.feedback.galleryEmpty'),
    formattedValue: '',
    image: galleryItems[0] ?? null,
    galleryItems,
    columns: [],
    rows: [],
    rowCount: galleryItems.length,
    emptyText: null,
  }
}

function buildValuePreviewNodeDisplay(displayOutput: PreviewNodeOutput): PreviewNodeDisplay {
  const payload = displayOutput.payload
  const hasValue = Object.prototype.hasOwnProperty.call(payload, 'value')
  const previewValue = hasValue ? payload.value : null
  const emptyText = readDisplayText(payload.empty_text) || null
  return {
    nodeId: displayOutput.nodeId,
    nodeTypeId: displayOutput.nodeTypeId,
    outputName: displayOutput.outputName,
    title: readDisplayText(payload.title) || displayOutput.nodeId,
    kind: 'value',
    payload,
    statusText: (payload.paged ? translate('workflowEditor.editor.previewValuePaged') : readDisplayText(payload.status_text))
      || emptyText
      || (hasValue ? translate('workflowEditor.feedback.jsonPreview') : translate('workflowEditor.feedback.noDisplayValue')),
    formattedValue: formatPreviewJson(previewValue) || 'null',
    image: null,
    galleryItems: [],
    columns: [],
    rows: [],
    rowCount: null,
    emptyText,
  }
}

async function buildPreviewViewerImage(
  previewRun: PreviewDisplayContext,
  imagePayload: WorkflowJsonObject,
  title: string,
  nodeId: string,
  registerObjectUrl: (objectUrl: string, byteLength?: number) => void,
  previewPayload: WorkflowJsonObject | null = null,
): Promise<PreviewViewerImage> {
  const displayPayload = isPreviewJsonObject(imagePayload.display_image) ? imagePayload.display_image : imagePayload
  const sourcePayload = isPreviewJsonObject(imagePayload.source_image) ? imagePayload.source_image : imagePayload
  const displayImage = await resolvePreviewImagePayload(previewRun, displayPayload, registerObjectUrl)
  // 节点缩略图无需读取原图；仅在用户打开查看器后读取，坐标仍始终使用原图尺寸。
  const sourceImage = sourcePayload === displayPayload ? displayImage : {
    src: null, width: readDisplayNumber(sourcePayload.width), height: readDisplayNumber(sourcePayload.height),
    mediaType: readDisplayText(sourcePayload.media_type), objectKey: readDisplayText(sourcePayload.object_key) || null,
  }
  let sourceRead: Promise<string | null> | null = null
  const loadSource = sourcePayload === displayPayload ? undefined : () => {
    sourceRead ??= resolvePreviewImagePayload(previewRun, sourcePayload, registerObjectUrl).then((image) => {
      if (!image.src) sourceRead = null
      return image.src
    }).catch((error) => {
      sourceRead = null
      throw error
    })
    return sourceRead
  }
  const sourceWidth = readDisplayNumber(imagePayload.source_width)
    ?? sourceImage.width
    ?? readDisplayNumber(imagePayload.width)
  const sourceHeight = readDisplayNumber(imagePayload.source_height)
    ?? sourceImage.height
    ?? readDisplayNumber(imagePayload.height)
  const displayWidth = readDisplayNumber(imagePayload.display_width)
    ?? displayImage.width
    ?? sourceWidth
  const displayHeight = readDisplayNumber(imagePayload.display_height)
    ?? displayImage.height
    ?? sourceHeight
  const interaction = previewRun.readonly ? null : readPreviewImageInteraction(previewPayload?.interaction)
  if (interaction) {
    await Promise.all(interaction.tools.map(async (tool) => {
      if (!tool.maskObjectKey) return
      tool.maskSrc = await resolveStoragePreviewImageSrc(
        previewRun,
        tool.maskObjectKey,
        registerObjectUrl,
      )
    }))
  }
  return {
    nodeId,
    loadSource,
    presentation: isPreviewJsonObject(previewPayload?.presentation) && previewPayload.presentation.type === 'value-display' ? previewPayload.presentation : null,
    results: readResultTable(previewPayload?.results),
    selectedResultId: null,
    title,
    src: displayImage.src,
    displaySrc: displayImage.src,
    sourceSrc: sourceImage.src ?? displayImage.src,
    statusText: displayImage.src
      ? translate('workflowEditor.feedback.previewImageReady')
      : displayImage.accessDenied ? translate('userAccess.fileDenied') : buildPreviewImageStatusText(displayImage.transportKind, displayImage.objectKey),
    transportKind: displayImage.transportKind,
    mediaType: sourceImage.mediaType || displayImage.mediaType,
    width: sourceWidth,
    height: sourceHeight,
    objectKey: displayImage.objectKey,
    displayWidth,
    displayHeight,
    displayObjectKey: displayImage.objectKey,
    sourceWidth,
    sourceHeight,
    sourceObjectKey: sourceImage.objectKey,
    displayScale: readDisplayNumber(imagePayload.display_scale),
    previewImageKind: readDisplayText(imagePayload.preview_image_kind),
    overlays: readPreviewImageOverlays(previewPayload?.overlays),
    interaction,
  }
}

async function resolvePreviewImagePayload(
  previewRun: PreviewDisplayContext,
  imagePayload: WorkflowJsonObject,
  registerObjectUrl: (objectUrl: string, byteLength?: number) => void,
): Promise<{
  src: string | null
  accessDenied: boolean
  transportKind: string
  mediaType: string
  objectKey: string | null
  width: number | null
  height: number | null
}> {
  const transportKind = readDisplayText(imagePayload.transport_kind) || 'unknown'
  const mediaType = readDisplayText(imagePayload.media_type)
  const objectKey = readDisplayText(imagePayload.object_key) || null
  const imageBase64 = readDisplayText(imagePayload.image_base64)
  let accessDenied = false
  let src = imageBase64
    ? `data:${mediaType || 'image/png'};base64,${imageBase64}`
    : await resolveStoragePreviewImageSrc(previewRun, objectKey, registerObjectUrl, () => { accessDenied = true })
  if (transportKind === 'preview-memory' && typeof imagePayload.blob_id === 'string' && previewRun.readMemoryBlob) {
    const read = () => previewRun.readMemoryBlob!(imagePayload.blob_id as string, mediaType || 'image/jpeg')
    const blob = await (previewRun.scheduleImageRead ? previewRun.scheduleImageRead(read) : read())
    src = URL.createObjectURL(blob)
    registerObjectUrl(src, blob.size)
  }
  return {
    src,
    accessDenied,
    transportKind,
    mediaType,
    objectKey,
    width: readDisplayNumber(imagePayload.width),
    height: readDisplayNumber(imagePayload.height),
  }
}

async function resolveStoragePreviewImageSrc(
  previewRun: PreviewDisplayContext,
  objectKey: string | null,
  registerObjectUrl: (objectUrl: string, byteLength?: number) => void,
  onAccessDenied?: () => void,
): Promise<string | null> {
  if (!objectKey) return null
  try {
    const read = () => previewRun.signal?.aborted ? Promise.resolve(null) : readPreviewImageBlob(previewRun, objectKey)
    const blob = await (previewRun.scheduleImageRead ? previewRun.scheduleImageRead(read) : read())
    if (!blob) return null
    const objectUrl = URL.createObjectURL(blob)
    registerObjectUrl(objectUrl, blob.size)
    return objectUrl
  } catch (error) {
    if (previewRun.signal?.aborted) return null
    if (error instanceof ApiError && error.status === 403) onAccessDenied?.()
    console.warn(translate('workflowEditor.feedback.readPreviewImageFailed'), error)
    return null
  }
}

async function readPreviewImageBlob(previewRun: PreviewDisplayContext, objectKey: string): Promise<Blob | null> {
  if (objectKey.startsWith(`projects/${previewRun.project_id}/`)) {
    return readProjectObjectContentBlob(previewRun.project_id, objectKey, previewRun.signal)
  }
  return null
}

/** 每次显示刷新共享读取队列，图库和 Mask 也计入并发上限。 */
function createImageReadQueue(limit: number) {
  let active = 0
  const waiting: Array<() => void> = []
  return async <T>(read: () => Promise<T>): Promise<T> => {
    if (active >= limit) await new Promise<void>((resolve) => waiting.push(resolve))
    else active++
    try { return await read() } finally {
      const next = waiting.shift()
      if (next) next()
      else active--
    }
  }
}

function buildPreviewImageStatusText(transportKind: string, objectKey: string | null): string {
  if (transportKind === 'storage-ref' && objectKey) return translate('workflowEditor.feedback.previewReferenceUnavailable')
  return translate('workflowEditor.feedback.noPreviewImage')
}

function readPreviewImageOverlays(value: unknown): PreviewImageOverlay[] {
  if (!Array.isArray(value)) return []
  return value.flatMap((rawOverlay) => {
    if (!isPreviewJsonObject(rawOverlay)) return []
    const overlay = buildPreviewImageOverlay(rawOverlay)
    return overlay ? [overlay] : []
  })
}

function buildPreviewImageOverlay(rawOverlay: WorkflowJsonObject): PreviewImageOverlay | null {
  const kind = readDisplayText(rawOverlay.kind) || 'shape'
  const pointsXy = readPointPairs(rawOverlay.points_xy)
  const bboxXyxy = readNumberTuple4(rawOverlay.bbox_xyxy)
  const lineXyxy = readNumberTuple4(rawOverlay.line_xyxy)
  const circle = readCircleOverlay(rawOverlay.circle)
  if (pointsXy.length === 0 && bboxXyxy === null && lineXyxy === null && circle === null) return null
  return {
    kind,
    pickable: rawOverlay.pickable !== false,
    id: readDisplayText(rawOverlay.id) || null,
    label: readDisplayText(rawOverlay.label) || null,
    pointsXy,
    bboxXyxy,
    lineXyxy,
    circle,
    targetParameters: readStringArray(rawOverlay.target_parameters),
    parameters: readPreviewObject(rawOverlay.parameters),
  }
}

function readPreviewImageInteraction(value: unknown): PreviewImageInteraction | null {
  if (!isPreviewJsonObject(value)) return null
  const tools = readPreviewImageInteractionTools(value.tools)
  const controls = readPreviewImageInteractionControls(value.controls)
  if (tools.length === 0 && controls.length === 0) return null
  return {
    mode: readDisplayText(value.mode) || 'view',
    coordinateSpace: readDisplayText(value.coordinate_space) || 'source-image',
    controls,
    tools,
  }
}

export function readPreviewImageInteractionTools(value: unknown): PreviewImageInteractionTool[] {
  if (!Array.isArray(value)) return []
  return value.flatMap((rawTool) => {
    if (!isPreviewJsonObject(rawTool)) return []
    const tool = readDisplayText(rawTool.tool)
    if (!tool) return []
    return [{
      tool,
      label: readDisplayText(rawTool.label) || null,
      targetParameters: readStringArray(rawTool.target_parameters),
      clearParameters: readStringArray(rawTool.clear_parameters),
      minPoints: readDisplayNumber(rawTool.min_points),
      maxPoints: readDisplayNumber(rawTool.max_points),
      angleToleranceDeg: readDisplayNumber(rawTool.angle_tolerance_deg),
      searchPaddingRatio: readDisplayNumber(rawTool.search_padding_ratio),
      searchPaddingMin: readDisplayNumber(rawTool.search_padding_min),
      applyParameters: readJsonObject(rawTool.apply_parameters),
      brushSize: readDisplayNumber(rawTool.brush_size),
      maskObjectKey: readDisplayText(rawTool.mask_object_key) || null,
      sourceIdentity: readDisplayText(rawTool.source_identity) || null,
      maskSrc: null,
      collection: rawTool.collection === true,
      pointLabel: readDisplayText(rawTool.point_label) || null,
      initialPointsXy: readPointPairs(rawTool.initial_points_xy),
      initialBboxesXyxy: readNumberTuple4Array(rawTool.initial_bboxes_xyxy),
      initialPolygonsXy: readPointPairGroups(rawTool.initial_polygons_xy),
    }]
  })
}

function readPreviewImageInteractionControls(value: unknown): PreviewImageInteractionControl[] {
  if (!Array.isArray(value)) return []
  return value.flatMap((rawControl) => {
    if (!isPreviewJsonObject(rawControl)) return []
    const parameterName = readDisplayText(rawControl.parameter_name)
    if (!parameterName) return []
    return [{
      parameterName,
      label: readDisplayText(rawControl.label) || parameterName,
      control: readDisplayText(rawControl.control) || 'slider',
      min: readDisplayNumber(rawControl.min),
      max: readDisplayNumber(rawControl.max),
      step: readDisplayNumber(rawControl.step),
      value: rawControl.value,
      defaultValue: rawControl.default_value,
      options: readPreviewImageInteractionControlOptions(rawControl.options),
    }]
  })
}

function readPreviewImageInteractionControlOptions(value: unknown): Array<{ value: string; label: string }> {
  if (!Array.isArray(value)) return []
  return value.flatMap((rawOption) => {
    if (!isPreviewJsonObject(rawOption)) return []
    const optionValue = readDisplayText(rawOption.value)
    if (optionValue === '') return []
    return [{
      value: optionValue,
      label: readDisplayText(rawOption.label) || optionValue,
    }]
  })
}

function readPointPairs(value: unknown): Array<[number, number]> {
  if (!Array.isArray(value)) return []
  return value.flatMap((point) => {
    if (!Array.isArray(point) || point.length < 2) return []
    const pointX = readDisplayNumber(point[0])
    const pointY = readDisplayNumber(point[1])
    return pointX === null || pointY === null ? [] : [[pointX, pointY] as [number, number]]
  })
}

function readPointPairGroups(value: unknown): Array<Array<[number, number]>> {
  if (!Array.isArray(value)) return []
  return value.flatMap((group) => {
    const points = readPointPairs(group)
    return points.length > 0 ? [points] : []
  })
}

function readNumberTuple4Array(
  value: unknown,
): Array<[number, number, number, number]> {
  if (!Array.isArray(value)) return []
  return value.flatMap((item) => {
    const tuple = readNumberTuple4(item)
    return tuple ? [tuple] : []
  })
}

function readNumberTuple4(value: unknown): [number, number, number, number] | null {
  if (!Array.isArray(value) || value.length < 4) return null
  const [x1, y1, x2, y2] = value.slice(0, 4).map((item) => readDisplayNumber(item))
  if (x1 === null || y1 === null || x2 === null || y2 === null) return null
  return [x1, y1, x2, y2]
}

function readCircleOverlay(value: unknown): PreviewImageCircleOverlay | null {
  if (!isPreviewJsonObject(value)) return null
  const centerX = readDisplayNumber(value.center_x)
  const centerY = readDisplayNumber(value.center_y)
  const radius = readDisplayNumber(value.radius)
  if (centerX === null || centerY === null || radius === null || radius <= 0) return null
  return { centerX, centerY, radius }
}

function readStringArray(value: unknown): string[] {
  if (!Array.isArray(value)) return []
  return value.flatMap((item) => {
    const text = readDisplayText(item)
    return text ? [text] : []
  })
}

function readJsonObject(value: unknown): Record<string, unknown> {
  return isPreviewJsonObject(value) ? { ...value } : {}
}

function readPreviewObject(value: unknown): Record<string, unknown> {
  return isPreviewJsonObject(value) ? value : {}
}

function formatPreviewJson(value: unknown): string {
  if (value === undefined) return ''
  return JSON.stringify(value, null, 2)
}

function isPreviewJsonObject(value: unknown): value is WorkflowJsonObject {
  return Boolean(value && typeof value === 'object' && !Array.isArray(value))
}

function readDisplayText(value: unknown): string {
  return typeof value === 'string' && value.trim() ? value.trim() : ''
}

function readDisplayNumber(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null
}
