import { apiRequest, apiRequestWithHeaders } from '@/shared/api/http-client'
import { translate } from '@/platform/i18n'
import { parsePaginationHeaders, type PaginatedResult } from '@/shared/api/pagination'
import type { WorkflowJsonObject } from '@/workflows/workflow-editor/types'

export interface InputBindingMappingItem {
  source?: string | null
  value?: unknown
  required?: boolean
  payload_type_id?: string | null
  metadata?: WorkflowJsonObject
}

export interface TriggerResultMapping {
  result_bindings: string[]
}

export interface WorkflowTriggerSource {
  entry_id?: string | null
  format_id: string
  trigger_source_id: string
  project_id: string
  display_name: string
  trigger_kind: string
  workflow_runtime_id: string
  submit_mode: string
  enabled: boolean
  desired_state: string
  observed_state: string
  transport_config: WorkflowJsonObject
  match_rule: WorkflowJsonObject
  input_binding_mapping: Record<string, InputBindingMappingItem>
  result_mapping: TriggerResultMapping
  default_execution_metadata: WorkflowJsonObject
  ack_policy: string
  result_mode: string
  reply_timeout_seconds?: number | null
  debounce_window_ms?: number | null
  idempotency_key_path?: string | null
  last_triggered_at?: string | null
  last_error?: WorkflowJsonObject | string | null
  health_summary: WorkflowJsonObject
  metadata: WorkflowJsonObject
  created_at: string
  updated_at: string
  runtime_summary?: {
    application_id: string
    display_name: string
    observed_state: string
  } | null
  runtime_reference_state?: 'present' | 'missing' | 'unavailable' | null
  protocol_available?: boolean | null
  application_summary?: {
    application_id: string
    display_name: string
  } | null
}

export interface WorkflowTriggerSourceHealthSummary {
  adapter_configured: boolean
  adapter_running: boolean
  request_count: number
  request_count_rollover_count: number
  success_count: number
  success_count_rollover_count: number
  error_count: number
  error_count_rollover_count: number
  timeout_count: number
  timeout_count_rollover_count: number
  busy_count: number
  capacity_reject_count: number
  request_timeout_count: number
  response_ack_timeout_count: number
  cancel_count: number
  recent_error?: WorkflowJsonObject | string | null
  supervisor: WorkflowJsonObject
}

export interface WorkflowTriggerSourceHealth {
  trigger_source_id: string
  enabled: boolean
  desired_state: string
  observed_state: string
  last_triggered_at?: string | null
  last_error?: WorkflowJsonObject | string | null
  health_summary: WorkflowTriggerSourceHealthSummary
}

export interface WorkflowTriggerSourceCreateInput {
  entryId?: string | null
  projectId: string
  triggerSourceId: string
  displayName: string
  triggerKind: string
  workflowRuntimeId: string
  expectedRuntimeRevisionId?: string
  submitMode: string
  enabled?: boolean
  transportConfig?: WorkflowJsonObject
  matchRule?: WorkflowJsonObject
  inputBindingMapping?: Record<string, InputBindingMappingItem>
  resultMapping?: Partial<TriggerResultMapping>
  defaultExecutionMetadata?: WorkflowJsonObject
  ackPolicy?: string
  resultMode?: string
  replyTimeoutSeconds?: number | null
  debounceWindowMs?: number | null
  idempotencyKeyPath?: string | null
  metadata?: WorkflowJsonObject
}

export interface TriggerConfigurationUpdate {
  match_rule?: WorkflowJsonObject
  entry_id?: string | null
  expected_updated_at: string
  expected_runtime_revision_id: string
  workflow_runtime_id?: string
  operation_id: string
  display_name: string
  transport_config: WorkflowJsonObject
  input_binding_mapping: Record<string, InputBindingMappingItem>
  result_mapping: TriggerResultMapping
  default_execution_metadata: WorkflowJsonObject
  result_mode: string
  reply_timeout_seconds: number | null
  rescan_confirmed: boolean
}

export type ScanProgressAction = 'restore' | 'rescan'

export interface DirectoryPollProgress {
  state: 'initial' | 'ready' | 'missing' | 'invalid' | 'incompatible' | 'disabled'
  updated_at: string
  enabled: boolean
  confirmed_stopped: boolean
  scanning: boolean
  last_scan: {
    last_scan_at: string
    last_visible_count: number
    last_new_candidate_count: number
    last_batch_file_count: number
  } | null
  last_error: string | null
  checkpoint_path?: string | null
  checkpoint_sequence?: number | null
  checkpoint_from_backup?: boolean
  recorded_count: number | null
  checkpoint_updated_at: string | null
  restore_available: boolean
  operation: { action: ScanProgressAction; operation_id: string } | null
}

export interface WorkflowTriggerSourceStatusRefreshResult {
  items: WorkflowTriggerSource[]
  healthByTriggerSourceId: Record<string, WorkflowTriggerSourceHealth>
  failedTriggerSourceIds: string[]
}

export interface WorkflowTriggerSourceListQuery {
  projectId: string
  workflowRuntimeId?: string
  offset?: number
  limit?: number
  search?: string
  triggerKind?: string
  observedState?: string
  includeReferences?: boolean
  liveTriggerTimes?: boolean
  signal?: AbortSignal
}

function encodePathPart(value: string): string {
  return encodeURIComponent(value)
}

export async function listWorkflowTriggerSources(query: WorkflowTriggerSourceListQuery): Promise<PaginatedResult<WorkflowTriggerSource>> {
  const { payload, headers } = await apiRequestWithHeaders<WorkflowTriggerSource[]>('/workflows/trigger-sources', {
    signal: query.signal,
    query: {
      project_id: query.projectId,
      ...(query.workflowRuntimeId ? { workflow_runtime_id: query.workflowRuntimeId } : {}),
      search: query.search || undefined,
      trigger_kind: query.triggerKind || undefined,
      observed_state: query.observedState || undefined,
      include_references: query.includeReferences,
      live_trigger_times: query.liveTriggerTimes,
      offset: query.offset ?? 0,
      limit: query.limit ?? 100,
    },
  })
  return { items: payload, pagination: parsePaginationHeaders(headers) }
}

/** 精确读取一个 Runtime 绑定的全部 TriggerSource，不受单页 100 条限制。 */
export async function listAllWorkflowTriggerSourcesForRuntime(
  projectId: string,
  workflowRuntimeId: string,
): Promise<WorkflowTriggerSource[]> {
  const sources: WorkflowTriggerSource[] = []
  const visitedOffsets = new Set<number>()
  let offset = 0
  const limit = 100
  while (!visitedOffsets.has(offset)) {
    visitedOffsets.add(offset)
    const page = await listWorkflowTriggerSources({ projectId, workflowRuntimeId, offset, limit })
    sources.push(...page.items)
    const nextOffset = page.pagination.nextOffset
    if (!page.pagination.hasMore || nextOffset === null || visitedOffsets.has(nextOffset)) break
    offset = nextOffset
  }
  return sources
}

export async function getWorkflowTriggerSource(triggerSourceId: string, signal?: AbortSignal): Promise<WorkflowTriggerSource> {
  return apiRequest<WorkflowTriggerSource>(`/workflows/trigger-sources/${encodePathPart(triggerSourceId)}`, { signal })
}

export function updateTriggerConfiguration(id: string, body: TriggerConfigurationUpdate, signal: AbortSignal): Promise<WorkflowTriggerSource> {
  return apiRequest(`/workflows/trigger-sources/${encodePathPart(id)}/configuration`, { method: 'PATCH', body, signal })
}

export function getDirectoryPollProgress(id: string, signal: AbortSignal): Promise<DirectoryPollProgress> {
  return apiRequest(`/workflows/trigger-sources/${encodePathPart(id)}/scan-progress`, { signal })
}

export function changeDirectoryPollProgress(
  id: string, action: ScanProgressAction, expectedUpdatedAt: string, operationId: string, signal: AbortSignal,
): Promise<DirectoryPollProgress> {
  return apiRequest(`/workflows/trigger-sources/${encodePathPart(id)}/scan-progress`, {
    method: 'POST', body: { action, expected_updated_at: expectedUpdatedAt, operation_id: operationId }, signal,
  })
}

export interface WorkflowTriggerCapabilities {
  trigger_kinds: string[]
  zeromq_image_ref: boolean
}

export function getWorkflowTriggerCapabilities(projectId: string): Promise<WorkflowTriggerCapabilities> {
  return apiRequest('/workflows/trigger-sources/configuration/capabilities', { query: { project_id: projectId } })
}

export function resolveTriggerCreation(
  projectId: string, sourceId: string, requestId: string, signal: AbortSignal,
): Promise<{ state: 'created' | 'not_created' | 'removed'; checked_at: string; source: WorkflowTriggerSource | null }> {
  return apiRequest('/workflows/trigger-sources/configuration/creation-result', {
    method: 'POST', body: { project_id: projectId, trigger_source_id: sourceId, creation_request_id: requestId }, signal,
  })
}

export type TriggerDirectoryState = 'available' | 'invalid' | 'missing' | 'denied' | 'unavailable'

export function checkTriggerDirectory(
  projectId: string, directoryPath: string, signal: AbortSignal,
): Promise<{ state: TriggerDirectoryState; directory_path: string }> {
  return apiRequest('/workflows/trigger-sources/configuration/directory-check', {
    method: 'POST', body: { project_id: projectId, directory_path: directoryPath }, signal,
  })
}

export async function createWorkflowTriggerSource(input: WorkflowTriggerSourceCreateInput, signal?: AbortSignal): Promise<WorkflowTriggerSource> {
  return apiRequest<WorkflowTriggerSource>('/workflows/trigger-sources', {
    method: 'POST',
    signal,
    body: {
      trigger_source_id: input.triggerSourceId,
      project_id: input.projectId,
      display_name: input.displayName,
      entry_id: input.entryId ?? null,
      trigger_kind: input.triggerKind,
      workflow_runtime_id: input.workflowRuntimeId,
      expected_runtime_revision_id: input.expectedRuntimeRevisionId,
      submit_mode: input.submitMode,
      enabled: input.enabled ?? false,
      transport_config: input.transportConfig ?? {},
      match_rule: input.matchRule ?? {},
      input_binding_mapping: input.inputBindingMapping ?? {},
      result_mapping: input.resultMapping ?? {},
      default_execution_metadata: input.defaultExecutionMetadata ?? {},
      ack_policy: input.ackPolicy ?? (input.submitMode === 'sync' ? 'ack-after-run-finished' : 'ack-after-run-created'),
      result_mode: input.resultMode ?? (input.submitMode === 'sync' ? 'sync-reply' : 'accepted-then-query'),
      reply_timeout_seconds: input.replyTimeoutSeconds ?? null,
      debounce_window_ms: input.debounceWindowMs ?? null,
      idempotency_key_path: input.idempotencyKeyPath ?? null,
      metadata: input.metadata ?? {},
    },
  })
}

export async function enableWorkflowTriggerSource(triggerSourceId: string, signal?: AbortSignal): Promise<WorkflowTriggerSource> {
  return apiRequest<WorkflowTriggerSource>(`/workflows/trigger-sources/${encodePathPart(triggerSourceId)}/enable`, { method: 'POST', signal })
}

export async function disableWorkflowTriggerSource(triggerSourceId: string, signal?: AbortSignal): Promise<WorkflowTriggerSource> {
  return apiRequest<WorkflowTriggerSource>(`/workflows/trigger-sources/${encodePathPart(triggerSourceId)}/disable`, { method: 'POST', signal })
}

export async function deleteWorkflowTriggerSource(triggerSourceId: string, signal?: AbortSignal): Promise<void> {
  return apiRequest<void>(`/workflows/trigger-sources/${encodePathPart(triggerSourceId)}/stopped`, {
    method: 'DELETE', responseType: 'void', signal,
  })
}

export async function getWorkflowTriggerSourceHealth(triggerSourceId: string, signal?: AbortSignal): Promise<WorkflowTriggerSourceHealth> {
  return apiRequest<WorkflowTriggerSourceHealth>(`/workflows/trigger-sources/${encodePathPart(triggerSourceId)}/health`, { signal })
}

/** 主动读取 TriggerSource 适配器状态；刷新失败项显式标为 unknown，避免沿用过期状态。 */
export async function refreshWorkflowTriggerSourceStatuses(
  sources: WorkflowTriggerSource[],
): Promise<WorkflowTriggerSourceStatusRefreshResult> {
  const results: Array<{
    item: WorkflowTriggerSource
    health: WorkflowTriggerSourceHealth | null
    failed: boolean
  }> = []
  const concurrency = 8
  for (let offset = 0; offset < sources.length; offset += concurrency) {
    const batch = await Promise.all(sources.slice(offset, offset + concurrency).map(async (source) => {
      try {
        const health = await getWorkflowTriggerSourceHealth(source.trigger_source_id)
        return {
          item: {
            ...source,
            enabled: health.enabled,
            desired_state: health.desired_state,
            observed_state: health.observed_state,
            last_triggered_at: health.last_triggered_at ?? null,
            last_error: health.last_error ?? null,
            health_summary: { ...health.health_summary },
          },
          health,
          failed: false,
        }
      } catch (error) {
        const message = error instanceof Error ? error.message : translate('triggerSources.messages.healthFailed')
        return {
          item: {
            ...source,
            observed_state: 'unknown',
            last_error: translate('triggerSources.messages.statusRefreshFailed', { message }),
            health_summary: { status_refresh_failed: true },
          },
          health: null,
          failed: true,
        }
      }
    }))
    results.push(...batch)
  }
  return {
    items: results.map((result) => result.item),
    healthByTriggerSourceId: Object.fromEntries(
      results
        .filter((result): result is typeof result & { health: WorkflowTriggerSourceHealth } => result.health !== null)
        .map((result) => [result.item.trigger_source_id, result.health]),
    ),
    failedTriggerSourceIds: results
      .filter((result) => result.failed)
      .map((result) => result.item.trigger_source_id),
  }
}
