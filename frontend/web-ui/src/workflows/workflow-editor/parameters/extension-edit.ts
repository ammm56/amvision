import type { InjectionKey } from 'vue'
import type { CommitResult } from '@/platform/extensions/types'
import type { NodeDefinition, WorkflowGraphNode, WorkflowJsonObject } from '../types'

export interface ParameterPatch {
  set?: WorkflowJsonObject
  unset?: string[]
}

export interface ExtensionEditorContext {
  revision: string
  documentId: string
  projectId: string
  applicationId: string
  readonly: boolean
  connected: (nodeId: string, field: string) => boolean
  canUndo: (node: WorkflowGraphNode) => boolean
  undo: (node: WorkflowGraphNode) => void
  commit: (node: WorkflowGraphNode, expected: string, patch: ParameterPatch, field?: string) => CommitResult
}

export const extensionEditorKey: InjectionKey<(node: WorkflowGraphNode) => ExtensionEditorContext> = Symbol('extension-editor')

function record(value: unknown): value is WorkflowJsonObject {
  return !!value && typeof value === 'object' && !Array.isArray(value)
}

function jsonValue(value: unknown, depth = 0): boolean {
  if (depth > 64) return false
  if (Array.isArray(value)) return value.every(entry => jsonValue(entry, depth + 1))
  if (record(value)) return Object.getPrototypeOf(value) === Object.prototype
    && Object.entries(value).every(([key, entry]) => key !== '__proto__' && jsonValue(entry, depth + 1))
  return value === null || typeof value === 'boolean' || typeof value === 'string' || Number.isFinite(value)
}

// 在本地检查可从 schema 确定的字段约束。动态限制和跨资源检查仍由服务端完成。
function matches(value: unknown, schema: WorkflowJsonObject): boolean {
  const type = value === null ? 'null' : Array.isArray(value) ? 'array' : typeof value
  const types = Array.isArray(schema.type) ? schema.type : [schema.type]
  if (schema.type && !types.includes(type) && !(types.includes('integer') && Number.isSafeInteger(value))) return false
  const equal = (candidate: unknown) => JSON.stringify(candidate) === JSON.stringify(value)
  if (Array.isArray(schema.enum) && !schema.enum.some(equal)) return false
  if (Object.hasOwn(schema, 'const') && !equal(schema.const)) return false
  const test = (candidate: unknown) => record(candidate) && matches(value, candidate)
  if (Array.isArray(schema.anyOf) && !schema.anyOf.some(test)) return false
  if (Array.isArray(schema.oneOf) && schema.oneOf.filter(test).length !== 1) return false
  if (Array.isArray(schema.allOf) && !schema.allOf.every(test)) return false
  if (typeof value === 'number') {
    const unit = Number(schema.multipleOf ?? schema['x-step'])
    const steps = (value - (schema.multipleOf ? 0 : Number(schema.minimum ?? 0))) / unit
    return !(value < Number(schema.minimum) || value > Number(schema.maximum) ||
      value <= Number(schema.exclusiveMinimum) || value >= Number(schema.exclusiveMaximum) ||
      (unit > 0 && Math.abs(steps - Math.round(steps)) > 1e-8))
  }
  if (typeof value === 'string') {
    const n = [...value].length
    return !(n < Number(schema.minLength) || n > Number(schema.maxLength))
  }
  if (Array.isArray(value)) {
    const items = schema.items
    return !(value.length < Number(schema.minItems) || value.length > Number(schema.maxItems)) &&
      (!record(items) || value.every(item => matches(item, items)))
  }
  if (record(value)) {
    const properties = record(schema.properties) ? schema.properties : {}
    if (Array.isArray(schema.required) && schema.required.some(key => !Object.hasOwn(value, key))) return false
    return Object.entries(value).every(([key, item]) => {
      const property = Object.hasOwn(properties, key) ? properties[key] : schema.additionalProperties
      return property !== false && (!record(property) || matches(item, property))
    })
  }
  return true
}

/** 整批预校验后再写入。显式删除和空值分开，草稿、连线和互斥字段也参与冲突检查。 */
export function prepareExtensionPatch(
  definition: NodeDefinition, parameters: WorkflowJsonObject, patch: ParameterPatch,
  locked: (name: string) => boolean, parameter?: string,
) {
  if (!patch || typeof patch !== 'object' || Array.isArray(patch) || Object.keys(patch).some(key => !['set', 'unset'].includes(key)) ||
      ('set' in patch && !record(patch.set)) || ('unset' in patch && !Array.isArray(patch.unset))) {
    throw new Error('参数变更格式无效')
  }
  const fields = new Map(definition.parameter_ui_schema?.fields.map(field => [field.parameter_name, field]))
  const properties = definition.parameter_schema.properties
  const set = patch.set ?? {}
  const unset = new Set<string>(patch.unset)
  const names = [...Object.keys(set), ...unset]
  const invalid = (key: string) => new Error(`参数不可写或取值无效（${key}）`)
  if (!names.length || new Set(names).size !== names.length || unset.size !== (patch.unset?.length ?? 0)) {
    throw new Error('参数变更为空或字段重复')
  }
  for (const key of names) {
    const field = fields.get(key)
    if (typeof key !== 'string' || !field || (parameter && parameter !== key) || field.hidden || field.readonly || locked(key) ||
        !record(properties) || !Object.hasOwn(properties, key) || key === '__proto__') throw invalid(key)
    const schema = properties[key]
    if (!record(schema) || schema.readOnly || field.json_schema.readOnly) throw invalid(key)
    if (unset.has(key)) continue
    const value = set[key]
    if (!jsonValue(value) || !matches(value, schema) || !matches(value, field.json_schema) ||
        (field.enum_options?.length && !field.enum_options.some(option => Object.is(option.value, value)))) throw invalid(key)
    const clears = field.json_schema['x-asset-clears']
    if (record(value) && value.kind === 'asset' && Array.isArray(clears)) {
      for (const other of clears) {
        const target = fields.get(other)
        if (!target || target.readonly || locked(other) || Object.hasOwn(set, other)) throw invalid(other)
        unset.add(other)
      }
    }
  }
  const next: WorkflowJsonObject = { ...parameters, ...JSON.parse(JSON.stringify(set)) }
  for (const key of unset) {
    if (fields.get(key)?.required || (Array.isArray(definition.parameter_schema.required) &&
        definition.parameter_schema.required.includes(key))) throw invalid(key)
    delete next[key]
  }
  const changed = [...Object.keys(set), ...unset].filter(key => JSON.stringify(parameters[key]) !== JSON.stringify(next[key]))
  return { next, changed }
}
