import type { PlatformBaseModelVersionSummary } from './services/model.service'

export type ConversionSourceIssue = 'checkpointMissing' | 'checkpointUnavailable' | 'labelsMissing' | 'labelsInvalid' | null

export function conversionSourceIssue(
  version: PlatformBaseModelVersionSummary,
  taskType?: string,
): ConversionSourceIssue {
  if (!version.checkpoint_file_id?.trim() || !version.checkpoint_storage_uri?.trim() || version.checkpoint_state === 'missing') return 'checkpointMissing'
  if (version.checkpoint_state === 'unavailable') return 'checkpointUnavailable'
  const isAnomaly = taskType === 'anomaly'
    || version.metadata?.task_type === 'anomaly'
    || version.metadata?.schema_version === 'amvar.anomaly-artifact.v1'
    || Boolean(version.metadata?.anomaly_metadata_file_id)
    || Boolean(version.metadata?.active_thresholds)
  if (isAnomaly) return null
  const names = version.metadata.category_names
  if (names !== undefined) {
    if (
      !Array.isArray(names) || names.length === 0
      || names.some((name) => typeof name !== 'string' || !name.trim() || /[\n\r\v\f\u001c-\u001e\u0085\u2028\u2029]/u.test(name))
      || new Set(names.map((name: string) => name.trim())).size !== names.length
    ) return 'labelsInvalid'
  }
  const hasLabelFile = Boolean(version.labels_file_id?.trim() && version.labels_storage_uri?.trim())
  if (!hasLabelFile && names === undefined) return 'labelsMissing'
  return null
}
