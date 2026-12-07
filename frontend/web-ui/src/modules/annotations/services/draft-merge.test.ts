import { expect, it } from 'vitest'
import { draftDifferences, mergeDraft } from './draft-merge'
import type { Draft, AnnotationObject } from './annotation.service'
const object = (id: string, x = 0): AnnotationObject => ({ id, category_id: 0, bbox: [x, 0, 10, 10], polygons: [], rle: null, keypoints: [], rotation: 0 })
const draft = (...objects: AnnotationObject[]): Draft => ({ objects, disposition: 'normal', reason: '', is_anomalous: null })
it('merges independent edits only after explicit confirmation, retaining both additions', () => {
  const base = draft(object('a'), object('b'))
  const local = draft(object('a', 5), object('b'), object('local'))
  const server = draft(object('a'), object('b', 8), object('server'))
  const rows = draftDifferences(base, local, server)
  const choices = Object.fromEntries(rows.map(r => [r.id, r.suggested!]))
  expect(mergeDraft(base, local, server, choices).objects).toEqual(expect.arrayContaining([object('a', 5), object('b', 8), object('local'), object('server')]))
  expect(() => mergeDraft(base, local, server, {})).toThrow()
})
it('requires a decision for concurrent changes, deletion versus editing, and legacy recovery', () => {
  const base = draft(object('a')), local = draft(), server = draft(object('a', 2))
  expect(draftDifferences(base, local, server)[0].suggested).toBeNull()
  expect(mergeDraft(base, local, server, { 'object:a': 'local' }).objects).toEqual([])
  expect(draftDifferences(null, draft(object('a', 4)), server)[0].suggested).toBeNull()
})
it('keeps skip metadata together with its reason without removing objects', () => {
  const base = draft(object('a')), local = { ...base, disposition: 'skipped' as const, reason: '模糊' }
  const result = mergeDraft(base, local, base, { disposition: 'local' })
  expect(result).toEqual(local)
  expect(result.objects).not.toBe(local.objects)
})
