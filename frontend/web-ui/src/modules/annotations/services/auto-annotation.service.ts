import { apiRequest } from '@/shared/api/http-client'
import type { AnnotationObject, Draft } from './annotation.service'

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
  device?: string
  backend?: string
  runtime_state: string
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
  mode: 'trial' | 'batch'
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
  apply_mode?: 'review_candidates' | 'auto_write_draft'
  category_mapping: Record<string | number, number | null>
  image_input?: string | null
  text_inputs?: Record<string, string>
  output_binding?: string | null
  category_field?: 'class_name' | 'class_id' | 'prompt_id'
  zero_candidates?: number
  candidate_counts?: {
    total: number
    pending: number
    accepted: number
    rejected: number
    stale: number
  }
  counts: { total: number; succeeded: number; failed: number; unfinished: number; cancelled: number }
}

export interface AnnotationCandidate {
  id: string
  object: AnnotationObject
  model_category_id?: number
  model_label: string
  score: number | null
  score_kind: 'confidence' | 'probability' | null
  state: 'pending' | 'accepted' | 'rejected' | 'stale'
}

export type AutoAnnotationSampleSort = 'ordinal' | 'lowest_confidence' | 'most_candidates'

export interface AutoAnnotationClassMetric {
  category_id: number
  category_name: string
  color: string
  gt_count: number
  pred_count: number
  tp: number
  fp: number
  fn: number
  precision: number | null
  recall: number | null
  f1: number | null
  mean_iou: number | null
}

export interface AutoAnnotationReferenceMetrics {
  available: boolean
  reason: string | null
  reference_sample_count: number
  total_run_samples: number
  task_type: string
  geometry_mode: string
  iou_threshold: number
  gt_count: number
  pred_count: number
  tp: number
  fp: number
  fn: number
  precision: number | null
  recall: number | null
  f1: number | null
  mean_iou: number | null
  per_class: AutoAnnotationClassMetric[]
}

export interface AutoAnnotationSample {
  sample_id: string
  file_name: string
  ordinal?: number
  width: number
  height: number
  draft: Draft
  revision: number
  input_revision?: number
  state: string
  attempts: number
  error: string | null
  error_code?: string | null
  elapsed_ms: number | null
  candidates: AnnotationCandidate[]
  min_score?: number | null
  reused_from?: string | null
}

export interface StartDeploymentAutoAnnotation {
  source_kind?: 'deployment'
  request_id: string
  deployment_instance_id: string
  source_revision: string
  mode: 'trial' | 'batch'
  sample_ids: string[]
  unannotated_only: boolean
  category_mapping: Record<number, number | null>
  score_threshold: number
  apply_mode?: 'review_candidates' | 'auto_write_draft'
  expected_rules_revision: number
  trial_run_id: string | null
}

export interface StartWorkflowAutoAnnotation {
  source_kind: 'workflow-app'
  request_id: string
  workflow_runtime_id: string
  source_revision: string
  mode: 'trial' | 'batch'
  sample_ids: string[]
  unannotated_only: boolean
  image_input: string
  text_inputs: Record<string, string>
  output_binding: string
  category_field: 'class_name' | 'class_id' | 'prompt_id'
  category_mapping: Record<string, number | null>
  score_threshold: number | null
  apply_mode?: 'review_candidates' | 'auto_write_draft'
  expected_rules_revision: number
  trial_run_id: string | null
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

export interface AutoAnnotationApplication {
  id: string
  job_id: string
  run_id: string
  sample_id: string
  file_name: string
  mode: 'manual_accept' | 'auto_write' | 'undo'
  candidate_ids: string[]
  object_ids: string[]
  before_revision: number
  after_revision: number
  reverted_by_application_id: string | null
  actor: string
  created_at: string
}

export interface AutoAnnotationCompareSide {
  state: string
  elapsed_ms: number | null
  error: string | null
  candidates: AnnotationCandidate[]
}

export interface AutoAnnotationCompareSample {
  sample_id: string
  file_name: string
  ordinal?: number
  width: number
  height: number
  left: AutoAnnotationCompareSide
  right: AutoAnnotationCompareSide
}

export interface AutoAnnotationCompareResponse {
  left_run: AutoAnnotationRun
  right_run: AutoAnnotationRun
  left_metrics?: AutoAnnotationReferenceMetrics
  right_metrics?: AutoAnnotationReferenceMetrics
  items: AutoAnnotationCompareSample[]
  total: number
  offset: number
  limit: number
}

export type StartAutoAnnotation = StartDeploymentAutoAnnotation | StartWorkflowAutoAnnotation

export interface BulkDecideRequest {
  request_id?: string
  action: 'accept' | 'reject'
  sample_ids?: string[]
  category_id?: number | null
  min_score?: number | null
}

export interface BulkDecideItem {
  sample_id: string
  file_name: string
  status: 'succeeded' | 'conflict' | 'failed' | 'skipped'
  candidate_count: number
  error: string | null
}

export interface BulkDecideResponse {
  action: 'accept' | 'reject'
  processed_samples: number
  succeeded_samples: number
  conflicted_samples: number
  failed_samples: number
  skipped_samples: number
  applied_candidates: number
  items: BulkDecideItem[]
}

const runs = (job: string) => `${jobPath(job)}/auto-label-runs`
const runPath = (job: string, run: string) => `${runs(job)}/${encodeURIComponent(run)}`

export const listSources = (job: string, offset = 0) =>
  apiRequest<{ items: AutoAnnotationSource[] }>(`${jobPath(job)}/auto-label-sources`, { query: { offset, limit: 20 } })
export const listWorkflowSources = (job: string, offset = 0) =>
  apiRequest<{ items: WorkflowAutoAnnotationSource[] }>(`${jobPath(job)}/auto-label-workflow-sources`, { query: { offset, limit: 20 } })
export const listRuns = (job: string, offset = 0) =>
  apiRequest<{ items: AutoAnnotationRun[] }>(runs(job), { query: { offset, limit: 20 } })
export const getRun = (job: string, run: string) =>
  apiRequest<AutoAnnotationRun>(runPath(job, run))
export const getRunMetrics = (job: string, run: string, iouThreshold = 0.5) =>
  apiRequest<AutoAnnotationReferenceMetrics>(`${runPath(job, run)}/metrics`, {
    query: iouThreshold !== 0.5 ? { iou_threshold: iouThreshold } : {},
  })
export const startRun = (job: string, body: StartAutoAnnotation) =>
  apiRequest<AutoAnnotationRun>(runs(job), { method: 'POST', body })
export const runSamples = (
  job: string,
  run: string,
  offset = 0,
  limit = 20,
  filter = '',
  sort: AutoAnnotationSampleSort = 'ordinal',
) =>
  apiRequest<{ items: AutoAnnotationSample[]; total: number }>(`${runPath(job, run)}/samples`, {
    query: {
      offset,
      limit,
      ...(filter ? { filter } : {}),
      ...(sort !== 'ordinal' ? { sort } : {}),
    },
  })
export const cancelRun = (job: string, run: string) =>
  apiRequest<AutoAnnotationRun>(`${runPath(job, run)}/cancel`, { method: 'POST' })
export const retryRun = (job: string, run: string, scope: 'failed' | 'unfinished', requestId = crypto.randomUUID()) =>
  apiRequest<AutoAnnotationRun>(`${runPath(job, run)}/retry`, { method: 'POST', body: { request_id: requestId, scope } })
export const decideCandidates = (job: string, run: string, sample: AutoAnnotationSample, candidateIds: string[], action: 'accept' | 'reject') =>
  apiRequest<{ revision: number; state: string }>(`${runPath(job, run)}/samples/${encodeURIComponent(sample.sample_id)}/decision`, {
    method: 'POST', body: {
      request_id: crypto.randomUUID(), expected_revision: sample.revision, candidate_ids: candidateIds, action,
    },
  })
export const bulkDecideCandidates = (job: string, run: string, body: BulkDecideRequest) =>
  apiRequest<BulkDecideResponse>(`${runPath(job, run)}/bulk-decision`, {
    method: 'POST',
    body: {
      request_id: body.request_id ?? crypto.randomUUID(),
      action: body.action,
      sample_ids: body.sample_ids ?? [],
      category_id: body.category_id ?? null,
      min_score: body.min_score ?? null,
    },
  })

export const listApplications = (job: string, run: string, offset = 0, limit = 40) =>
  apiRequest<{ items: AutoAnnotationApplication[]; total: number }>(`${runPath(job, run)}/applications`, {
    query: { offset, limit },
  })

export const undoApplication = (job: string, run: string, applicationId: string, requestId = crypto.randomUUID()) =>
  apiRequest<{ undo_application_id: string; reverted_application_id: string; removed_objects: number }>(
    `${runPath(job, run)}/applications/${encodeURIComponent(applicationId)}/undo`,
    { method: 'POST', body: { request_id: requestId } },
  )

export const compareRuns = (
  job: string,
  runId: string,
  otherRunId: string,
  offset = 0,
  limit = 20,
  iouThreshold = 0.5,
) =>
  apiRequest<AutoAnnotationCompareResponse>(`${runPath(job, runId)}/compare/${encodeURIComponent(otherRunId)}`, {
    query: {
      offset,
      limit,
      ...(iouThreshold !== 0.5 ? { iou_threshold: iouThreshold } : {}),
    },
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

export interface SampleCandidateGroup {
  run_id: string
  mode: 'trial' | 'batch'
  source_kind: 'deployment' | 'workflow-app'
  source_name: string
  created_at: string
  stale: boolean
  pending_count: number
  candidates: AnnotationCandidate[]
}

export interface SampleCandidatesResponse {
  sample_id: string
  sample_revision: number
  rules_revision: number
  groups: SampleCandidateGroup[]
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
  request_id?: string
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
  candidate_count: number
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

export const listSampleCandidates = (job: string, sampleId: string, signal?: AbortSignal) =>
  apiRequest<SampleCandidatesResponse>(`${samplePath(job, sampleId)}/candidates`, {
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
  apiRequest<AutoAnnotationRun>(`${samplePath(job, sampleId)}/quick-predict`, {
    method: 'POST',
    body: {
      ...body,
      request_id: body.request_id ?? crypto.randomUUID(),
    },
  })
