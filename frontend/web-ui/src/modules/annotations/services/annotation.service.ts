import { apiRequest } from '@/shared/api/http-client'
import { maskEditBlob } from './semantic-mask'

export type AnnotationType = 'detection' | 'classification' | 'segmentation' | 'semantic-segmentation' | 'obb' | 'pose' | 'anomaly'
export interface Category { id: number; name: string; color: string; shortcut?: string; description: string; enabled: boolean }
export interface Rules { categories: Category[]; keypoint_names: string[]; skeleton: [number, number][]; instructions: string; anomaly_region_required?: boolean }
export interface AnnotationObject { id: string; category_id: number; bbox: [number, number, number, number] | null; polygons: number[][]; holes?: number[][]; rle: { size: [number, number]; counts: number[] } | null; keypoints: [number, number, number][]; rotation: number }
export interface SemanticMask { encoding: 'uint16le-gzip-v1'; sha256: string; width: number; height: number; category_ids: number[]; valid_pixels: number }
export interface Draft { objects: AnnotationObject[]; disposition: 'normal' | 'negative' | 'skipped'; reason: string; is_anomalous: boolean | null; semantic_mask?: SemanticMask; semantic_mask_edit?: string }
export interface AnnotationJob { id: string; project_id: string; name: string; task_type: AnnotationType; state: string; revision: number; rules_revision: number; rules: Rules; source: { kind: string; dataset_version_id?: string; dataset_id?: string; version_number?: number }; approved_negative_count?: number; counts: Record<string, number>; updated_at: string; preparation?: { task_id: string; state: string; error: string | null; progress: { percent?: number } } }
export interface AnnotationSample { id: string; ordinal: number; file_name: string; width: number; height: number; image_digest: string; revision: number; status: string; draft: Draft; review: { reason?: string; actor?: string } }
export interface VersionStatistics { sample_count: number; object_count: number; counts: Record<string, number> }
export interface PublicationReference {
  dataset_id: string; dataset_version_id: string; dataset_name: string | null; version_number: number | null
  created_at: string; created_by: string
}
export interface AnnotationVersion {
  id: string; number: number; description: string; created_by: string; created_at: string; digest: string
  summary: VersionStatistics | null; latest_publication?: PublicationReference | null
}
export interface VersionSample {
  id: string; file_name: string; status: string; revision: number; object_count: number
  disposition: Draft['disposition']; reason: string; is_anomalous: boolean | null; review: { actor?: string; reason?: string; at?: string }
}
export interface AnnotationVersionDetail extends AnnotationVersion {
  total: number; offset: number; limit: number
  snapshot: { revision: number; rules_revision: number; rules: Rules; samples: VersionSample[] }
}
export interface Page<T> { items: T[]; total: number; offset: number; limit: number }
export interface ImageBatch {
  id: string; project_id: string; file_name: string; size_bytes: number; sha256: string
  state: 'uploaded' | 'validated'; sample_count: number | null; created_at: string; created_by: string
}
export const listImageBatches = (project: string, offset: number, signal?: AbortSignal) =>
  apiRequest<Page<ImageBatch>>('/annotations/image-batches', { query: { project_id: project, offset, limit: 20 }, signal })
const base = '/annotations/jobs'
export interface AnnotationCapabilities {
  task_types: AnnotationType[]
  auto_annotation: boolean
  workflow_annotation: boolean
  deployment_auto_annotation_types?: AnnotationType[]
  workflow_auto_annotation_types?: AnnotationType[]
  interactive_assist?: boolean
  interactive_assist_types?: AnnotationType[]
}

export const getAnnotationCapabilities = (signal?: AbortSignal) =>
  apiRequest<AnnotationCapabilities>('/annotations/capabilities', { signal })
export const jobPath = (id: string) => `${base}/${encodeURIComponent(id)}`
export const samplePath = (job: string, sample: string) => `${jobPath(job)}/samples/${encodeURIComponent(sample)}`
export const listJobs = (project: string, q = '', offset = 0, state?: string, taskType?: string, limit = 20) =>
  apiRequest<Page<AnnotationJob>>(base, { query: { project_id: project, q, offset, limit, state, task_type: taskType } })
export const getJob = (id: string) => apiRequest<AnnotationJob>(jobPath(id))
export const updateJob = (id: string, expectedRevision: number, name: string) =>
  apiRequest<AnnotationJob>(jobPath(id), { method: 'PATCH', body: { expected_revision: expectedRevision, name } })
export const deleteJob = (id: string) =>
  apiRequest<{ deleted: boolean; job_id: string }>(jobPath(id), { method: 'DELETE' })
export const createJob = (body: object) => apiRequest<{ job_id: string; task_id: string }>(base, { method: 'POST', body })
export const listSamples = (
  job: string,
  status = '',
  offset = 0,
  options?: { q?: string; sort?: 'ordinal_asc' | 'ordinal_desc' | 'name_asc' | 'name_desc' | 'status'; limit?: number },
) => apiRequest<Page<AnnotationSample>>(`${jobPath(job)}/samples`, {
  query: { status, offset, limit: options?.limit ?? 40, q: options?.q || undefined, sort: options?.sort || undefined },
})
export const getSample = (job: string, sample: string) => apiRequest<AnnotationSample>(samplePath(job, sample))
export const getImage = (job: string, sample: string, signal?: AbortSignal) => apiRequest<Blob>(`${samplePath(job, sample)}/image`, { responseType: 'blob', signal })
export const getSemanticMask = (job: string, sample: string, digest: string, signal?: AbortSignal) =>
  apiRequest<Blob>(`${samplePath(job, sample)}/semantic-mask`, { responseType: 'blob', query: { sha256: digest }, signal })
export function saveDraft(job: string, sample: string, revision: number, rulesRevision: number, draft: Draft) {
  if (draft.semantic_mask_edit) {
    return apiRequest<AnnotationSample>(`${samplePath(job, sample)}/semantic-mask`, {
      method: 'PUT', headers: { 'Content-Type': 'application/gzip' }, body: maskEditBlob(draft.semantic_mask_edit),
      query: { expected_revision: revision, expected_rules_revision: rulesRevision, disposition: draft.disposition, reason: draft.reason },
    })
  }
  return apiRequest<AnnotationSample>(`${samplePath(job, sample)}/draft`, { method: 'PUT', body: { expected_revision: revision, expected_rules_revision: rulesRevision, draft } })
}
export const reviewSample = (job: string, sample: string, revision: number, rulesRevision: number, action: 'submit' | 'approve' | 'return', reason = '') => apiRequest<AnnotationSample>(`${samplePath(job, sample)}/review`, { method: 'POST', body: { expected_revision: revision, expected_rules_revision: rulesRevision, action, reason } })
export const listVersions = (job: string, query?: { q?: string; offset?: number; limit?: number }, signal?: AbortSignal) =>
  apiRequest<Page<AnnotationVersion>>(`${jobPath(job)}/versions`, { query, signal })
export const getVersion = (job: string, version: string, offset: number, limit: number, signal?: AbortSignal) =>
  apiRequest<AnnotationVersionDetail>(`${jobPath(job)}/versions/${encodeURIComponent(version)}`, { query: { offset, limit }, signal })
export const saveVersion = (job: string, revision: number, description: string, requestId = crypto.randomUUID()) => apiRequest<{ task_id: string }>(`${jobPath(job)}/versions`, { method: 'POST', body: { request_id: requestId, expected_revision: revision, description } })
export const restoreVersion = (job: string, version: string, revision: number, requestId = crypto.randomUUID()) => apiRequest<{ task_id: string }>(`${jobPath(job)}/versions/${encodeURIComponent(version)}/restore`, { method: 'POST', body: { request_id: requestId, expected_revision: revision } })
export const listRecords = (job: string) => apiRequest<{ items: { id: string; action: string; actor: string; created_at: string; payload: Record<string, unknown> }[] }>(`${jobPath(job)}/records`)
export const publishVersion = (job: string, version: string, revision: number, dataset: string, mode: string, ratio: number, requestId = crypto.randomUUID()) => apiRequest<{ task_id: string }>(`${jobPath(job)}/versions/${encodeURIComponent(version)}/publish`, { method: 'POST', body: { request_id: requestId, expected_revision: revision, dataset_id: dataset, mode, train_ratio: ratio } })
export const updateRules = (job: string, revision: number, rules: Rules, confirm = false, preview = false, requestId = crypto.randomUUID()) => apiRequest<AnnotationJob & { affected_samples?: number }>(`${jobPath(job)}/rules`, { method: 'POST', query: { preview }, body: { request_id: requestId, expected_revision: revision, rules, confirm_invalidation: confirm } })
export const retryPreparation = (job: string, revision: number) => apiRequest<{ task_id: string }>(`${jobPath(job)}/prepare`, { method: 'POST', body: { request_id: crypto.randomUUID(), expected_revision: revision } })
export const cancelOperation = (job: string, task: string) => apiRequest(`${jobPath(job)}/operations/${encodeURIComponent(task)}/cancel`, { method: 'POST' })
export interface PublicationSummary {
  sample_count: number
  approved_count: number
  inherited_count: number
  object_count: number
  negative_count: number
  splits: Record<string, number>
  content_digest: string
  diff_summary?: { added: number; modified: number; deleted: number }
  checks?: { categories_valid: boolean; geometry_valid: boolean; media_readable: boolean }
  next_version_number?: number
}
export const previewPublication = (job: string, version: string, revision: number, dataset: string, mode: string, ratio: number) => apiRequest<PublicationSummary>(`${jobPath(job)}/versions/${encodeURIComponent(version)}/publish`, { method: 'POST', query: { preview: true }, body: { request_id: crypto.randomUUID(), expected_revision: revision, dataset_id: dataset, mode, train_ratio: ratio } })
export const preparePublicationPreview = (job: string, version: string, revision: number, dataset: string, mode: string, ratio: number, signal: AbortSignal) =>
  apiRequest<{task_id:string}>(`${jobPath(job)}/versions/${encodeURIComponent(version)}/publish`, {
    method:'POST', query:{preview:true,background:true}, signal,
    body:{request_id:crypto.randomUUID(),expected_revision:revision,dataset_id:dataset,mode,train_ratio:ratio},
  })
export const getPublicationPreview = (job:string,task:string,signal:AbortSignal) =>
  apiRequest<{state:string; result:PublicationSummary; error:string|null}>(`${jobPath(job)}/operations/${encodeURIComponent(task)}`,{signal})
export const listPublications = (job: string, version: string, signal?: AbortSignal) =>
  apiRequest<{ items: (PublicationReference & { summary: PublicationSummary })[] }>(`${jobPath(job)}/versions/${encodeURIComponent(version)}/publications`, { signal })
export interface ComparisonRow { id: string; file_name: string; width: number; height: number; added: AnnotationObject[]; deleted: AnnotationObject[]; modified: { before: AnnotationObject; after: AnnotationObject }[]; review_changed: boolean; disposition_changed: boolean; mask_changed?: boolean; image_label_changed?: boolean; before: AnnotationSample | null; after: AnnotationSample | null }
export interface VersionComparison extends Page<ComparisonRow> { task_type?: AnnotationType; summary: { added?: number; deleted?: number; modified?: number; changed_samples?: number }; rules_changed: boolean; rules: { before: Rules; after: Rules } }
export const compareVersions = (job: string, before: string, after: string, q = '', changedOnly = true, offset = 0) => apiRequest<VersionComparison>(`${jobPath(job)}/versions/${encodeURIComponent(before)}/compare/${encodeURIComponent(after)}`, { query: { q, changed_only: changedOnly, offset, limit: 40 } })
export interface BatchReviewRequest { request_id: string; expected_rules_revision: number; action: 'submit' | 'approve' | 'return'; reason: string; samples: { sample_id: string; expected_revision: number }[] }
export const batchReview = (job: string, body: BatchReviewRequest, preview = false) => apiRequest<{ eligible: number; total: number; rejected: { sample_id: string; reason: string }[] }>(`${jobPath(job)}/review`, { method: 'POST', query: { preview }, body })
export function uploadImages(project: string, file: File) {
  const body = new FormData(); body.set('file', file)
  return apiRequest<{ image_batch_id: string }>('/annotations/image-batches', { method: 'POST', query: { project_id: project }, body })
}

export interface VideoExtractConfig {
  mode: 'interval_frames' | 'target_fps'
  frame_interval: number
  target_fps: number
  start_sec?: number | null
  end_sec?: number | null
  max_frames: number
  dedup_enabled: boolean
  dedup_threshold: number
  image_format: 'jpg' | 'png'
}

export interface VideoBatchExtractResult {
  image_batch_id: string
  file_name: string
  extracted_frames: number
  skipped_duplicates: number
  scanned_frames: number
  fps: number
  size: number
  sha256: string
}

export interface VideoBatchOperation {
  task_id: string
  state: string
  result: VideoBatchExtractResult | null
  progress: { percent?: number } | null
  error: string | null
}

export function uploadVideoBatch(project: string, file: File, config: VideoExtractConfig) {
  const body = new FormData()
  body.set('file', file)
  body.set('mode', config.mode)
  body.set('frame_interval', String(config.frame_interval))
  body.set('target_fps', String(config.target_fps))
  if (config.start_sec !== null && config.start_sec !== undefined) body.set('start_sec', String(config.start_sec))
  if (config.end_sec !== null && config.end_sec !== undefined) body.set('end_sec', String(config.end_sec))
  body.set('max_frames', String(config.max_frames))
  body.set('dedup_enabled', config.dedup_enabled ? 'true' : 'false')
  body.set('dedup_threshold', String(config.dedup_threshold))
  body.set('image_format', config.image_format)
  return apiRequest<{ task_id: string; state: string }>('/annotations/video-batches', {
    method: 'POST',
    query: { project_id: project },
    body,
  })
}

export const getVideoBatchOperation = (project: string, taskId: string) =>
  apiRequest<VideoBatchOperation>(`/annotations/video-batches/${encodeURIComponent(taskId)}`, {
    query: { project_id: project },
  })

export const cancelVideoBatchOperation = (project: string, taskId: string) =>
  apiRequest<{ task_id: string; state: string }>(`/annotations/video-batches/${encodeURIComponent(taskId)}/cancel`, {
    method: 'POST',
    query: { project_id: project },
  })

export interface AnnotationHandoffItem {
  handoff_id: string
  version_id: string
  version_number: number
  sample_count: number
  format?: string
  created_at: string
  created_by: string
}

export interface HandoffPreviewRow {
  sample_id: string
  file_name: string
  base_revision: number
  current_revision?: number
  state: 'ready' | 'unchanged' | 'conflict' | 'invalid' | 'missing'
  reason?: string
  added?: number
  removed?: number
  modified?: number
  changed_pixels?: number
  changed_ratio?: number
}

export interface HandoffPreviewResponse {
  preview_id: string
  expected_revision: number
  rows: HandoffPreviewRow[]
}

export interface HandoffApplyResponse {
  applied: number
  job_revision: number
}

export const getOperation = (job: string, task: string) =>
  apiRequest<{ task_id: string; state: string; result: unknown; progress: unknown; error: string | null }>(
    `${jobPath(job)}/operations/${encodeURIComponent(task)}`,
  )

export const listHandoffs = (job: string, offset = 0, limit = 20) =>
  apiRequest<Page<AnnotationHandoffItem>>(`${jobPath(job)}/handoffs`, { query: { offset, limit } })

export const exportHandoff = (
  job: string,
  expectedRevision: number,
  versionId: string,
  sampleIds: string[] = [],
  requestId = crypto.randomUUID(),
) =>
  apiRequest<{ task_id: string }>(`${jobPath(job)}/handoffs`, {
    method: 'POST',
    body: { request_id: requestId, expected_revision: expectedRevision, version_id: versionId, sample_ids: sampleIds },
  })

export const downloadHandoffZip = (job: string, handoffId: string) =>
  apiRequest<Blob>(`${jobPath(job)}/handoffs/${encodeURIComponent(handoffId)}/download`, {
    responseType: 'blob',
  })

export const previewHandoffReturn = (job: string, handoffId: string, file: File) => {
  const body = new FormData()
  body.append('file', file)
  return apiRequest<HandoffPreviewResponse>(
    `${jobPath(job)}/handoffs/${encodeURIComponent(handoffId)}/return-preview`,
    { method: 'POST', body },
  )
}

export const applyHandoffReturn = (
  job: string,
  handoffId: string,
  previewId: string,
  expectedRevision: number,
  sampleIds: string[],
  requestId = crypto.randomUUID(),
) =>
  apiRequest<HandoffApplyResponse>(
    `${jobPath(job)}/handoffs/${encodeURIComponent(handoffId)}/returns/${encodeURIComponent(previewId)}/apply`,
    {
      method: 'POST',
      body: { request_id: requestId, expected_revision: expectedRevision, sample_ids: sampleIds },
    },
  )

export interface QualityCheckRequest {
  iou_threshold?: number
  min_area_px?: number
  min_edge_px?: number
  scope?: 'all' | 'approved' | 'active'
}

export interface QualityCategoryStat {
  category_id: number
  name: string
  color: string
  enabled: boolean
  sample_count: number
  object_count: number
}

export interface QualityCheckIssue {
  severity: 'blocking' | 'warning'
  code: string
  sample_id: string | null
  ordinal: number | null
  file_name: string | null
  object_id: string | null
  category_id: number | null
  message: string
  metrics: Record<string, unknown>
}

export interface QualityCheckReport {
  summary: {
    scope: string
    total_samples: number
    checked_samples: number
    status_counts: Record<string, number>
    disposition_counts: Record<string, number>
    empty_ratio: number
    skipped_ratio: number
    total_objects: number
    blocking_count: number
    warning_count: number
    passed: boolean
  }
  category_distribution: QualityCategoryStat[]
  issues: QualityCheckIssue[]
  total_issues: number
  truncated: boolean
}

export const runQualityCheck = (job: string, body: QualityCheckRequest = {}) =>
  apiRequest<QualityCheckReport>(`${jobPath(job)}/quality-check`, {
    method: 'POST',
    body,
  })

export interface ConvertToSemanticRequest {
  request_id?: string
  name: string
  source_version_id?: string | null
  scope: 'all' | 'approved'
  category_priority: number[]
  expected_revision: number
}

export const convertToSemantic = (job: string, body: ConvertToSemanticRequest) =>
  apiRequest<{ job_id: string; task_id: string }>(`${jobPath(job)}/convert-to-semantic`, {
    method: 'POST',
    body: { request_id: body.request_id ?? crypto.randomUUID(), ...body },
  })
