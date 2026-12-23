import { ref, type ComputedRef, type Ref } from 'vue'
import { previewScopeNodeIds } from '../preview/preview-scope'

import type { WorkflowSaveActionInput, WorkflowPreviewRunActionInput } from './useWorkflowEditorActions'
import type { PreviewNodeDisplayRefreshOptions } from '../preview/useWorkflowPreviewDisplays'
import type { WorkflowPreviewInputPayload } from '../preview/useWorkflowPreviewInputs'
import type { WorkflowAppSaveResult } from '../services/workflow-app.service'
import type { WorkflowPreviewInputDisplay } from '../services/workflow-runtime.service'
import type {
  FlowApplication,
  FlowApplicationBinding,
  WorkflowGraphTemplate,
  WorkflowPreviewRun,
  WorkflowJsonObject,
} from '../types'
import type { WorkflowValidationIssue } from '../validation/useWorkflowPreflight'

export interface WorkflowPreviewRunUiOptions {
  extensionActive?: () => boolean
  preserveImageViewerNodeId?: string | null
  targetNodeId?: string | null
  entryId?: string
  inputPort?: string
  inputDisplay?: WorkflowPreviewInputDisplay
  /** 只替换本次输入检查快照，不写回节点或已保存草稿。 */
  inputInspectionParameters?: WorkflowJsonObject
  /** 仅替换目标节点的本次执行快照；不会提交弹窗中的参数。 */
  nodePreviewParameters?: WorkflowJsonObject
  isCurrent?: () => boolean
}

export interface WorkflowSaveRunOrchestrationOptions {
  previewRevision?: (template: WorkflowGraphTemplate, target?: string | null, port?: string) => string
  isDocumentBusy?: () => boolean
  commitParameterDrafts?: () => boolean
  workflowApp: Ref<unknown | null>
  isNewApp: ComputedRef<boolean>
  selectedProjectId: ComputedRef<string>
  readNewWorkflowAppSaveBlocker: () => string | null
  buildCurrentTemplate: () => WorkflowGraphTemplate | null
  buildCurrentApplication: (template: WorkflowGraphTemplate) => FlowApplication | null
  runWorkflowPreflight: (template: WorkflowGraphTemplate, application: FlowApplication) => WorkflowValidationIssue | null
  applyWorkflowValidationIssue: (issue: WorkflowValidationIssue) => void
  buildPreviewInputBindings: (bindings?: FlowApplicationBinding[]) => Promise<WorkflowPreviewInputPayload | null>
  saveWorkflowDocument: (input: WorkflowSaveActionInput) => Promise<WorkflowAppSaveResult | null>
  runWorkflowPreview: (input: WorkflowPreviewRunActionInput) => Promise<WorkflowPreviewRun | null>
  applyWorkflowSaveFeedback: (result: WorkflowAppSaveResult, options: { wasNewApp: boolean }) => Promise<void>
  applyPreviewRunFeedback: (previewRun: WorkflowPreviewRun, options?: PreviewNodeDisplayRefreshOptions) => Promise<void>
  clearActionMessages: () => void
  revokePreviewImageObjectUrls: () => void
  setActionError: (message: string | null) => void
  clearContextMenu: () => void
  reviewPreview?: (template: WorkflowGraphTemplate, target?: string | null) => Promise<boolean>
}

export function useWorkflowSaveRunOrchestration(options: WorkflowSaveRunOrchestrationOptions) {
  const saveInProgress = ref(false)
  async function saveCurrentWorkflowApp(): Promise<{ result: WorkflowAppSaveResult; refreshError?: unknown } | null> {
    if (saveInProgress.value || options.isDocumentBusy?.()) return null
    saveInProgress.value = true
    try { return await saveCurrentDocument() }
    finally { saveInProgress.value = false }
  }
  async function saveCurrentDocument(): Promise<{ result: WorkflowAppSaveResult; refreshError?: unknown } | null> {
    if (!options.workflowApp.value) return null
    const sourceDocument = options.workflowApp.value
    if (options.commitParameterDrafts && !options.commitParameterDrafts()) return null
    const saveBlocker = options.readNewWorkflowAppSaveBlocker()
    if (saveBlocker) {
      options.setActionError(saveBlocker)
      return null
    }
    const template = options.buildCurrentTemplate()
    if (!template) return null
    const application = options.buildCurrentApplication(template)
    if (!application) return null
    const preflightIssue = options.runWorkflowPreflight(template, application)
    if (preflightIssue) {
      options.applyWorkflowValidationIssue(preflightIssue)
      return null
    }
    const wasNewApp = options.isNewApp.value
    options.clearActionMessages()
    options.clearContextMenu()
    const result = await options.saveWorkflowDocument({
      projectId: options.selectedProjectId.value,
      application,
      template,
    })
    if (!result) return null
    if (options.workflowApp.value !== sourceDocument) return { result }
    try { await options.applyWorkflowSaveFeedback(result, { wasNewApp }) }
    catch (refreshError) { return { result, refreshError } }
    return { result }
  }

  async function runPreview(uiOptions: WorkflowPreviewRunUiOptions = {}): Promise<WorkflowPreviewRun | void> {
    if (!options.workflowApp.value || saveInProgress.value || options.isDocumentBusy?.()) return
    const sourceDocument = options.workflowApp.value
    const isCurrent = () => options.workflowApp.value === sourceDocument && uiOptions.isCurrent?.() !== false
    if (!isCurrent()) return
    if (!uiOptions.inputPort && !uiOptions.nodePreviewParameters && options.commitParameterDrafts && !options.commitParameterDrafts()) return
    const previewBlocker = options.readNewWorkflowAppSaveBlocker()
    if (previewBlocker) {
      options.setActionError(previewBlocker)
      return
    }
    let template = options.buildCurrentTemplate()
    if (!template) return
    const parameters = uiOptions.inputInspectionParameters ?? uiOptions.nodePreviewParameters
    if (parameters) {
      if ((!!uiOptions.inputInspectionParameters !== !!uiOptions.inputPort) || (uiOptions.inputInspectionParameters && uiOptions.nodePreviewParameters)
        || !uiOptions.targetNodeId || !template.nodes.some(node => node.node_id === uiOptions.targetNodeId && node.enabled !== false)) {
        options.setActionError('临时预览参数缺少唯一有效目标')
        return
      }
      template = { ...template, nodes: template.nodes.map(node => node.node_id === uiOptions.targetNodeId
        ? { ...node, parameters: structuredClone(parameters) } : node) }
    }
    const application = options.buildCurrentApplication(template)
    if (!application) return
    const preflightIssue = uiOptions.inputPort ? null : options.runWorkflowPreflight(template, application)
    if (preflightIssue) {
      options.applyWorkflowValidationIssue(preflightIssue)
      return
    }
    const targetNodeId = readOptionalText(uiOptions.targetNodeId)
    if(uiOptions.inputDisplay&&(!uiOptions.inputPort||!targetNodeId||uiOptions.inputInspectionParameters)){
      options.setActionError('局部显示需要唯一点云输入，不得同时替换节点参数');return
    }
    const inputEdges = uiOptions.inputPort ? template.edges.filter(edge=>edge.target_node_id===targetNodeId&&edge.target_port===uiOptions.inputPort) : []
    const directInputs = uiOptions.inputPort ? (template.template_inputs ?? []).filter(input=>input.target_node_id===targetNodeId&&input.target_port===uiOptions.inputPort) : []
    if(uiOptions.inputPort&&inputEdges.length+directInputs.length!==1){options.setActionError('输入必须有唯一来源：上游连线或 App 绑定');return}
    const scopeNodeId=uiOptions.inputPort?inputEdges[0]?.source_node_id:targetNodeId
    const scopedInputBindings = directInputs.length
      ? application.bindings.filter(binding=>binding.direction==='input'&&binding.template_port_id===directInputs[0]!.input_id)
      : scopeNodeId || uiOptions.entryId
      ? collectNodeScopeInputBindings(template, application, scopeNodeId, uiOptions.entryId)
      : undefined
    const revision = options.previewRevision?.(template, targetNodeId, uiOptions.inputPort)
    const canSubmit = () => isCurrent() && revision === options.previewRevision?.(template, targetNodeId, uiOptions.inputPort) &&
      uiOptions.extensionActive?.() !== false
    const previewInputPayload = await options.buildPreviewInputBindings(scopedInputBindings)
    if (!previewInputPayload || !canSubmit()) return
    if (!directInputs.length && options.reviewPreview && (!await options.reviewPreview(template, scopeNodeId) || !isCurrent())) return
    options.clearActionMessages()
    options.clearContextMenu()
    const preserveImageViewerNodeId = readOptionalText(uiOptions.preserveImageViewerNodeId)
    const previewRun = await options.runWorkflowPreview({
      projectId: options.selectedProjectId.value,
      template,
      application,
      inputBindings: previewInputPayload.inputBindings,
      canSubmit,
      requiredReviewNodeId: uiOptions.extensionActive ? targetNodeId ?? undefined : undefined,
      fileUploads: previewInputPayload.fileUploads,
      displayOptions: { reopenImageViewerNodeId: preserveImageViewerNodeId, isCurrent },
      executionScope: targetNodeId && uiOptions.inputPort ? {kind:'node-input',targetNodeId,inputPort:uiOptions.inputPort,...(uiOptions.inputDisplay?{inputDisplay:structuredClone(uiOptions.inputDisplay)}:{})} : targetNodeId
        ? { kind: 'node', targetNodeId }
        : uiOptions.entryId ? { kind: 'entry-v1', entryId: uiOptions.entryId } : { kind: 'application' },
    })
    if (!previewRun || options.workflowApp.value !== sourceDocument) return
    // 受理响应不代表完成；会话统一处理终态与刷新恢复。
    return previewRun
  }

  return {
    saveInProgress,
    saveCurrentWorkflowApp,
    runPreview,
  }
}

function collectNodeScopeInputBindings(
  template: WorkflowGraphTemplate,
  application: FlowApplication,
  targetNodeId: string | null | undefined,
  entryId?: string,
): FlowApplicationBinding[] {
  const scopedNodeIds = previewScopeNodeIds(template, targetNodeId, entryId)
  const scopedTemplateInputIds = new Set(
    template.template_inputs
      .filter((input) => scopedNodeIds.has(input.target_node_id))
      .map((input) => input.input_id),
  )
  return application.bindings.filter(
    (binding) => binding.direction === 'input'
      && scopedTemplateInputIds.has(binding.template_port_id),
  )
}

function readOptionalText(value: unknown): string | null {
  return typeof value === 'string' && value.trim() ? value.trim() : null
}
