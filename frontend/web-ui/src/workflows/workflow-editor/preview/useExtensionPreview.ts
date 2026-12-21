import { onBeforeUnmount, provide, shallowRef, watch, type InjectionKey } from 'vue'
import { useSessionStore } from '@/app/stores/session.store'
import { resolveContribution } from '@/platform/extensions/runtime'
import type { PreviewResult } from '@/platform/extensions/types'
import type { WorkflowPreviewRunUiOptions } from '../actions/useWorkflowSaveRunOrchestration'
import { prepareExtensionPatch, type ExtensionEditorContext, type ParameterPatch } from '../parameters/extension-edit'
import type { WorkflowNodeParameterView } from '../parameters/useWorkflowNodeParameters'
import { controlPreviewNode } from '../services/workflow-preview-session.service'
import { PreviewSubmissionUncertainError } from '../services/preview-review'
import type { WorkflowPreviewRun, WorkflowJsonObject } from '../types'
import type { PreviewNodeDisplay } from './useWorkflowPreviewDisplays'

interface Options {
  start: (input: WorkflowPreviewRunUiOptions) => Promise<WorkflowPreviewRun | void>
  run: () => WorkflowPreviewRun | null
  display: (nodeId: string) => PreviewNodeDisplay | null
  disabled: () => boolean
  cancelling: () => boolean
  cancel: () => Promise<void>
  reset: () => void
  revision: () => number
  report: (message: string) => void
}

interface Owner {
  key: symbol
  nodeId: string
  sessionId?: string
  runId?: string
  documentRevision?: string
  latest: number
  controller: AbortController
}

interface ExtensionPreview {
  action: (key: symbol, view: WorkflowNodeParameterView, context: ExtensionEditorContext, field: string | undefined,
    name: string, payload: unknown) => Promise<PreviewResult>
  release: (key: symbol) => void
  snapshot: (key: symbol) => object | null
}

export const extensionPreviewKey: InjectionKey<ExtensionPreview> = Symbol('extension-preview')

const object = (value: unknown): value is WorkflowJsonObject =>
  value !== null && typeof value === 'object' && !Array.isArray(value)

export function previewControlFields(view: WorkflowNodeParameterView) {
  const fields = view.definition?.metadata?.preview_control_fields
  return Array.isArray(fields) ? fields.filter((item): item is string => typeof item === 'string') : []
}

export function validControl(fields: string[], parameters: unknown): parameters is WorkflowJsonObject {
  if (!object(parameters) || !fields.length || Object.keys(parameters).length > 16) return false
  return Object.entries(parameters).every(([key, value]) =>
    key.length > 0 && key.length <= 64 && fields.includes(key) &&
    (typeof value === 'boolean' || Number.isFinite(value) || (typeof value === 'string' && value.length <= 128)))
}

/** 交互控制只归启动它的挂载点持有，不把会话令牌、连接或 SDK 引用转交给扩展。 */
export function useExtensionPreview(options: Options) {
  const session = useSessionStore()
  const owner = shallowRef<Owner | null>(null)
  const allowed = () => session.hasScopes(['workflows:write'])
  const matches = (lease: Owner, run: WorkflowPreviewRun | null) => !!run &&
    lease.runId === run.preview_run_id && lease.sessionId === run.session_id &&
    lease.documentRevision === run.document_revision

  function release(key: symbol) {
    const lease = owner.value
    if (!lease || key !== lease.key) return
    owner.value = null
    lease.controller.abort()
    if (!lease.runId) {
      options.reset()
    } else if (matches(lease, options.run()) && ['accepted', 'running'].includes(options.run()!.state)) {
      // 取消只表示发出请求。工作台保持运行中状态，直到收到服务端终态。
      void options.cancel()
    }
  }

  function snapshot(key: symbol) {
    const lease = owner.value, run = options.run()
    if (!lease || lease.key !== key || !run || !matches(lease, run)) return null
    const display = options.display(lease.nodeId)
    const valid = display && display.nodeId === lease.nodeId && display.previewRunId === lease.runId && !display.stale
    const payload = valid ? display.payload : {}
    // 只向当前发起视图交付本机缩略图，不暴露原图、对象路径和会话标识。
    const src = valid && display.image?.displaySrc || valid && display.image?.src
    const imageSrc = src && src.startsWith('blob:') ? src : undefined
    const frame = object(payload.frame) ? payload.frame : object(payload.value) ? payload.value : payload
    const feedback = object(payload.frame) && imageSrc ? {
      width: frame.width, height: frame.height, pixel_format: frame.pixel_format, output_format: frame.output_format,
      features: frame.features, settings: frame.settings, revision: frame.revision,
      applied_revision: frame.applied_revision, parameter_error: frame.parameter_error,
    } : undefined
    return { runId: lease.runId, state: run.state, revision: frame.revision, imageSrc, frame: feedback,
      appliedRevision: frame.applied_revision, parameterError: frame.parameter_error, settings: frame.settings }
  }

  const action: ExtensionPreview['action'] = async (key, view, context, field, name, payload) => {
    const { node, definition } = view
    if (!allowed() || !definition?.node_pack_id || node.enabled === false ||
        definition.metadata.requires_preview_review !== true ||
        resolveContribution('previewReview', node.node_type_id)?.packId !== definition.node_pack_id) {
      return { status: 'forbidden' }
    }
    if (!object(payload)) return { status: 'invalid' }
    if (name === 'preview.start') {
      if (context.readonly || options.disabled() || payload.expected !== context.revision ||
          Object.keys(payload).some(item => !['expected', 'set', 'unset'].includes(item))) return { status: 'conflict' }
      const current = owner.value
      if (current && !current.runId) return { status: 'busy' }
      let parameters = node.parameters
      if ('set' in payload || 'unset' in payload) {
        const { expected: _, ...patch } = payload
        try {
          parameters = prepareExtensionPatch(definition, parameters, patch as ParameterPatch,
            name => context.connected(node.node_id, name), field).next
        } catch { return { status: 'invalid' } }
      }
      const lease: Owner = { key, nodeId: node.node_id, latest: 0, controller: new AbortController() }
      owner.value = lease
      const active = () => owner.value === lease && allowed() && !lease.controller.signal.aborted
      const timeout = setTimeout(() => {
        if (active()) { release(key); options.report('预览启动超时，已请求释放会话。') }
      }, 90_000)
      try {
        const run = await options.start({ targetNodeId: node.node_id, extensionActive: active,
          nodePreviewParameters: JSON.parse(JSON.stringify(parameters)) })
        if (!active() || !run) return { status: 'cancelled' }
        owner.value = { ...lease, sessionId: run.session_id, runId: run.preview_run_id, documentRevision: run.document_revision }
        return { status: 'accepted', runId: run.preview_run_id }
      } catch (error) {
        if (!(error instanceof PreviewSubmissionUncertainError)) throw error
        if (owner.value === lease) release(key)
        return { status: 'unknown', requestId: error.requestId }
      } finally {
        clearTimeout(timeout)
        if (owner.value === lease) owner.value = null
      }
    }
    const lease = owner.value, run = options.run()
    if (!lease || lease.key !== key || lease.nodeId !== node.node_id || !run || !matches(lease, run) ||
        owner.value?.runId !== payload.runId || options.cancelling()) return { status: 'conflict' }
    if (name === 'preview.cancel') {
      release(key)
      return { status: 'cancelling' }
    }
    if (name !== 'preview.control' || run.state !== 'running') return { status: 'forbidden' }
    const { revision, parameters } = payload
    if (typeof revision !== 'number' || !Number.isSafeInteger(revision) || revision <= lease.latest ||
        revision > 2147483647 || !validControl(previewControlFields(view), parameters)) return { status: 'invalid' }
    lease.latest = revision
    const signal = AbortSignal.any([lease.controller.signal, AbortSignal.timeout(10_000)])
    const ack = await controlPreviewNode(run.session_id, run.preview_run_id, node.node_id, revision, parameters, signal)
    if (owner.value !== lease || !matches(lease, options.run()) || lease.latest !== ack.revision ||
        signal.aborted || !allowed()) return { status: 'conflict' }
    return { status: 'accepted', revision: ack.revision }
  }

  const revoke = () => { if (owner.value) release(owner.value.key) }
  watch([options.revision, allowed], revoke, { flush: 'sync' })
  onBeforeUnmount(revoke)
  provide(extensionPreviewKey, { action, release, snapshot })
}
