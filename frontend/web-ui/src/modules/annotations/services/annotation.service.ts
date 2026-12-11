import { apiRequest } from '@/shared/api/http-client'
import { maskEditBlob } from './semantic-mask'

export type AnnotationType =
  | 'detection'
  | 'classification'
  | 'segmentation'
  | 'semantic-segmentation'
  | 'obb'
  | 'pose'
  | 'anomaly'

export type AnnotationSampleStatus = 'unannotated' | 'annotated' | 'skipped'
export type AnnotationSourceKind = 'none' | 'manual' | 'interactive' | 'auto'

export interface Category {
  id: number
  name: string
  color: string
  shortcut?: string
  description: string
  enabled: boolean
}

export interface Rules {
  categories: Category[]
  keypoint_names: string[]
  skeleton: [number, number][]
  instructions: string
  anomaly_region_required?: boolean
}

export interface AnnotationObject {
  id: string
  category_id: number
  bbox: [number, number, number, number] | null
  polygons: number[][]
  holes?: number[][]
  rle: { size: [number, number]; counts: number[] } | null
  keypoints: [number, number, number][]
  rotation: number
}

export interface SemanticMask {
  encoding: 'uint16le-gzip-v1'
  sha256: string
  width: number
  height: number
  category_ids: number[]
  valid_pixels: number
}

export interface Draft {
  objects: AnnotationObject[]
  disposition: 'normal' | 'negative' | 'skipped'
  reason: string
  is_anomalous: boolean | null
  semantic_mask?: SemanticMask
  semantic_mask_edit?: string
}

export interface AnnotationJob {
  id: string
  project_id: string
  name: string
  task_type: AnnotationType
  state: string
  revision: number
  rules_revision: number
  rules: Rules
  source: { kind: string; dataset_version_id?: string; dataset_id?: string; version_number?: number; source_job_name?: string; video_file_name?: string }
  annotated_negative_count?: number
  counts: Record<string, number>
  updated_at: string
  preparation?: { task_id: string; state: string; error: string | null; progress: { percent?: number } }
}

export interface AnnotationSample {
  id: string
  ordinal: number
  file_name: string
  width: number
  height: number
  image_digest: string
  revision: number
  status: AnnotationSampleStatus | string
  annotation_source: AnnotationSourceKind
  source?: { batch_file_name?: string; video_file_name?: string }
  draft: Draft
}

export interface VersionStatistics {
  sample_count: number
  object_count: number
  counts: Record<string, number>
}

export interface PublicationReference {
  dataset_id: string
  dataset_version_id: string
  dataset_name: string | null
  version_number: number | null
  created_at: string
  created_by: string
}

export interface AnnotationVersion {
  id: string
  number: number
  description: string
  created_by: string
  created_at: string
  digest: string
  summary: VersionStatistics | null
  latest_publication?: PublicationReference | null
}

export interface VersionSample {
  id: string
  file_name: string
  status: string
  annotation_source?: AnnotationSourceKind
  revision: number
  object_count: number
  disposition: Draft['disposition']
  reason: string
  is_anomalous: boolean | null
}

export interface AnnotationVersionDetail extends AnnotationVersion {
  total: number
  offset: number
  limit: number
  snapshot: { revision: number; rules_revision: number; rules: Rules; samples: VersionSample[] }
}

export interface Page<T> {
  items: T[]
  total: number
  offset: number
  limit: number
}

export interface ImageBatch {
  id: string
  project_id: string
  file_name: string
  size_bytes: number
  sha256: string
  state: 'uploaded' | 'validated'
  sample_count: number | null
  created_at: string
  created_by: string
}

export interface WorkflowPreset {
  preset_id: string
  name: string
  description: string
  mode: 'interactive' | 'auto' | string
  task_types: AnnotationType[]
  application_id: string
  template_id: string
  template_version: string
  imported: boolean
  published: boolean
  runtime_ready: boolean
  workflow_runtime_id: string | null
}

export interface ImportWorkflowPresetResponse {
  preset_id: string
  name: string
  application_id: string
  template_id: string
  template_version: string
  imported: boolean
  already_existed: boolean
  published?: boolean
  workflow_app_version_id?: string | null
  display_version?: string | null
}

export interface AnnotationCapabilities {
  task_types: AnnotationType[]
  auto_annotation: boolean
  workflow_annotation: boolean
  deployment_auto_annotation_types?: AnnotationType[]
  workflow_auto_annotation_types?: AnnotationType[]
  interactive_assist?: boolean
  interactive_assist_types?: AnnotationType[]
  workflow_presets?: boolean
}

export interface BatchSampleActionRequest {
  request_id?: string
  expected_rules_revision: number
  action: 'skip' | 'clear'
  reason?: string
  sample_ids: string[]
}

export interface BatchSampleActionResponse {
  job_id: string
  action: 'skip' | 'clear'
  updated_count: number
}

const base = '/annotations/jobs'
export const jobPath = (id: string) => `${base}/${encodeURIComponent(id)}`
export const samplePath = (job: string, sample: string) => `${jobPath(job)}/samples/${encodeURIComponent(sample)}`

export const getAnnotationCapabilities = (signal?: AbortSignal) =>
  apiRequest<AnnotationCapabilities>('/annotations/capabilities', { signal })

export const listWorkflowPresets = (projectId: string, signal?: AbortSignal) =>
  apiRequest<{ items: WorkflowPreset[] }>('/annotations/workflow-presets', {
    query: { project_id: projectId },
    signal,
  })

export const importWorkflowPreset = (projectId: string, presetId: string) =>
  apiRequest<ImportWorkflowPresetResponse>(`/annotations/workflow-presets/${encodeURIComponent(presetId)}/import`, {
    method: 'POST',
    query: { project_id: projectId },
  })

export const listImageBatches = (project: string, offset: number, signal?: AbortSignal) =>
  apiRequest<Page<ImageBatch>>('/annotations/image-batches', {
    query: { project_id: project, offset, limit: 20 },
    signal,
  })

export const listJobs = (project: string, q = '', offset = 0, state?: string, taskType?: string, limit = 20) =>
  apiRequest<Page<AnnotationJob>>(base, {
    query: { project_id: project, q, offset, limit, state, task_type: taskType },
  })

export const getJob = (id: string) => apiRequest<AnnotationJob>(jobPath(id))

export const updateJob = (id: string, expectedRevision: number, name: string) =>
  apiRequest<AnnotationJob>(jobPath(id), { method: 'PATCH', body: { expected_revision: expectedRevision, name } })

export const deleteJob = (id: string) =>
  apiRequest<{ deleted: boolean; job_id: string }>(jobPath(id), { method: 'DELETE' })

export const createJob = (body: object) =>
  apiRequest<{ job_id: string; task_id: string }>(base, { method: 'POST', body })

export const listSamples = (
  job: string,
  status = '',
  offset = 0,
  options?: {
    q?: string
    sort?: 'ordinal_asc' | 'ordinal_desc' | 'name_asc' | 'name_desc' | 'status'
    limit?: number
    annotation_source?: string
  },
) =>
  apiRequest<Page<AnnotationSample>>(`${jobPath(job)}/samples`, {
    query: {
      status,
      annotation_source: options?.annotation_source || undefined,
      offset,
      limit: options?.limit ?? 40,
      q: options?.q || undefined,
      sort: options?.sort || undefined,
    },
  })

export const getSample = (job: string, sample: string) =>
  apiRequest<AnnotationSample>(samplePath(job, sample))

export const getImage = (job: string, sample: string, signal?: AbortSignal, thumbnail = false) =>
  apiRequest<Blob>(`${samplePath(job, sample)}/image`, { responseType: 'blob', signal, query: { thumbnail } })

export const getSemanticMask = (job: string, sample: string, digest: string, signal?: AbortSignal, inherited = false) =>
  apiRequest<Blob>(`${samplePath(job, sample)}/semantic-mask`, {
    responseType: 'blob',
    query: { sha256: digest, inherited: inherited || undefined },
    signal,
  })

export function saveDraft(
  job: string,
  sample: string,
  revision: number,
  rulesRevision: number,
  draft: Draft,
  annotationSource: 'manual' | 'interactive' = 'manual',
) {
  if (draft.semantic_mask_edit) {
    return apiRequest<AnnotationSample>(`${samplePath(job, sample)}/semantic-mask`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/gzip' },
      body: maskEditBlob(draft.semantic_mask_edit),
      query: {
        expected_revision: revision,
        expected_rules_revision: rulesRevision,
        disposition: draft.disposition,
        reason: draft.reason,
      },
    })
  }
  return apiRequest<AnnotationSample>(`${samplePath(job, sample)}/draft`, {
    method: 'PUT',
    body: {
      expected_revision: revision,
      expected_rules_revision: rulesRevision,
      draft,
      annotation_source: annotationSource,
    },
  })
}

export const appendSamples = (
  jobId: string,
  expectedRevision: number,
  imageBatchId: string,
  description = '',
  requestId = crypto.randomUUID(),
) =>
  apiRequest<{ job_id: string; task_id: string }>(`${jobPath(jobId)}/append-samples`, {
    method: 'POST',
    body: {
      request_id: requestId,
      expected_revision: expectedRevision,
      image_batch_id: imageBatchId,
      description,
    },
  })

export const batchSampleAction = (jobId: string, body: BatchSampleActionRequest) =>
  apiRequest<BatchSampleActionResponse>(`${jobPath(jobId)}/samples/batch-action`, {
    method: 'POST',
    body: {
      request_id: body.request_id ?? crypto.randomUUID(),
      expected_rules_revision: body.expected_rules_revision,
      action: body.action,
      reason: body.reason ?? '',
      sample_ids: body.sample_ids,
    },
  })

export const listVersions = (job: string, query?: { q?: string; offset?: number; limit?: number }, signal?: AbortSignal) =>
  apiRequest<Page<AnnotationVersion>>(`${jobPath(job)}/versions`, { query, signal })

export const getVersion = (job: string, version: string, offset: number, limit: number, signal?: AbortSignal) =>
  apiRequest<AnnotationVersionDetail>(`${jobPath(job)}/versions/${encodeURIComponent(version)}`, {
    query: { offset, limit },
    signal,
  })

export const saveVersion = (job: string, revision: number, description: string, requestId = crypto.randomUUID()) =>
  apiRequest<{ task_id: string }>(`${jobPath(job)}/versions`, {
    method: 'POST',
    body: { request_id: requestId, expected_revision: revision, description },
  })

export const restoreVersion = (job: string, version: string, revision: number, requestId = crypto.randomUUID()) =>
  apiRequest<{ task_id: string }>(`${jobPath(job)}/versions/${encodeURIComponent(version)}/restore`, {
    method: 'POST',
    body: { request_id: requestId, expected_revision: revision },
  })

export const publishJob = (
  job: string,
  revision: number,
  datasetId: string,
  mode: 'annotated' | 'preserve_source',
  trainRatio: number,
  requestId = crypto.randomUUID(),
  options?: { dataset_name?: string; split_ratios?: [number, number, number]; description?: string },
) =>
  apiRequest<{ task_id: string }>(`${jobPath(job)}/publish`, {
    method: 'POST',
    body: {
      request_id: requestId,
      expected_revision: revision,
      dataset_id: options?.dataset_name ? undefined : datasetId,
      ...options,
      mode,
      train_ratio: trainRatio,
    },
  })

export const publishVersion = (
  job: string,
  version: string,
  revision: number,
  dataset: string,
  mode: 'annotated' | 'preserve_source',
  ratio: number,
  requestId = crypto.randomUUID(),
  options?: { dataset_name?: string; split_ratios?: [number, number, number]; description?: string },
) =>
  apiRequest<{ task_id: string }>(`${jobPath(job)}/versions/${encodeURIComponent(version)}/publish`, {
    method: 'POST',
    body: { request_id: requestId, expected_revision: revision, dataset_id: options?.dataset_name ? undefined : dataset, mode, train_ratio: ratio, ...options },
  })

export const updateRules = (
  job: string,
  revision: number,
  rules: Rules,
  confirm = false,
  preview = false,
  requestId = crypto.randomUUID(),
) =>
  apiRequest<AnnotationJob & { affected_samples?: number }>(`${jobPath(job)}/rules`, {
    method: 'POST',
    query: { preview },
    body: { request_id: requestId, expected_revision: revision, rules, confirm_invalidation: confirm },
  })

export const retryPreparation = (job: string, revision: number) =>
  apiRequest<{ task_id: string }>(`${jobPath(job)}/prepare`, {
    method: 'POST',
    body: { request_id: crypto.randomUUID(), expected_revision: revision },
  })

export const cancelOperation = (job: string, task: string) =>
  apiRequest(`${jobPath(job)}/operations/${encodeURIComponent(task)}/cancel`, { method: 'POST' })

export interface PublicationSummary {
  sample_count: number
  annotated_count: number
  inherited_count: number
  object_count: number
  negative_count: number
  splits: Record<string, number>
  content_digest: string
  diff_summary?: { added: number; modified: number; deleted: number }
  checks?: { categories_valid: boolean; geometry_valid: boolean; media_readable: boolean }
  next_version_number?: number
}

export const previewPublication = (
  job: string,
  version: string,
  revision: number,
  dataset: string,
  mode: 'annotated' | 'preserve_source',
  ratio: number,
) =>
  apiRequest<PublicationSummary>(`${jobPath(job)}/versions/${encodeURIComponent(version)}/publish`, {
    method: 'POST',
    query: { preview: true },
    body: { request_id: crypto.randomUUID(), expected_revision: revision, dataset_id: dataset, mode, train_ratio: ratio },
  })

export const preparePublicationPreview = (
  job: string,
  version: string,
  revision: number,
  dataset: string,
  mode: 'annotated' | 'preserve_source',
  ratio: number,
  signal: AbortSignal,
) =>
  apiRequest<{ task_id: string }>(`${jobPath(job)}/versions/${encodeURIComponent(version)}/publish`, {
    method: 'POST',
    query: { preview: true, background: true },
    signal,
    body: { request_id: crypto.randomUUID(), expected_revision: revision, dataset_id: dataset, mode, train_ratio: ratio },
  })

export const getPublicationPreview = (job: string, task: string, signal: AbortSignal) =>
  apiRequest<{ state: string; result: PublicationSummary; error: string | null }>(
    `${jobPath(job)}/operations/${encodeURIComponent(task)}`,
    { signal },
  )

export const listPublications = (job: string, version: string, signal?: AbortSignal) =>
  apiRequest<{ items: (PublicationReference & { summary: PublicationSummary })[] }>(
    `${jobPath(job)}/versions/${encodeURIComponent(version)}/publications`,
    { signal },
  )

export function uploadImages(project: string, file: File) {
  const body = new FormData()
  body.set('file', file)
  return apiRequest<{ image_batch_id: string }>('/annotations/image-batches', {
    method: 'POST',
    query: { project_id: project },
    body,
  })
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

export const getOperation = (job: string, task: string) =>
  apiRequest<{ task_id: string; state: string; result: unknown; progress: unknown; error: string | null }>(
    `${jobPath(job)}/operations/${encodeURIComponent(task)}`,
  )

export interface QualityCheckRequest {
  iou_threshold?: number
  min_area_px?: number
  min_edge_px?: number
  scope?: 'all' | 'annotated'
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
  scope: 'all' | 'annotated'
  category_priority: number[]
  expected_revision: number
}

export const convertToSemantic = (job: string, body: ConvertToSemanticRequest) =>
  apiRequest<{ job_id: string; task_id: string }>(`${jobPath(job)}/convert-to-semantic`, {
    method: 'POST',
    body: { request_id: body.request_id ?? crypto.randomUUID(), ...body },
  })

export interface FrameEdit {
  crop?: [number, number, number, number]
  rotation?: number
  excluded?: boolean
}
export interface BatchMember { id: number; file_name: string }
const batchPath = (batch: string) => '/annotations/image-batches/' + encodeURIComponent(batch)
export const listBatchMembers = (project: string, batch: string, offset = 0, limit = 24, signal?: AbortSignal) =>
  apiRequest<Page<BatchMember>>(batchPath(batch) + '/members', { query: { project_id: project, offset, limit }, signal })
export function batchImage(project: string, batch: string, id: number, thumbnail: boolean, signal?: AbortSignal, edit?: FrameEdit) {
  const crop = new URLSearchParams()
  for (const coordinate of edit?.crop ?? []) crop.append('crop', String(coordinate))
  const path = batchPath(batch) + '/members/' + id + '/image' + (crop.size ? '?' + crop.toString() : '')
  return apiRequest<Blob>(path, {
    query: { project_id: project, thumbnail, rotation: edit?.rotation }, responseType: 'blob', signal,
  })
}

const frameTasks = new WeakMap<AbortSignal, { signature:string; taskId:string; result?:string }>()

export async function editedFrameBatch(project: string, batch: string, count: number, edits: Record<number, FrameEdit>, signal: AbortSignal) {
  if (!Object.keys(edits).length) return batch
  const members = Array.from({ length: count }, (_, id) => ({ member_id: id, ...edits[id] }))
    .filter(item => !item.excluded).map(({ member_id, crop, rotation }) => ({ member_id, crop, rotation }))
  if (members.length === count && members.every(item => !item.rotation && !item.crop)) return batch
  const signature = JSON.stringify([project, batch, members])
  let entry = frameTasks.get(signal)
  if (entry?.signature !== signature) {
    const task = await apiRequest<{ task_id: string }>(batchPath(batch) + '/derive', {
      method: 'POST', query: { project_id: project }, body: { members }, signal,
    })
    entry = {signature, taskId:task.task_id}
    frameTasks.set(signal, entry)
  }
  if (entry.result) return entry.result
  for (;;) {
    signal.throwIfAborted()
    const op = await apiRequest<{ state: string; error?: string; result?: { image_batch_id?: string } }>(
      '/annotations/video-batches/' + encodeURIComponent(entry.taskId), { query: { project_id: project }, signal })
    if (op.state === 'succeeded' && op.result?.image_batch_id) {
      entry.result = op.result.image_batch_id
      return entry.result
    }
    if (!['queued', 'running', 'paused'].includes(op.state)) {
      frameTasks.delete(signal)
      throw new Error(op.error || op.state)
    }
    await new Promise(resolve => setTimeout(resolve, 500))
  }
}

export interface PublicationSample extends Pick<AnnotationSample, 'id'|'file_name'|'width'|'height'|'draft'> { inherited:boolean; split:string }
export const listPublicationSamples = (job:string, options:{ mode:string; train:number; val:number; split?:string; q?:string; offset:number; limit:number }, signal:AbortSignal) =>
  apiRequest<Page<PublicationSample> & { splits:Record<string,number>; annotated_count:number; inherited_count:number; revision:number }>(
    jobPath(job) + '/publication-samples', { query:options, signal })
export const getSourceImage = (job:string, sample:string, signal?:AbortSignal, thumbnail=false) =>
  apiRequest<Blob>(jobPath(job) + '/source-images/' + encodeURIComponent(sample), {query:{thumbnail},signal,responseType:'blob'})
