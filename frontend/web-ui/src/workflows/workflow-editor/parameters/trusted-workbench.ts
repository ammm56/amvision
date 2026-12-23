/** 仅保留旧版源码样例使用的类型。受管制品以 sdks/node/python/src/amvar_node_sdk/workbench.d.ts 为准。 */
import type { Component } from 'vue'
import type { WorkflowGraphTemplate } from '../types'
import type { DeviceMaintenance } from './trusted-device-actions'

export interface PreviewReview {
  blocked: boolean
  title: string
  message: string
  details: string
}

export interface WorkbenchExtension {
  version: string
  supports: (nodeType: string) => boolean
  inspector?: Component
  editor?: (nodeType: string, parameter: string) => Component | undefined
  graphIssue?: (graph: WorkflowGraphTemplate) => { nodeId: string; message: string } | null
  previewReview?: (graph: WorkflowGraphTemplate, target?: string | null) => PreviewReview | null
  maintenance?: DeviceMaintenance
}
