import { apiRequest, apiRequestWithHeaders } from '@/shared/api/http-client'
import type { WorkflowNodePackManifest } from '@/workflows/workflow-editor/types'

export interface NodePackStatusIssue {
  severity: string
  code: string
  message: string
  details: Record<string, unknown>
}

export interface NodePackStatusLog {
  level: string
  message: string
  created_at: string
  details: Record<string, unknown>
}

export interface NodePackDependencyStatus {
  node_pack_id: string
  version_range: string | null
  installed: boolean
  enabled: boolean
  version: string | null
  satisfied: boolean
}

export interface NodePackStatusItem {
  node_pack_id: string
  display_name: string
  version: string | null
  state: 'loaded' | 'disabled' | 'failed' | string
  enabled: boolean
  source_dir: string
  manifest_path: string | null
  custom_node_catalog_path: string | null
  loaded_at: string | null
  node_count: number
  capabilities: string[]
  dependencies: NodePackDependencyStatus[]
  issues: NodePackStatusIssue[]
  logs: NodePackStatusLog[]
  manifest: WorkflowNodePackManifest | null
}

export interface NodePackStatusResponse {
  generated_at: string
  custom_nodes_root_dir: string
  items: NodePackStatusItem[]
  logs: NodePackStatusLog[]
}

export interface NodePackVersion {
  node_pack_id: string
  version: string
  content_sha256: string
  directory_name: string
  installed_at: string
  installed_by: string
  source_file_name: string | null
  active: boolean
  download_available?: boolean
}

export interface NodePackAuditRecord {
  event_id: string
  action: string
  status: 'succeeded' | 'failed' | string
  created_at: string
  actor_id: string
  node_pack_id: string | null
  from_version: string | null
  to_version: string | null
  content_sha256: string | null
  source_file_name: string | null
  details: Record<string, unknown>
}

export interface NodePackLifecycleResponse {
  node_pack_id: string
  version: string
  active_directory: string
  versions: NodePackVersion[]
  audit: NodePackAuditRecord
  status: NodePackStatusResponse
}

export async function getNodePackStatus(): Promise<NodePackStatusResponse> {
  return apiRequest<NodePackStatusResponse>('/workflows/node-pack-status')
}

export async function reloadNodePacks(confirmation?: NodePackConfirmation): Promise<NodePackStatusResponse> {
  return apiRequest<NodePackStatusResponse>('/workflows/node-packs/reload', { method: 'POST', query: confirmation })
}

export async function validateNodePack(nodePackId: string): Promise<NodePackStatusResponse> {
  return apiRequest<NodePackStatusResponse>(`/workflows/node-packs/${encodeURIComponent(nodePackId)}/validate`, { method: 'POST' })
}

export async function enableNodePack(nodePackId: string, confirmation?: NodePackConfirmation): Promise<NodePackStatusResponse> {
  return apiRequest<NodePackStatusResponse>(`/workflows/node-packs/${encodeURIComponent(nodePackId)}/enable`, { method: 'POST', query: confirmation })
}

export async function disableNodePack(nodePackId: string, confirmation?: NodePackConfirmation): Promise<NodePackStatusResponse> {
  return apiRequest<NodePackStatusResponse>(`/workflows/node-packs/${encodeURIComponent(nodePackId)}/disable`, { method: 'POST', query: confirmation })
}

export async function getNodePackLogs(nodePackId: string, signal?: AbortSignal): Promise<NodePackStatusLog[]> {
  return apiRequest<NodePackStatusLog[]>(`/workflows/node-packs/${encodeURIComponent(nodePackId)}/logs`, signal ? { signal } : undefined)
}

export async function installNodePack(packageFile: File, enabled = true, confirmation?: NodePackConfirmation & { archive_sha256: string }): Promise<NodePackLifecycleResponse> {
  const body = new FormData()
  body.set('package', packageFile)
  body.set('enabled', String(enabled))
  if (confirmation) body.set('trusted_source', 'true')
  return apiRequest<NodePackLifecycleResponse>('/workflows/node-packs/install', {
    method: 'POST',
    body,
    query: confirmation,
  })
}

export async function getNodePackVersions(nodePackId: string): Promise<NodePackVersion[]> {
  return apiRequest<NodePackVersion[]>(`/workflows/node-packs/${encodeURIComponent(nodePackId)}/versions`)
}

export async function getNodePackZip(nodePackId: string, version: string, signal: AbortSignal): Promise<Blob> {
  return apiRequest<Blob>(`/workflows/node-packs/${encodeURIComponent(nodePackId)}/versions/${encodeURIComponent(version)}/download`, {
    responseType: 'blob', retryTransientRead: false, signal,
  })
}

export async function rollbackNodePack(nodePackId: string, targetVersion: string, confirmation?: NodePackConfirmation): Promise<NodePackLifecycleResponse> {
  return apiRequest<NodePackLifecycleResponse>(
    `/workflows/node-packs/${encodeURIComponent(nodePackId)}/rollback/${encodeURIComponent(targetVersion)}`,
    { method: 'POST', query: confirmation },
  )
}

export async function getNodePackAudit(nodePackId?: string): Promise<NodePackAuditRecord[]> {
  return apiRequest<NodePackAuditRecord[]>('/workflows/node-packs/audit', {
    query: { node_pack_id: nodePackId, limit: 200 },
  })
}

export async function getNodePackAuditPage(
  nodePackId: string, filters: { offset: number; limit: number; action?: string; status?: string }, signal: AbortSignal,
): Promise<{ items: NodePackAuditRecord[]; total: number }> {
  const { payload, headers } = await apiRequestWithHeaders<NodePackAuditRecord[]>('/workflows/node-packs/audit', {
    query: { node_pack_id: nodePackId, ...filters }, signal,
  })
  return { items: payload, total: Number(headers.get('x-total-count') ?? payload.length) }
}

export type NodePackAction = 'install' | 'enable' | 'disable' | 'rollback' | 'reload'

export interface NodePackChange {
  action: NodePackAction
  node_pack_id?: string
  target_version?: string
}

export type NodePackConfirmation = { operation_id: string; expected_revision: string }

export interface NodePackImpact {
  revision: string
  affected_pack_ids: string[]
  published: { project_id: string; application_id: string; version: string; name?: string }[]
  drafts: { project_id: string; application_id: string; name: string }[]
  runtimes: { project_id: string; application_id: string; runtime_id: string; name: string; state: string }[]
  blocked: boolean
  blocker?: { message: string; details: Record<string, unknown> } | null
}

export interface NodePackInstallPreview {
  node_pack_id: string
  display_name: string
  version: string
  current_version: string | null
  node_count: number
  dependencies: { nodePackId?: string; versionRange?: string }[]
  compatibility: Record<string, unknown>
  archive_sha256: string
  unchanged: boolean
  impact: NodePackImpact
}

export interface NodePackOperation {
  operation_id: string
  status: 'running' | 'succeeded' | 'failed' | 'failed_restored' | 'recovery_required' | 'not_received'
  changed_at: string
  message: string | null
  current_version?: string | null
}

export function previewNodePackInstall(packageFile: File): Promise<NodePackInstallPreview> {
  const body = new FormData()
  body.set('package', packageFile)
  return apiRequest('/workflows/node-packs/install/preview', { method: 'POST', body })
}

export function previewNodePackChange(change: NodePackChange): Promise<NodePackImpact> {
  return apiRequest('/workflows/node-packs/change-preview', { method: 'POST', body: change })
}

export function getNodePackOperation(id: string): Promise<NodePackOperation> {
  return apiRequest('/workflows/node-packs/operations/' + encodeURIComponent(id))
}

export function closeUnreceivedNodePackOperation(id: string, action: NodePackAction): Promise<NodePackOperation> {
  return apiRequest('/workflows/node-packs/operations/' + encodeURIComponent(id) + '/close-unreceived', {
    method: 'POST', query: { action },
  })
}
