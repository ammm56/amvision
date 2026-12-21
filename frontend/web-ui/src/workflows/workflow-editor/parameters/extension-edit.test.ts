import { describe, expect, it } from 'vitest'
import { prepareExtensionPatch } from './extension-edit'
import type { NodeDefinition } from '../types'

const properties = {
  gain: { type: 'number', minimum: 0, maximum: 4, multipleOf: 0.25 },
  comment: { type: ['string', 'null'] }, serial: { type: 'string', readOnly: true },
  calibration: { type: 'object', 'x-asset-clears': ['source'] }, source: { type: 'string' },
}
const definition = {
  parameter_schema: { properties, required: ['gain'] },
  parameter_ui_schema: { fields: Object.entries(properties).map(([parameter_name, json_schema]) => ({ parameter_name, json_schema })) },
} as unknown as NodeDefinition
const original = { gain: 0.25, comment: 'text', source: 'file' }
const unlocked = () => false

describe('extension parameter transactions', () => {
  it('preserves zero, null, blank and distinguishes removal', () => {
    for (const comment of [null, '']) {
      const result = prepareExtensionPatch(definition, original, { set: { gain: 0, comment }, unset: ['source'] }, unlocked)
      expect(result.next).toEqual({ gain: 0, comment })
      expect(result.changed).toEqual(['gain', 'comment', 'source'])
    }
    expect(prepareExtensionPatch(definition, original, { set: { gain: 0.25 } }, unlocked).changed).toEqual([])
  })
  it('rejects the entire patch for missing, locked, read-only, out of range, wrong step or unrelated fields', () => {
    for (const set of [{ unknown: 2 }, { serial: 'new' }, { gain: -1 }, { gain: 0.11 }, { gain: NaN }, { source: 'blocked' }]) {
      expect(() => prepareExtensionPatch(definition, original, { set: { comment: 'valid', ...set } }, key => key === 'source')).toThrow()
    }
    expect(() => prepareExtensionPatch(definition, original, { unset: ['gain'] }, unlocked)).toThrow()
    expect(() => prepareExtensionPatch(definition, original, { set: { comment: '' } }, unlocked, 'gain')).toThrow()
    expect(original.comment).toBe('text')
  })
  it('clears mutually exclusive asset fields only if they are writable', () => {
    const patch = { set: { calibration: { kind: 'asset' } } }
    expect(prepareExtensionPatch(definition, original, patch, unlocked).next).not.toHaveProperty('source')
    expect(() => prepareExtensionPatch(definition, original, patch, key => key === 'source')).toThrow()
  })
})
