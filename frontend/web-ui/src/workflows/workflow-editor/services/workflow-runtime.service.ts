import { apiRequest, apiRequestWithHeaders, apiV2Request } from '@/shared/api/http-client'
import { ApiError } from '@/shared/api/error'
import { translate } from '@/platform/i18n'
import { parsePaginationHeaders, type PaginatedResult } from '@/shared/api/pagination'
import type {
  WorkflowAppRuntime,
  WorkflowAppRuntimeEvent,
  WorkflowAppRuntimeInstance,
  WorkflowExecutionPolicy,
  WorkflowJsonObject,
  WorkflowRun,
  WorkflowRunEvent,
  WorkflowRuntimeRevision,
} from '../types'
import type { WorkflowPreviewFileUpload } from '../preview/useWorkflowPreviewInputs'

export interface WorkflowRuntimeListQuery {
  projectId: string
  applicationId?: string
  applicationIds?: string[]
  offset?: number
  limit?: number
}

export interface WorkflowPreviewInputDisplay { region: WorkflowJsonObject }

export interface RuntimeDeviceTarget {
  node_pack_id: string
  activation: number
  ui_digest: string
  provider: string
  serial_number: string
  state_token: string
  workflow_runtime_revision_id: string
  runtime_generation: number
  worker_instance_id: string
}

interface RuntimeDeviceActionResult {
  format_id: 'amvar.runtime-device-status.v1'
  provider: string
  serial_number: string
  state: string
  last_error?: string | null
}

export function performRuntimeDeviceAction(
  workflowRuntimeId: string,
  input: RuntimeDeviceTarget & { action: string; reason: string; confirmed: true },
): Promise<RuntimeDeviceActionResult> {
  const { node_pack_id, activation, ui_digest, ...action } = input
  return apiV2Request<RuntimeDeviceActionResult>(
    `/workflows/app-runtimes/${encodePathPart(workflowRuntimeId)}/devices/actions`,
    { method: 'POST', body: {
      node_pack_id, activation, ui_digest, action: { format_id: 'amvar.runtime-device-action.v1', ...action },
    } },
  )
}

export type WorkflowPreviewExecutionScope =
  | { kind: 'application' }
  | { kind: 'entry-v1'; entryId: string }
  | { kind: 'node'; targetNodeId: string }
  | { kind: 'node-input'; targetNodeId: string; inputPort: string; inputDisplay?: WorkflowPreviewInputDisplay }

interface WorkflowAppRuntimeCreateBaseInput {
  projectId: string
  executionPolicyId?: string | null
  displayName?: string
  requestTimeoutSeconds?: number | null
  heartbeatIntervalSeconds?: number | null
  heartbeatTimeoutSeconds?: number | null
  metadata?: WorkflowJsonObject
}

export type WorkflowAppRuntimeCreateInput = WorkflowAppRuntimeCreateBaseInput & (
  | { workflowAppVersionId: string; applicationId?: never }
  | { applicationId: string; workflowAppVersionId?: never }
)

export interface WorkflowAppRuntimeSelectVersionInput {
  workflowAppVersionId: string
  expectedGeneration: number
  allowBreakingContract?: boolean
  breakingChangeReason?: string | null
}

export interface WorkflowAppRuntimeConfigUpdateInput {
  expectedGeneration: number
  displayName?: string
  requestTimeoutSeconds?: number | null
  workflowRunRecordMode?: 'none' | 'minimal' | 'full'
  returnDiagnostics?: boolean
}

export interface WorkflowRunListQuery {
  projectId: string
  workflowRuntimeId?: string
  applicationId?: string
  workflowAppVersionId?: string
  state?: string
  search?: string
  startedFrom?: string
  offset?: number
  limit?: number
}

export interface WorkflowRuntimeInvokeInput {
  inputBindings?: WorkflowJsonObject
  fileUploads?: WorkflowPreviewFileUpload[]
  executionMetadata?: WorkflowJsonObject
  timeoutSeconds?: number | null
}

export interface WorkflowRuntimeStatusRefreshResult {
  items: WorkflowAppRuntime[]
  failedRuntimeIds: string[]
}

export interface WorkflowExecutionPolicyCreateInput {
  projectId: string
  executionPolicyId: string
  displayName: string
  policyKind: string
  defaultTimeoutSeconds?: number
  maxRunTimeoutSeconds?: number
  traceLevel?: string
  retainNodeRecordsEnabled?: boolean
  retainTraceEnabled?: boolean
  metadata?: WorkflowJsonObject
}

function encodePathPart(value: string): string {
  return encodeURIComponent(value)
}

export async function createWorkflowExecutionPolicy(input: WorkflowExecutionPolicyCreateInput): Promise<WorkflowExecutionPolicy> {
  return apiRequest<WorkflowExecutionPolicy>('/workflows/execution-policies', {
    method: 'POST',
    body: {
      project_id: input.projectId,
      execution_policy_id: input.executionPolicyId,
      display_name: input.displayName,
      policy_kind: input.policyKind,
      default_timeout_seconds: input.defaultTimeoutSeconds ?? 30,
      max_run_timeout_seconds: input.maxRunTimeoutSeconds ?? input.defaultTimeoutSeconds ?? 30,
      trace_level: input.traceLevel ?? 'none',
      retain_node_records_enabled: input.retainNodeRecordsEnabled ?? false,
      retain_trace_enabled: input.retainTraceEnabled ?? false,
      metadata: input.metadata ?? {},
    },
  })
}

export async function listWorkflowExecutionPolicies(query: WorkflowRuntimeListQuery): Promise<PaginatedResult<WorkflowExecutionPolicy>> {
  const { payload, headers } = await apiRequestWithHeaders<WorkflowExecutionPolicy[]>('/workflows/execution-policies', {
    query: { project_id: query.projectId, offset: query.offset ?? 0, limit: query.limit ?? 100 },
  })
  return { items: payload, pagination: parsePaginationHeaders(headers) }
}

export async function getWorkflowExecutionPolicy(executionPolicyId: string): Promise<WorkflowExecutionPolicy> {
  return apiRequest<WorkflowExecutionPolicy>(`/workflows/execution-policies/${encodePathPart(executionPolicyId)}`)
}

export async function readProjectObjectContentBlob(projectId: string, objectKey: string, signal?: AbortSignal): Promise<Blob> {
  return apiRequest<Blob>(`/projects/${encodePathPart(projectId)}/files/content`, {
    query: { object_key: objectKey },
    responseType: 'blob',
    signal,
  })
}

export async function createWorkflowAppRuntime(input: WorkflowAppRuntimeCreateInput): Promise<WorkflowAppRuntime> {
  return apiRequest<WorkflowAppRuntime>('/workflows/app-runtimes', {
    method: 'POST',
    body: {
      project_id: input.projectId,
      application_id: 'applicationId' in input ? input.applicationId : null,
      workflow_app_version_id: 'workflowAppVersionId' in input ? input.workflowAppVersionId : null,
      execution_policy_id: input.executionPolicyId ?? null,
      display_name: input.displayName ?? '',
      request_timeout_seconds: input.requestTimeoutSeconds ?? null,
      heartbeat_interval_seconds: input.heartbeatIntervalSeconds ?? null,
      heartbeat_timeout_seconds: input.heartbeatTimeoutSeconds ?? null,
      metadata: input.metadata ?? {},
    },
  })
}

export async function listWorkflowAppRuntimes(query: WorkflowRuntimeListQuery, signal?: AbortSignal): Promise<PaginatedResult<WorkflowAppRuntime>> {
  const { payload, headers } = await apiRequestWithHeaders<WorkflowAppRuntime[]>('/workflows/app-runtimes', {
    ...(signal ? { signal } : {}),
    query: {
      project_id: query.projectId,
      ...(query.applicationId ? { application_id: query.applicationId } : {}),
      ...(query.applicationIds?.length ? { application_ids: query.applicationIds.join(',') } : {}),
      offset: query.offset ?? 0,
      limit: query.limit ?? 100,
    },
  })
  return { items: payload, pagination: parsePaginationHeaders(headers) }
}

export async function getWorkflowAppRuntime(workflowRuntimeId: string): Promise<WorkflowAppRuntime> {
  return apiRequest<WorkflowAppRuntime>(`/workflows/app-runtimes/${encodePathPart(workflowRuntimeId)}`)
}

export async function getWorkflowAppRuntimeEvents(workflowRuntimeId: string, afterSequence?: number, limit?: number): Promise<WorkflowAppRuntimeEvent[]> {
  return apiRequest<WorkflowAppRuntimeEvent[]>(`/workflows/app-runtimes/${encodePathPart(workflowRuntimeId)}/events`, {
    query: { after_sequence: afterSequence, limit },
  })
}

export async function startWorkflowAppRuntime(workflowRuntimeId: string): Promise<WorkflowAppRuntime> {
  return apiRequest<WorkflowAppRuntime>(`/workflows/app-runtimes/${encodePathPart(workflowRuntimeId)}/start`, { method: 'POST' })
}

export async function stopWorkflowAppRuntime(workflowRuntimeId: string): Promise<WorkflowAppRuntime> {
  return apiRequest<WorkflowAppRuntime>(`/workflows/app-runtimes/${encodePathPart(workflowRuntimeId)}/stop`, { method: 'POST' })
}

export async function restartWorkflowAppRuntime(workflowRuntimeId: string): Promise<WorkflowAppRuntime> {
  return apiRequest<WorkflowAppRuntime>(`/workflows/app-runtimes/${encodePathPart(workflowRuntimeId)}/restart`, { method: 'POST' })
}

export async function getWorkflowAppRuntimeHealth(workflowRuntimeId: string, signal?: AbortSignal): Promise<WorkflowAppRuntime> {
  return apiRequest<WorkflowAppRuntime>(`/workflows/app-runtimes/${encodePathPart(workflowRuntimeId)}/health`, { signal })
}

export interface EntryAdmission {
  entry_id: string
  display_name: string
  group_id: string
  group_name: string
  required: boolean
  kind: string
  ready: boolean
  busy: boolean
  can_accept: boolean
  allow_when_degraded: boolean
  reason?: string | null
  worker_instance_id?: string | null
  bindings: Array<{ trigger_source_id: string; trigger_kind: string; ready: boolean }>
}

export interface RuntimeAdmission {
  format_id: 'amvar.workflow-status.v1'
  project_id: string
  workflow_runtime_id: string
  workflow_runtime_revision_id: string | null
  runtime_generation: number
  ready: boolean
  checked_at: string | null
  failed_groups: string[]
  reason?: string | null
  entries: EntryAdmission[]
}

export async function getWorkflowRuntimeStatus(project: string, runtime: string, signal: AbortSignal) {
  const result = await apiRequest<RuntimeAdmission>(`/workflows/app-runtimes/${encodePathPart(runtime)}/status`, {
    signal, query: { project_id: project }, acceptStatus: [503], retryTransientRead: false,
  })
  if (result.format_id !== 'amvar.workflow-status.v1' || result.project_id !== project
    || result.workflow_runtime_id !== runtime || !Array.isArray(result.entries)) throw new Error('Invalid runtime status')
  return result
}

export async function listWorkflowRuntimeRevisions(workflowRuntimeId: string): Promise<WorkflowRuntimeRevision[]> {
  return apiRequest<WorkflowRuntimeRevision[]>(`/workflows/app-runtimes/${encodePathPart(workflowRuntimeId)}/revisions`)
}

export async function getWorkflowRuntimeRevision(
  workflowRuntimeId: string,
  workflowRuntimeRevisionId: string,
): Promise<WorkflowRuntimeRevision> {
  return apiRequest<WorkflowRuntimeRevision>(
    `/workflows/app-runtimes/${encodePathPart(workflowRuntimeId)}/revisions/${encodePathPart(workflowRuntimeRevisionId)}`,
  )
}

export async function selectWorkflowAppRuntimeVersion(
  workflowRuntimeId: string,
  input: WorkflowAppRuntimeSelectVersionInput,
): Promise<WorkflowAppRuntime> {
  return apiRequest<WorkflowAppRuntime>(
    `/workflows/app-runtimes/${encodePathPart(workflowRuntimeId)}/select-version`,
    {
      method: 'POST',
      body: {
        workflow_app_version_id: input.workflowAppVersionId,
        expected_generation: input.expectedGeneration,
        allow_breaking_contract: input.allowBreakingContract ?? false,
        breaking_change_reason: input.breakingChangeReason ?? null,
      },
    },
  )
}

export async function updateWorkflowAppRuntimeConfig(
  workflowRuntimeId: string,
  input: WorkflowAppRuntimeConfigUpdateInput,
): Promise<WorkflowAppRuntime> {
  return apiRequest<WorkflowAppRuntime>(
    `/workflows/app-runtimes/${encodePathPart(workflowRuntimeId)}`,
    {
      method: 'PATCH',
      body: {
        expected_generation: input.expectedGeneration,
        ...(input.displayName !== undefined ? { display_name: input.displayName } : {}),
        ...(input.requestTimeoutSeconds !== undefined
          ? { request_timeout_seconds: input.requestTimeoutSeconds }
          : {}),
        ...(input.workflowRunRecordMode !== undefined
          ? { workflow_run_record_mode: input.workflowRunRecordMode }
          : {}),
        ...(input.returnDiagnostics !== undefined
          ? { return_diagnostics: input.returnDiagnostics }
          : {}),
      },
    },
  )
}

export async function uploadWorkflowPromptMask(
  projectId: string,
  applicationId: string,
  nodeId: string,
  maskBlob: Blob,
): Promise<{ object_key: string; media_type: string; size_bytes: number }> {
  const form = new FormData()
  form.append('mask', maskBlob, 'prompt-mask.png')
  return apiRequest<{ object_key: string; media_type: string; size_bytes: number }>(`/projects/${encodePathPart(projectId)}/workflow-prompt-masks`, {
    method: 'POST',
    query: { application_id: applicationId, node_id: nodeId },
    body: form,
  })
}

/**
 * 主动读取每个 runtime 的现场状态，避免页面继续展示列表接口中的持久化快照。
 * 单个 runtime 刷新失败时保留资源身份，但把状态标为 unknown，调用方不会误判为 running。
 */
export async function refreshWorkflowAppRuntimeStatuses(
  runtimes: WorkflowAppRuntime[],
): Promise<WorkflowRuntimeStatusRefreshResult> {
  const results: Array<{ item: WorkflowAppRuntime; failed: boolean }> = []
  const concurrency = 8
  for (let offset = 0; offset < runtimes.length; offset += concurrency) {
    const batch = await Promise.all(runtimes.slice(offset, offset + concurrency).map(async (runtime) => {
      try {
        return { item: await getWorkflowAppRuntimeHealth(runtime.workflow_runtime_id), failed: false }
      } catch (error) {
        const message = error instanceof Error ? error.message : translate('workflowEditor.appDetail.messages.healthFailed')
        return {
          item: {
            ...runtime,
            observed_state: 'unknown',
            last_error: translate('workflowEditor.appDetail.messages.statusRefreshFailed', { message }),
            health_summary: { status_refresh_failed: true },
          },
          failed: true,
        }
      }
    }))
    results.push(...batch)
  }
  return {
    items: results.map((result) => result.item),
    failedRuntimeIds: results
      .filter((result) => result.failed)
      .map((result) => result.item.workflow_runtime_id),
  }
}

export async function listWorkflowAppRuntimeInstances(workflowRuntimeId: string): Promise<WorkflowAppRuntimeInstance[]> {
  return apiRequest<WorkflowAppRuntimeInstance[]>(`/workflows/app-runtimes/${encodePathPart(workflowRuntimeId)}/instances`)
}

export async function deleteWorkflowAppRuntime(workflowRuntimeId: string): Promise<void> {
  return apiRequest<void>(`/workflows/app-runtimes/${encodePathPart(workflowRuntimeId)}`, { method: 'DELETE', responseType: 'void' })
}

export async function createWorkflowRun(workflowRuntimeId: string, input: WorkflowRuntimeInvokeInput = {}): Promise<WorkflowRun> {
  return apiRequest<WorkflowRun>(`/workflows/app-runtimes/${encodePathPart(workflowRuntimeId)}/runs`, {
    method: 'POST',
    body: {
      input_bindings: input.inputBindings ?? {},
      execution_metadata: input.executionMetadata ?? {},
      timeout_seconds: input.timeoutSeconds ?? null,
    },
  })
}

interface OperationTarget {
  workflow_app_version_id: string
  runtime_generation: number
  worker_instance_id: string | null
}

function operationHeaders(target: OperationTarget) {
  return {
    'X-Amvision-Expected-App-Version': target.workflow_app_version_id,
    'X-Amvision-Expected-Runtime-Generation': String(target.runtime_generation),
    'X-Amvision-Expected-Group-Worker': target.worker_instance_id ?? '',
  }
}

export async function invokeWorkflowAppRuntime(workflowRuntimeId: string, input: WorkflowRuntimeInvokeInput & { target?: OperationTarget } = {}): Promise<WorkflowRun> {
  const headers = input.target && operationHeaders(input.target)
  if (input.fileUploads?.length) {
    const form = new FormData()
    form.append('input_bindings_json', JSON.stringify(input.inputBindings ?? {}))
    form.append('execution_metadata_json', JSON.stringify(input.executionMetadata ?? {}))
    if (input.timeoutSeconds !== null && input.timeoutSeconds !== undefined) {
      form.append('timeout_seconds', String(input.timeoutSeconds))
    }
    for (const upload of input.fileUploads) {
      form.append(upload.bindingId, upload.file, upload.file.name)
    }
    return apiRequest<WorkflowRun>(`/workflows/app-runtimes/${encodePathPart(workflowRuntimeId)}/invoke/upload`, {
      method: 'POST',
      headers,
      query: { response_mode: 'run' },
      body: form,
    })
  }
  return apiRequest<WorkflowRun>(`/workflows/app-runtimes/${encodePathPart(workflowRuntimeId)}/invoke`, {
    method: 'POST',
    headers,
    query: { response_mode: 'run' },
    body: {
      input_bindings: input.inputBindings ?? {},
      execution_metadata: input.executionMetadata ?? {},
      timeout_seconds: input.timeoutSeconds ?? null,
    },
  })
}

/** 操作入口独占一个 SDK 序号流，拒绝重复序号时不自动重发。 */
let eventSequence = 0
export function sendWorkflowWidgetEvent(
  runtime: string, target: OperationTarget, entry: string, value: number | boolean | string,
): Promise<WorkflowRun> {
  eventSequence = Math.max(eventSequence + 1, Date.now() * 1000)
  return apiRequest<WorkflowRun>(`/workflows/app-runtimes/${encodePathPart(runtime)}/entries/${encodePathPart(entry)}/events`, {
    method: 'POST',
    headers: operationHeaders(target),
    body: { sequence: eventSequence, value },
  }).catch((error: unknown) => {
    // 客户机时钟回拨或另一工作台已操作，仅校正下一次人工提交的序号。
    const details = error instanceof ApiError ? error.details as { reason?: string; last_sequence?: number } | undefined : undefined
    const last = details?.last_sequence
    if (details?.reason === 'event_sequence_consumed' && typeof last === 'number' && Number.isSafeInteger(last)
      && last < Number.MAX_SAFE_INTEGER) eventSequence = Math.max(eventSequence, last)
    throw error
  })
}

export async function listWorkflowRuns(query: WorkflowRunListQuery): Promise<PaginatedResult<WorkflowRun>> {
  const { payload, headers } = await apiRequestWithHeaders<WorkflowRun[]>('/workflows/runs', {
    query: {
      project_id: query.projectId,
      ...(query.workflowRuntimeId ? { workflow_runtime_id: query.workflowRuntimeId } : {}),
      ...(query.applicationId ? { application_id: query.applicationId } : {}),
      ...(query.workflowAppVersionId ? { workflow_app_version_id: query.workflowAppVersionId } : {}),
      ...(query.state ? { state: query.state } : {}),
      ...(query.search ? { q: query.search } : {}),
      ...(query.startedFrom ? { started_from: query.startedFrom } : {}),
      offset: query.offset ?? 0,
      limit: query.limit ?? 20,
    },
  })
  return { items: payload, pagination: parsePaginationHeaders(headers) }
}

export async function getWorkflowRun(workflowRunId: string, signal?: AbortSignal): Promise<WorkflowRun> {
  return apiRequest<WorkflowRun>(`/workflows/runs/${encodePathPart(workflowRunId)}`, {
    signal,
    query: { response_mode: 'run' },
  })
}

export async function getWorkflowRunEvents(workflowRunId: string, afterSequence?: number, limit?: number): Promise<WorkflowRunEvent[]> {
  return apiRequest<WorkflowRunEvent[]>(`/workflows/runs/${encodePathPart(workflowRunId)}/events`, {
    query: { after_sequence: afterSequence, limit },
  })
}

export async function cancelWorkflowRun(workflowRunId: string): Promise<WorkflowRun> {
  return apiRequest<WorkflowRun>(`/workflows/runs/${encodePathPart(workflowRunId)}/cancel`, { method: 'POST' })
}
