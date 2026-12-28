/** 使用启动响应中的验收清单，未下发的低精度组合不可选。 */
export type AnomalyPrecisionCatalog = Record<string, Record<string, Record<string, string[]>>>

export function anomalyPrecisionAllowed(
  catalog: AnomalyPrecisionCatalog | undefined, model: string, scale: string,
  backend: string, precision: string,
): boolean {
  const formats = catalog?.[model.toLowerCase()]?.[scale.toLowerCase()]?.[backend.toLowerCase()]
  return formats?.includes(precision.toLowerCase()) ?? false
}

export function anomalyBuildIssue(
  catalog: AnomalyPrecisionCatalog | undefined,
  model: { task_type: string; model_type: string; model_scale: string } | null,
  build: { runtime_backend: string; runtime_precision: string }, zh: boolean,
): string {
  if (model?.task_type !== 'anomaly' || anomalyPrecisionAllowed(
    catalog, model.model_type, model.model_scale, build.runtime_backend, build.runtime_precision,
  )) return ''
  return zh ? '此模型与精度组合未通过验收' : 'This precision has not been validated for this model'
}
