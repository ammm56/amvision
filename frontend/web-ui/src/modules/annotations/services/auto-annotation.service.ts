import { apiRequest } from '@/shared/api/http-client'
import type { AnnotationObject } from './annotation.service'

const jobPath = (id: string) => `/annotations/jobs/${encodeURIComponent(id)}`
const samplePath = (job: string, sample: string) => `${jobPath(job)}/samples/${encodeURIComponent(sample)}`

export interface WorkflowBindingOption {
  binding_id: string
  label: string
  payload_type_id: string
  required?: boolean
}

export interface WorkflowModelSessionSummary {
  loader_node_id: string
  model_family: string
  model_asset_id: string
  device: string
  precision: string
  quantization_mode?: string | null
  auto_device_selection?: {
    available_vram_gib: number | null
    minimum_vram_gib: number
  }
  state: string
  capabilities?: string[]
}

export function isCpuWorkflowSession(session: WorkflowModelSessionSummary): boolean {
  return String(session.device || '').trim().toLowerCase().startsWith('cpu')
}

export function formatWorkflowModelSessionBadge(session: WorkflowModelSessionSummary): string {
  const family = String(session.model_family || session.loader_node_id || 'model').trim()
  const device = String(session.device || 'unknown').trim()
  const qmode = String(session.quantization_mode || '').trim()
  const precision = String(session.precision || '').trim()
  const mode = qmode.startsWith('nf4') ? qmode : precision
  return mode ? `${family} · ${device} / ${mode}` : `${family} · ${device}`
}

export function formatWorkflowSessionsSummary(
  sessions: WorkflowModelSessionSummary[] | undefined,
): string {
  if (!sessions?.length) return ''
  return sessions.map(formatWorkflowModelSessionBadge).join(' + ')
}

export interface AutoAnnotationSource {
  kind?: 'deployment' | 'workflow-app'
  deployment_instance_id?: string
  workflow_runtime_id?: string
  application_id?: string
  name: string
  model_version_id?: string
  model_build_id?: string | null
  workflow_app_version_id?: string | null
  display_version?: string | null
  revision_id?: string | null
  generation?: number
  labels?: string[]
  image_inputs?: WorkflowBindingOption[]
  text_inputs?: WorkflowBindingOption[]
  outputs?: WorkflowBindingOption[]
  revision: string
  ready: boolean
  sync_ready?: boolean
  async_ready?: boolean
  available_modes?: ('sync' | 'async')[]
  device?: string
  backend?: string
  runtime_state: string
  task_type?: string
  decision_threshold?: number | null
  pixel_threshold?: number | null
  model_sessions?: WorkflowModelSessionSummary[]
}

export interface WorkflowAutoAnnotationSource {
  kind: 'workflow-app'
  workflow_runtime_id: string
  application_id: string
  name: string
  workflow_app_version_id: string | null
  display_version: string | null
  revision_id: string | null
  generation: number
  runtime_state: string
  model_sessions?: WorkflowModelSessionSummary[]
  image_inputs: WorkflowBindingOption[]
  text_inputs: WorkflowBindingOption[]
  outputs: WorkflowBindingOption[]
  ready: boolean
  revision: string
}

export interface AutoAnnotationRun {
  id: string
  job_id?: string
  task_id: string
  parent_id?: string | null
  state: string
  stage?: string
  percent?: number
  source: AutoAnnotationSource
  config_digest?: string
  created_at: string
  created_by?: string
  error: string | null
  score_threshold: number | null
  write_strategy?: 'unannotated_only' | 'overwrite'
  category_mapping: Record<string | number, number | null>
  image_input?: string | null
  text_inputs?: Record<string, string>
  output_binding?: string | null
  category_field?: 'class_name' | 'class_id' | 'prompt_id'
  zero_candidates?: number
  applied_samples?: number
  applied_objects?: number
  reverted?: boolean
  counts: { total: number; succeeded: number; failed: number; unfinished: number; cancelled: number }
}

export interface StartDeploymentAutoAnnotation {
  source_kind?: 'deployment'
  request_id?: string
  deployment_instance_id: string
  source_revision: string
  sample_ids: string[]
  write_strategy: 'unannotated_only' | 'overwrite'
  category_mapping: Record<number, number | null>
  score_threshold: number
  expected_rules_revision: number
}

export interface StartWorkflowAutoAnnotation {
  source_kind: 'workflow-app'
  request_id?: string
  workflow_runtime_id: string
  source_revision: string
  sample_ids: string[]
  write_strategy: 'unannotated_only' | 'overwrite'
  image_input: string
  text_inputs: Record<string, string>
  output_binding: string
  category_field: 'class_name' | 'class_id' | 'prompt_id'
  category_mapping: Record<string, number | null>
  score_threshold: number | null
  expected_rules_revision: number
}

export type StartAutoAnnotation = StartDeploymentAutoAnnotation | StartWorkflowAutoAnnotation

export interface AutoAnnotationPreviewRequest {
  source_kind: 'deployment' | 'workflow-app'
  deployment_instance_id?: string
  workflow_runtime_id?: string
  source_revision: string
  expected_rules_revision: number
  sample_ids?: string[]
  category_mapping: Record<string | number, number | null>
  score_threshold: number | null
  image_input?: string
  text_inputs?: Record<string, string>
  output_binding?: string
  category_field?: 'class_name' | 'class_id' | 'prompt_id'
}

export interface AutoAnnotationPreviewItem {
  draft_revision?: number
  sample_id: string
  file_name: string
  width: number
  height: number
  objects: AnnotationObject[]
  scores: (number | null)[]
  elapsed_ms: number
  error: string | null
  is_anomalous?: boolean | null
  verdict?: 'normal' | 'anomaly' | null
  anomaly_score?: number | null
  decision_threshold?: number | null
}

export interface AutoAnnotationPreviewResponse {
  rules_revision?: number
  source_revision?: string
  sample_count: number
  items: AutoAnnotationPreviewItem[]
  warnings: string[]
}

export interface UndoAutoAnnotationRunResponse {
  run_id: string
  reverted_samples: number
  skipped_modified_samples: number
  total_applications: number
}

export interface AutoAnnotationTemplate {
  id: string
  project_id: string
  task_type: string
  name: string
  source_kind: 'deployment' | 'workflow-app'
  config: Record<string, unknown>
  created_by: string
  created_at: string
  updated_at: string
}

const runs = (job: string) => `${jobPath(job)}/auto-label-runs`
const runPath = (job: string, run: string) => `${runs(job)}/${encodeURIComponent(run)}`

export const listSources = (job: string, offset = 0) =>
  apiRequest<{ items: AutoAnnotationSource[] }>(`${jobPath(job)}/auto-label-sources`, {
    query: { offset, limit: 20 },
  })

export const listWorkflowSources = (job: string, offset = 0) =>
  apiRequest<{ items: WorkflowAutoAnnotationSource[] }>(`${jobPath(job)}/auto-label-workflow-sources`, {
    query: { offset, limit: 100 },
  })

export const listTextLocalizationSources = (job: string) =>
  apiRequest<{ items: WorkflowAutoAnnotationSource[] }>(`${jobPath(job)}/auto-label-workflow-sources`, {
    query: { text_localization: true },
  })

export const listRuns = (job: string, offset = 0) =>
  apiRequest<{ items: AutoAnnotationRun[] }>(runs(job), { query: { offset, limit: 20 } })

export const getRun = (job: string, run: string) =>
  apiRequest<AutoAnnotationRun>(runPath(job, run))

export const previewAutoLabel = (
  job: string,
  body: AutoAnnotationPreviewRequest,
  signal?: AbortSignal,
) =>
  apiRequest<AutoAnnotationPreviewResponse>(`${jobPath(job)}/auto-label/preview`, {
    method: 'POST',
    body,
    signal,
  })

export const startRun = (job: string, body: StartAutoAnnotation) =>
  apiRequest<AutoAnnotationRun>(runs(job), {
    method: 'POST',
    body: {
      ...body,
      request_id: body.request_id ?? crypto.randomUUID(),
    },
  })

export const cancelRun = (job: string, run: string) =>
  apiRequest<AutoAnnotationRun>(`${runPath(job, run)}/cancel`, { method: 'POST' })

export const retryRun = (job: string, run: string, scope: 'failed' | 'unfinished', requestId = crypto.randomUUID()) =>
  apiRequest<AutoAnnotationRun>(`${runPath(job, run)}/retry`, { method: 'POST', body: { request_id: requestId, scope } })

export const undoAutoLabelRun = (job: string, run: string, requestId = crypto.randomUUID()) =>
  apiRequest<UndoAutoAnnotationRunResponse>(`${runPath(job, run)}/undo`, {
    method: 'POST',
    body: { request_id: requestId },
  })

export const listTemplates = (projectId: string, taskType?: string) =>
  apiRequest<{ items: AutoAnnotationTemplate[]; total: number }>('/annotations/templates', {
    query: { project_id: projectId, ...(taskType ? { task_type: taskType } : {}) },
  })

export const createTemplate = (body: {
  project_id: string
  task_type: string
  name: string
  source_kind: 'deployment' | 'workflow-app'
  config: Record<string, unknown>
}) => apiRequest<AutoAnnotationTemplate>('/annotations/templates', { method: 'POST', body })

export const deleteTemplate = (templateId: string) =>
  apiRequest<{ deleted: boolean; template_id: string }>(`/annotations/templates/${encodeURIComponent(templateId)}`, {
    method: 'DELETE',
  })

export interface AssistWorkflowSource {
  kind: 'workflow-app'
  workflow_runtime_id: string
  application_id: string
  name: string
  workflow_app_version_id: string | null
  display_version: string | null
  revision_id: string | null
  generation: number
  worker_epoch: string | null
  runtime_state: string
  model_sessions?: WorkflowModelSessionSummary[]
  image_inputs: WorkflowBindingOption[]
  prompt_inputs: WorkflowBindingOption[]
  text_inputs: WorkflowBindingOption[]
  outputs: WorkflowBindingOption[]
  ready: boolean
  revision: string
}

export interface InteractivePromptPoint {
  x: number
  y: number
  label: 'positive' | 'negative'
}

export interface InteractiveAssistPredictRequest {
  workflow_runtime_id: string
  expected_source_revision: string
  expected_worker_epoch: string | null
  expected_draft_revision: number
  expected_rules_revision: number
  image_input: string
  prompt_input: string
  output_binding: string
  category_id: number
  prompt_kind: 'point' | 'box' | 'polygon' | 'mask'
  points?: InteractivePromptPoint[]
  bbox_xyxy?: [number, number, number, number]
  polygon_xy?: [number, number][]
  mask_base64?: string
  text_inputs?: Record<string, string>
}

export interface InteractiveAssistPredictResponse {
  sample_id: string
  draft_revision: number
  rules_revision: number
  source_revision: string
  worker_epoch: string | null
  elapsed_ms: number
  objects: AnnotationObject[]
  scores: (number | null)[]
  warnings: string[]
}

export interface SampleQuickPredictRequest {
  source_kind: 'deployment' | 'workflow-app'
  deployment_instance_id?: string
  workflow_runtime_id?: string
  source_revision: string
  expected_draft_revision: number
  expected_rules_revision: number
  category_mapping: Record<string | number, number | null>
  score_threshold: number | null
  image_input?: string
  text_inputs?: Record<string, string>
  output_binding?: string
  category_field?: 'class_name' | 'class_id' | 'prompt_id'
}

export interface SampleQuickPredictResponse {
  sample_id: string
  draft_revision: number
  rules_revision: number
  objects: AnnotationObject[]
  scores: (number | null)[]
  elapsed_ms: number
  warnings: string[]
  is_anomalous?: boolean | null
  verdict?: 'normal' | 'anomaly' | null
  anomaly_score?: number | null
  decision_threshold?: number | null
}

export interface PropagationWorkflowSource {
  kind: 'workflow-app'
  workflow_runtime_id: string
  application_id: string
  name: string
  workflow_app_version_id: string | null
  display_version: string | null
  revision_id: string | null
  generation: number
  worker_epoch: string | null
  runtime_state: string
  model_sessions?: WorkflowModelSessionSummary[]
  frame_inputs: { binding_id: string; label: string; payload_type_id: string; required: boolean }[]
  prompt_inputs: { binding_id: string; label: string; payload_type_id: string; required: boolean }[]
  outputs: { binding_id: string; label: string; payload_type_id: string }[]
  ready: boolean
  revision: string
}

export interface VideoPropagateRequest {
  request_id?: string
  workflow_runtime_id: string
  expected_source_revision: string
  expected_worker_epoch?: string | null
  expected_rules_revision: number
  frame_input: string
  prompt_input: string
  output_binding: string
  direction: 'forward' | 'backward'
  window_size: number
  object_ids?: string[]
  score_threshold?: number | null
}

export interface VideoPropagateResponse {
  run_id: string
  task_id: string
  keyframe_sample_id: string
  direction: 'forward' | 'backward'
  window_size: number
  propagated_frames: number
  applied_frames: number
  object_count: number
  elapsed_ms: number
  warnings: string[]
  run: AutoAnnotationRun
}

export const listAssistSources = (job: string, offset = 0, signal?: AbortSignal) =>
  apiRequest<{ items: AssistWorkflowSource[] }>(`${jobPath(job)}/assist-sources`, {
    query: { offset, limit: 20 },
    signal,
  })

export const listPropagationSources = (job: string, offset = 0, signal?: AbortSignal) =>
  apiRequest<{ items: PropagationWorkflowSource[] }>(`${jobPath(job)}/propagation-sources`, {
    query: { offset, limit: 20 },
    signal,
  })

export const predictInteractiveAssist = (
  job: string,
  sampleId: string,
  body: InteractiveAssistPredictRequest,
  signal?: AbortSignal,
) =>
  apiRequest<InteractiveAssistPredictResponse>(`${samplePath(job, sampleId)}/assist/predict`, {
    method: 'POST',
    body,
    signal,
  })

export const propagateKeyframe = (
  job: string,
  sampleId: string,
  body: VideoPropagateRequest,
) =>
  apiRequest<VideoPropagateResponse>(`${samplePath(job, sampleId)}/propagate`, {
    method: 'POST',
    body: {
      ...body,
      request_id: body.request_id ?? crypto.randomUUID(),
    },
  })

export const quickPredictSample = (job: string, sampleId: string, body: SampleQuickPredictRequest) =>
  apiRequest<SampleQuickPredictResponse>(`${samplePath(job, sampleId)}/quick-predict`, {
    method: 'POST',
    body,
  })
