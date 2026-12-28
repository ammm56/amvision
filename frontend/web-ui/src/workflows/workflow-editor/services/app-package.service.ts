import { apiRequest } from '@/shared/api/http-client'
import type { Device } from '../project/devices'

export interface TriggerRef {
  key: string
  runtime: string
  display_name: string
  trigger_kind: string
}

export interface PackageSummary {
  display_name: string
  versions: {key: string; display_version: string}[]
  runtimes: {key: string; display_name: string; version: string; request_timeout_seconds: number}[]
  triggers: TriggerRef[]
  dependencies: Record<string, {kind: string; name: string; version?: string; key?: string}[]>
}

export const protocolName = (value: string) => ({
  'zeromq-topic': 'ZeroMQ', 'local-shared-memory': '本地共享内存', 'directory-poll': '目录轮询',
  'directory-watch': '目录监听', 'plc-register': 'PLC 寄存器',
} as Record<string,string>)[value] || value

const root = (project: string) => `/workflows/projects/${encodeURIComponent(project)}/app-packages`

export interface TriggerConfig extends TriggerRef {
  submit_mode: string
  transport_config: Record<string, string | number | boolean>
  match_rule: Record<string, unknown>
  input_binding_mapping: Record<string, unknown>
  result_mapping: Record<string, unknown>
  reply_timeout_seconds: number | null
  result_mode: string
  ack_policy: string
}
export type ConnectionSettings = Pick<Device, 'driver' | 'connection' | 'channels'>
export interface AccessGrant {
  device_id: string
  name: string
  revision: number
  channel: string
  actions: string[]
}
export interface ImportReport extends PackageSummary {
  target_application_id?: string | null
  private_devices?: {key: string; locations: string[]; settings: ConnectionSettings}[]
  required_grants?: AccessGrant[]
  node_change_id: string | null
  node_changes: {scope: string; source: NodeDependency; target: NodeDependency}[]
  triggers: TriggerConfig[]
  resources: {key: string; name: string; kind: string; selected: string; options: {value: string; label: string}[]}[]
  issues: {key: string; message: string}[]
}
interface NodeDependency {
  name: string
  kind: 'node' | 'pack'
  version: string
  sha256: string
}
export interface ImportResult {
  state: 'importing' | 'failed' | 'completed' | 'recovery-required'
  application_id: string
  operation_id: string
}
export interface ImportOptions {
  confirmed_devices?: Record<string, ConnectionSettings>
  accepted_node_changes?: string
  display_name: string
  mappings: Record<string, string>
  triggers: TriggerConfig[]
}
export function transferPackage(project: string, file: File, signal: AbortSignal, options: ImportOptions | undefined, operation: string, commit = false) {
  const body = new FormData()
  body.append('package', file)
  if (options) body.append('options', JSON.stringify(options))
  const path = root(project) + '/import'
  const request = { method: 'POST' as const, body, signal, retryOnUnauthorized: false,
    headers: { 'Idempotency-Key': operation } }
  if (commit) return apiRequest<ImportResult>(path, request)
  return apiRequest<ImportReport>(path + (options ? '/validate' : '/preview'), request)
}
export function getReceipt(project: string, operation: string, signal: AbortSignal) {
  return apiRequest<ImportResult>(root(project) + '/imports/' + encodeURIComponent(operation), { signal })
}

export function previewExport(project: string, id: string, signal: AbortSignal) {
  return apiRequest<PackageSummary & {revision: string; latest_version: string | null}>(root(project) + '/export/preview', {
    method: 'POST', body: { application_id: id }, signal,
  })
}

export function exportPackage(project: string, id: string, revision: string, runtimes: string[], triggers: string[], signal: AbortSignal) {
  return apiRequest<Blob>(root(project) + '/export', {
    method: 'POST', body: { application_id: id, revision, runtimes, triggers },
    signal, responseType: 'blob', retryOnUnauthorized: false,
  })
}
