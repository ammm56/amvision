import type { AnnotationObject, Draft } from './annotation.service'

export type MergeChoice = 'local' | 'server'
type Disposition = Omit<Draft, 'objects' | 'semantic_mask' | 'semantic_mask_edit'>
type Mask = Pick<Draft, 'semantic_mask' | 'semantic_mask_edit'>
export interface DraftDifference {
  id: string
  kind: 'object' | 'disposition' | 'mask'
  base: AnnotationObject | Disposition | Mask | null
  local: AnnotationObject | Disposition | Mask | null
  server: AnnotationObject | Disposition | Mask | null
  suggested: MergeChoice | null
}
// JSON 属性顺序不影响内容身份，数组顺序（点序、掩膜）仍然重要。
function canonical(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(canonical).join(',')}]`
  if (value !== null && typeof value === 'object') return `{${Object.entries(value).sort(([a], [b]) => a.localeCompare(b)).map(([k, v]) => `${JSON.stringify(k)}:${canonical(v)}`).join(',')}}`
  return JSON.stringify(value) ?? 'null'
}
const equal = (a: unknown, b: unknown) => canonical(a) === canonical(b)
const disposition = ({ disposition, reason, is_anomalous }: Draft): Disposition => ({ disposition, reason, is_anomalous })
const mask = (value: Draft): Mask => value.semantic_mask_edit ? { semantic_mask_edit: value.semantic_mask_edit }
  : value.semantic_mask ? { semantic_mask: value.semantic_mask } : {}
export function draftDifferences(base: Draft | null, local: Draft, server: Draft): DraftDifference[] {
  const rows: DraftDifference[] = []
  const compare = (id: string, kind: DraftDifference['kind'], before: DraftDifference['base'], left: DraftDifference['local'], right: DraftDifference['server']) => {
    if (equal(left, right)) return
    rows.push({ id, kind, base: before, local: left, server: right,
      suggested: base === null ? null : equal(left, before) ? 'server' : equal(right, before) ? 'local' : null })
  }
  const old = new Map(base?.objects.map(o => [o.id, o]) ?? [])
  const left = new Map(local.objects.map(o => [o.id, o]))
  const right = new Map(server.objects.map(o => [o.id, o]))
  for (const id of new Set([...left.keys(), ...right.keys()])) compare(`object:${id}`, 'object', old.get(id) ?? null, left.get(id) ?? null, right.get(id) ?? null)
  compare('disposition', 'disposition', base ? disposition(base) : null, disposition(local), disposition(server))
  compare('mask', 'mask', base ? mask(base) : null, mask(local), mask(server))
  return rows
}

export function mergeDraft(base: Draft | null, local: Draft, server: Draft, choices: Record<string, MergeChoice>): Draft {
  const result: Draft = JSON.parse(JSON.stringify(server))
  const objects = new Map(result.objects.map(o => [o.id, o]))
  for (const row of draftDifferences(base, local, server)) {
    const choice = choices[row.id]
    if (!choice) throw new Error('尚有未解决的标注差异')
    const selected = row[choice]
    if (row.kind === 'disposition') Object.assign(result, selected)
    else if (row.kind === 'mask') {
      delete result.semantic_mask
      delete result.semantic_mask_edit
      Object.assign(result, selected)
    } else if (selected) objects.set((selected as AnnotationObject).id, selected as AnnotationObject)
    else objects.delete(row.id.slice('object:'.length))
  }
  result.objects = [...objects.values()]
  return JSON.parse(JSON.stringify(result))
}
