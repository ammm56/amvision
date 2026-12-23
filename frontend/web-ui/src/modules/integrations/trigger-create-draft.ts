import type { WorkflowAppVersionDetail, WorkflowJsonObject } from '@/workflows/workflow-editor/types'
import type { InputBindingMappingItem, WorkflowTriggerCapabilities, WorkflowTriggerSource } from './services/trigger-source.service'
import { supportsTriggerInputPayloadType } from './trigger-input-capabilities'

export const wizardProtocols = ['zeromq-topic', 'local-shared-memory', 'directory-watch', 'directory-poll', 'plc-register'] as const
export type WizardProtocol = typeof wizardProtocols[number]
export type MappingMode = 'source' | 'static' | 'skip'

const preparedInputs = new Set(['point-cloud-ref.v1', 'calibrated-raster.v1', 'calibrated-profiles.v1'])

export interface PublishedBinding {
  id: string
  name: string
  type: string
  required: boolean
}

export interface MappingDraft {
  mode: MappingMode
  source: string
  value: string
}

export interface PendingTriggerSave {
  id: string
  requestId: string
  projectId: string
  runtimeId: string
  revisionId: string
  kind: WizardProtocol
  name: string
  entryId?: string | null
  submittedAt: string
  draft?: {
    applicationId: string
    applicationName?: string
    runtimeName?: string
    versionLabel?: string
    mappedCount?: number
    outputNames?: string[]
    matchRule?: WorkflowJsonObject
    transport: WorkflowJsonObject
    timeout: number
    recordMode: 'none' | 'minimal' | 'full'
    returnDiagnostics?: boolean
    pollDelivery: 'event-only' | 'accepted-then-query'
    outputIds: string[]
    mappings: [string, MappingDraft][]
    automaticMappings?: [string, MappingDraft][]
  }
}

export function readPublishedBindings(version: WorkflowAppVersionDetail, direction: 'inputs' | 'outputs', entryId?: string): PublishedBinding[] {
  const routes = version.contract.entry_routes_v2
  const route = Array.isArray(routes) && entryId ? routes.find(item =>
    item && typeof item === 'object' && 'entry_id' in item && item.entry_id === entryId && item.kind === 'trigger',
  ) : undefined
  const allowed = route && typeof route === 'object' && !Array.isArray(route) ? route[direction] : undefined
  if (Array.isArray(routes) && !Array.isArray(allowed)) return []
  const definitions = version.contract[direction]
  if (!Array.isArray(definitions)) return []
  return definitions.flatMap((item) => {
    if (!item || typeof item !== 'object' || Array.isArray(item) || typeof item.binding_id !== 'string' || !item.binding_id) return []
    if (Array.isArray(allowed) && !allowed.includes(item.binding_id)) return []
    return [{
      id: item.binding_id,
      name: (typeof item.display_name === 'string' && item.display_name.trim())
        || (typeof item.title === 'string' && item.title.trim()) || item.binding_id,
      type: typeof item.payload_type_id === 'string' && item.payload_type_id ? item.payload_type_id : 'value.v1',
      required: item.required !== false,
    }]
  })
}

export function supportsWizardInput(kind: WizardProtocol, binding: PublishedBinding, capabilities: WorkflowTriggerCapabilities | null): boolean {
  if (preparedInputs.has(binding.type)) return kind === 'local-shared-memory'
  if (kind === 'zeromq-topic' && binding.type === 'image-ref.v1' && !capabilities?.zeromq_image_ref) return false
  return supportsTriggerInputPayloadType(kind, binding.type)
}

export function allowsStaticValue(binding: PublishedBinding): boolean {
  return binding.type === 'value.v1' || binding.type === 'text.v1'
}

export function isDirectoryProtocol(kind: WizardProtocol): boolean {
  return kind === 'directory-watch' || kind === 'directory-poll'
}

export function inferInput(kind: WizardProtocol, binding: PublishedBinding): MappingDraft {
  let source = ''
  if (kind === 'plc-register') {
    if (binding.id === 'request_trigger_event') source = 'event'
    else if (binding.type === 'value.v1' && binding.required) source = 'payload'
  } else if (kind === 'directory-watch' && binding.type === 'value.v1' && binding.id === 'request_json') {
    source = 'payload.directory_event_value'
  } else if (isDirectoryProtocol(kind) && binding.id === 'request_trigger_event') {
    source = 'event'
  } else if (isDirectoryProtocol(kind) && binding.id === 'request_trigger_payload') {
    source = 'payload'
  } else if (!isDirectoryProtocol(kind) && (binding.required || binding.type === 'image-ref.v1')) {
    source = `payload.${binding.id}`
  }
  return { mode: binding.required || source ? 'source' : 'skip', source, value: '' }
}

export function mappingIssue(binding: PublishedBinding, draft: MappingDraft, supported: boolean): string | null {
  if (!supported) return binding.required ? 'requiredUnsupported' : null
  if (draft.mode === 'skip') return binding.required ? 'mappingMissing' : null
  if (draft.mode === 'source') {
    const source = draft.source.trim()
    if (!source) return 'mappingMissing'
    if (!/^(payload|event|metadata)(\.[^.\s]+)*$/.test(source)) return 'invalidSourcePath'
    if (preparedInputs.has(binding.type) && !/^payload\.[^.\s]+$/.test(source)) return 'invalidPreparedPath'
    return null
  }
  if (!allowsStaticValue(binding) || !draft.value.trim()) return 'mappingMissing'
  if (binding.type === 'value.v1') {
    try { JSON.parse(draft.value) } catch { return 'invalidJson' }
  }
  return null
}

export function buildWizardMapping(binding: PublishedBinding, draft: MappingDraft): InputBindingMappingItem {
  const definition = { required: binding.required, payload_type_id: binding.type }
  if (draft.mode === 'source') return { ...definition, source: draft.source.trim() }
  return {
    ...definition,
    value: binding.type === 'text.v1' ? { text: draft.value } : { value: JSON.parse(draft.value) },
  }
}

export function matchesPendingTrigger(source: WorkflowTriggerSource, pending: PendingTriggerSave): boolean {
  return source.trigger_source_id === pending.id
    && source.project_id === pending.projectId
    && source.workflow_runtime_id === pending.runtimeId
    && source.trigger_kind === pending.kind
    && source.display_name === pending.name
    && (source.entry_id ?? null) === (pending.entryId ?? null)
    && source.metadata?.creation_request_id === pending.requestId
    && source.metadata?.validated_workflow_runtime_revision_id === pending.revisionId
}
