import { apiV2Request } from '@/shared/api/http-client'

export type Part = 'backend' | 'ui'
export type NodePackAction = 'install' | 'upgrade' | 'rollback' | 'enable' | 'disable' | 'uninstall'

export interface Artifact {
  digest: string
  archive_sha256: string
  dependencies: string[]
  node_types: string[]
  module: string
}
export interface Selection {
  enabled: boolean
  version: string | null
  versions: Record<string, Artifact>
  upgrade_versions?: string[]
}
export interface Release {
  archive_sha256: string
  versions: Partial<Record<Part, string>>
  digests: Partial<Record<Part, string>>
  installed_parts: Part[]
  installed_by: string
  installed_at: string
}
export interface PackageStatus {
  activation: number
  publisher_id: string
  backend: Selection
  ui: Selection
  bound: boolean
  releases: Record<string, Release>
  owned_nodes: string[]
}
export interface ServiceDeclaration {
  serviceId: string
  resources: string[]
  configSchema: Record<string, unknown>
  capabilities: string[]
  timeoutSeconds: number
  schemaVersion: number
}
export interface DependencyIssue {
  node_pack_id: string
  version: string
  code: string
  dependency?: string
  provider?: string
  required?: string | null
  actual?: string | null
  blocking?: boolean
}
export interface NodePackStatusResponse {
  generation: number
  packages: Record<string, PackageStatus>
  unavailable: string[]
  backend_errors: Record<string, string>
  dependency_issues?: DependencyIssue[]
  ui_errors: Record<string, string>
  ui_error_codes?: Record<string, string>
  services: Record<string, ServiceDeclaration[]>
}

export interface ChangeIntent {
  action: NodePackAction
  node_pack_id?: string
}
export interface NodePackChange extends ChangeIntent {
  node_pack_id: string
  parts: Part[]
  enabled?: boolean | null
  versions?: Partial<Record<Part, string>>
}

export interface NodePackImpact {
  published?: { project_id: string; application_id: string; version: string; name?: string }[]
  drafts?: { project_id: string; application_id: string; name: string }[]
  runtimes?: { project_id: string; application_id: string; runtime_id: string; name: string; state: string; release: string }[]
  services?: { project_id: string; instance_id: string; service_id: string; name: string; state?: string }[]
  blocked?: boolean
}
export type Blocker = string | { reason: string; node_pack_id?: string; [key: string]: unknown }

export interface Preview {
  generation: number
  change: NodePackChange
  versions: Record<Part, string | null>
  ui_bound: boolean
  affected_pack_ids: string[]
  impact: NodePackImpact
  blockers: Blocker[]
  dependency_issues?: DependencyIssue[]
  warnings: Blocker[]
  archive_sha256: string | null
  expires_at: number
  expected_revision: string
}
export interface NodePackOperation {
  operation_id: string
  status: 'preparing' | 'succeeded' | 'failed'
  change: NodePackChange
  versions: Preview['versions']
  actor: string
  archive_sha256: string | null
  before: string
  after: string
  started_at: string
  completed_at?: string
  registration?: 'verified' | 'not_required' | 'deferred'
  generation?: number
}

const packs = '/workflows/node-packs'
const services = '/workflows/node-pack-services'

export function getNodePackStatus(signal?: AbortSignal): Promise<NodePackStatusResponse> {
  return apiV2Request(packs + '/status', { cache: 'no-store', ...(signal ? { signal } : {}) })
}

export function getNodePackZip(id: string, release: string, signal: AbortSignal): Promise<Blob> {
  return apiV2Request(packs + '/' + encodeURIComponent(id) + '/releases/' + encodeURIComponent(release) + '/download', {
    responseType: 'blob', retryTransientRead: false, signal,
  })
}

function form(change: NodePackChange, archive?: File): FormData {
  const body = new FormData()
  body.set('change', JSON.stringify(change))
  if (archive) body.set('package', archive)
  return body
}

export function previewNodePackChange(change: NodePackChange, archive?: File, signal?: AbortSignal): Promise<Preview> {
  return apiV2Request(packs + '/changes/preview', { method: 'POST', body: form(change, archive), signal })
}

export function commitNodePackChange(change: NodePackChange, id: string, revision: string, archive?: File): Promise<NodePackOperation> {
  const body = form(change, archive)
  body.set('operation_id', id)
  body.set('expected_revision', revision)
  return apiV2Request(packs + '/changes', { method: 'POST', body, retryOnUnauthorized: false })
}

export function getNodePackOperation(id: string): Promise<NodePackOperation> {
  return apiV2Request(packs + '/operations/' + encodeURIComponent(id), { cache: 'no-store' })
}

export interface Instance {
  instance_id: string
  project_id: string
  name: string
  pack_id: string
  service_id: string
  version: number
  config_revision: number
  generation: number
  desired: boolean
  state: 'stopped' | 'starting' | 'running' | 'stopping' | 'unconfirmed' | 'backoff' | 'blocked'
  failures: number
  retry_at: number
  last_ready_at: number | null
  released_at: number | null
  reason: string | null
}

export type ServiceCommand = {
  project_id: string
  operation_id: string
} & (
  | { name: string; pack_id: string; service_id: string; expected_generation: number; config: Record<string, unknown> }
  | ({ expected_version: number; config_revision: number } & (
    | { action: 'configure'; expected_generation: number; config: Record<string, unknown> }
    | { action: 'start'; expected_generation: number; capabilities: string[] }
    | { action: 'stop' }
  ))
)

export function listInstances(projectId: string, signal?: AbortSignal): Promise<Instance[]> {
  return apiV2Request(services, { query: { project_id: projectId }, cache: 'no-store', ...(signal ? { signal } : {}) })
}

export function submitServiceCommand(body: ServiceCommand, instanceId?: string): Promise<Instance> {
  const path = instanceId ? services + '/' + encodeURIComponent(instanceId) + '/operations' : services
  return apiV2Request(path, { method: 'POST', body, retryOnUnauthorized: false })
}
