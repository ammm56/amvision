import { reactive, type Ref } from 'vue'

import { i18n, translate, type SupportedLocale } from '@/platform/i18n'
import { admissionMessages } from '../project/admission-messages'
import { parseWorkflowNumericDisplayValue, readWorkflowNumericDisplayDivisor } from './numeric-parameter-input'
import { serviceRole } from '../node-roles'
import { rowScalar } from './row-scalar'
import { visibleCloudParameterFields } from './cloud-resource-fields'
import type { NodeDefinition, NodeParameterUiField, WorkflowGraphNode, WorkflowJsonObject } from '../types'

export type WorkflowNodeParameterSelectValue = string | number | boolean | null

export interface WorkflowNodeParameterSelectOption {
  label: string
  value: WorkflowNodeParameterSelectValue
  description?: string
}

export interface WorkflowNodeParameterView {
  node: WorkflowGraphNode
  definition: NodeDefinition | null
}

export interface WorkflowNodeParameterOptions<NodeView extends WorkflowNodeParameterView> {
  graphNodes?: Ref<NodeView[]>
  complexParameterDrafts: Ref<Record<string, string>>
  readNodeTitle: (node: NodeView) => string
  readParameterLabel: (field: NodeParameterUiField) => string
  setStatusMessage: (message: string | null) => void
  setErrorMessage: (message: string | null) => void
}

export function useWorkflowNodeParameters<NodeView extends WorkflowNodeParameterView>(options: WorkflowNodeParameterOptions<NodeView>) {
  function nodeParameterFieldsForNode(node: NodeView | null): NodeParameterUiField[] {
    if (!node?.definition?.parameter_ui_schema) return []
    const fields = visibleCloudParameterFields(node.definition.parameter_ui_schema.fields, node.node.parameters)
    if (node.definition.metadata?.device_resource_v1) return fields.filter(f => f.parameter_name === 'driver')
    if (node.definition.metadata?.device_operation_v1) return fields.filter(f => f.parameter_name === 'channel')
    if (serviceRole(node.node.node_type_id, node.definition)) return fields.filter(f => !['project_id', 'created_by'].includes(f.parameter_name))
    if (!node.node.node_type_id.startsWith('core.event.')) return fields
    return fields.filter(f => f.parameter_name !== 'allow_when_degraded').map(field => {
      if (field.parameter_name === 'protocol') return { ...field, enum_options: field.enum_options.map(option => ({
        ...option, label: translate('triggerSources.workspace.' + String(option.value || 'all')),
      })) }
      if (field.parameter_name === 'scope') {
        const labels = admissionMessages[i18n.global.locale.value as SupportedLocale].scope
        return { ...field, enum_options: field.enum_options.map(option => ({
          ...option, label: labels[option.value as keyof typeof labels] ?? option.label,
        })) }
      }
      if (field.parameter_name === 'mode') return { ...field, enum_options: field.enum_options.map(option => ({
        ...option, label: option.value === 'fixed-rate' ? '固定周期，错过则跳过' : '执行结束后再等待',
      })) }
      const taskSource = field.parameter_name === 'task_node_id'
      if ((!taskSource && field.parameter_name !== 'target_node_id') || !options.graphNodes) return field
      const candidates = options.graphNodes.value
        .filter(({ node, definition }) => taskSource
          ? node.enabled !== false && (serviceRole(node.node_type_id, definition) === 'task.get'
            || serviceRole(node.node_type_id, definition).endsWith('.submit'))
          : !node.node_type_id.startsWith('core.event.'))
        .map(item => ({ value: item.node.node_id, label: options.readNodeTitle(item) + ' · ' + item.node.node_id }))
      return { ...field, enum_options: candidates }
    })
  }

  function isJsonParameter(field: NodeParameterUiField): boolean {
    return (field.widget ?? 'auto') === 'auto'
      && !['object-rows', 'display-appearance', 'measurement-resource', 'cloud-source', 'cloud-target'].includes(String(field.json_schema['x-ui-widget']))
      && !isStringParameter(field) && !isNumberParameter(field) && !isBooleanParameter(field)
  }

  function isColorMapParameter(field: NodeParameterUiField): boolean {
    return field.widget === 'color-map'
  }

  function isStringParameter(field: NodeParameterUiField): boolean {
    return rowScalar(field.json_schema).type === 'string'
  }

  function isNumberParameter(field: NodeParameterUiField): boolean {
    const type = rowScalar(field.json_schema).type
    return type === 'number' || type === 'integer'
  }

  function isBooleanParameter(field: NodeParameterUiField): boolean {
    const schema = rowScalar(field.json_schema)
    return schema.type === 'boolean' && !schema.nullable
  }

  function readNodeParameterValue(node: NodeView, field: NodeParameterUiField): unknown {
    if (Object.hasOwn(node.node.parameters, field.parameter_name)) return node.node.parameters[field.parameter_name]
    const schema = node.definition
      ? readParameterSchema(node.definition, field.parameter_name)
      : field.json_schema
    return schema && Object.hasOwn(schema, 'default') ? cloneWorkflowJsonValue(schema.default) : undefined
  }

  function readNodeParameterTextValue(node: NodeView, field: NodeParameterUiField): string {
    const value = readNodeParameterValue(node, field)
    if (typeof value === 'string') return value
    if (typeof value === 'number') return String(value / readWorkflowNumericDisplayDivisor(field))
    if (typeof value === 'boolean') return String(value)
    return ''
  }

  function readNodeParameterBooleanValue(node: NodeView, field: NodeParameterUiField): boolean {
    const value = readNodeParameterValue(node, field)
    return value === true || value === 'true'
  }

  function readNodeParameterEnumIndex(node: NodeView, field: NodeParameterUiField): string {
    const value = readNodeParameterValue(node, field)
    const optionIndex = field.enum_options.findIndex((option) => areParameterValuesEqual(option.value, value))
    return optionIndex >= 0 ? String(optionIndex) : ''
  }

  function nodeParameterEnumOptions(field: NodeParameterUiField): WorkflowNodeParameterSelectOption[] {
    const enumOptions = field.enum_options.map((option, index) => ({ label: option.label, value: String(index) }))
    return field.required ? enumOptions : [{ label: translate('workflowEditor.feedback.notSet'), value: '' }, ...enumOptions]
  }

  function updateNodeParameterFromTextEvent(node: NodeView, field: NodeParameterUiField, event: Event): void {
    const target = event.target
    if (!(target instanceof HTMLInputElement)) return
    updateNodeParameter(node, field, target.value === '' && rowScalar(field.json_schema).nullable ? null : target.value)
  }

  function updateNodeParameterFromNumberEvent(node: NodeView, field: NodeParameterUiField, event: Event): void {
    const target = event.target
    if (!(target instanceof HTMLInputElement)) return
    const value = target.value.trim()
    updateNodeParameter(node, field, parseWorkflowNumericDisplayValue(field, value))
  }

  function updateNodeParameterFromCheckboxEvent(node: NodeView, field: NodeParameterUiField, event: Event): void {
    const target = event.target
    if (!(target instanceof HTMLInputElement)) return
    updateNodeParameter(node, field, target.checked)
  }

  function updateNodeParameterFromEnumValue(node: NodeView, field: NodeParameterUiField, value: WorkflowNodeParameterSelectValue): void {
    const selectedIndex = selectValueToString(value)
    const optionIndex = selectedIndex === '' ? -1 : Number(selectedIndex)
    if (!Number.isInteger(optionIndex) || optionIndex < 0) {
      updateNodeParameter(node, field, undefined)
      return
    }
    updateNodeParameter(node, field, field.enum_options[optionIndex]?.value)
  }

  function readNodeParameterJsonTextValue(node: NodeView, field: NodeParameterUiField): string {
    const draftKey = buildComplexParameterDraftKey(node, field)
    // 显示阶段只读取当前字段，避免创建草稿触发其他节点再次计算。
    const draft = options.complexParameterDrafts.value[draftKey]
    if (draft !== undefined) return draft
    const value = readNodeParameterValue(node, field)
    return value === '' || value === undefined ? '' : formatWorkflowJson(value)
  }

  const editedJsonDraftKeys = reactive(new Set<string>())

  function updateNodeParameterJsonDraft(node: NodeView, field: NodeParameterUiField, event: Event): void {
    const target = event.target
    if (!(target instanceof HTMLTextAreaElement)) return
    const draftKey = buildComplexParameterDraftKey(node, field)
    editedJsonDraftKeys.add(draftKey)
    options.complexParameterDrafts.value[draftKey] = target.value
  }

  function commitNodeParameterJsonDraft(node: NodeView, field: NodeParameterUiField, event: Event): void {
    const target = event.target
    if (!(target instanceof HTMLTextAreaElement)) return
    const draftKey = buildComplexParameterDraftKey(node, field)
    const rawValue = target.value.trim()
    if (!rawValue) {
      if (field.required) {
        options.setErrorMessage(translate('workflowEditor.feedback.parameterRequired', {
          node: options.readNodeTitle(node),
          parameter: options.readParameterLabel(field),
        }))
        return
      }
      updateNodeParameter(node, field, undefined)
      options.complexParameterDrafts.value[draftKey] = ''
      options.setErrorMessage(null)
      return
    }
    try {
      const parsedValue = JSON.parse(rawValue)
      if (!isJsonParameterValueCompatible(field, parsedValue)) {
        const expectedType = field.json_schema.type === 'array'
          ? translate('workflowEditor.feedback.arrayType')
          : translate('workflowEditor.feedback.objectType')
        throw new Error(translate('workflowEditor.feedback.parameterTypeRequired', { type: expectedType }))
      }
      updateNodeParameter(node, field, parsedValue)
      options.complexParameterDrafts.value[draftKey] = formatWorkflowJson(parsedValue)
      options.setErrorMessage(null)
    } catch (error) {
      const detail = error instanceof Error && error.message ? `：${error.message}` : ''
      options.setErrorMessage(translate('workflowEditor.feedback.invalidParameterJson', {
        node: options.readNodeTitle(node),
        parameter: options.readParameterLabel(field),
        detail,
      }))
    }
  }

  function hasPendingNodeParameterDrafts(): boolean {
    return Object.keys(options.complexParameterDrafts.value).some(key => editedJsonDraftKeys.has(key))
  }

  function applyExtensionParameters(node: NodeView, parameters: WorkflowJsonObject, changed: string[]) {
    if (hasPendingNodeParameterDrafts()) throw new Error('请先处理未提交的 JSON 草稿。')
    for (const name of changed) delete options.complexParameterDrafts.value[`${node.node.node_id}:${name}`]
    node.node.parameters = parameters
    options.setErrorMessage(null)
    options.setStatusMessage(translate('workflowEditor.feedback.nodeParametersUpdated'))
  }

  /** 文档被整体替换时同时清理草稿和编辑标记，避免相同节点 id 继承旧状态。 */
  function resetNodeParameterJsonDrafts(): void {
    options.complexParameterDrafts.value = {}
    editedJsonDraftKeys.clear()
  }

  /** 只提交实际输入过的 JSON 草稿；未触碰字段不补入默认值。 */
  function commitPendingNodeParameterDrafts(nodes: NodeView[]): boolean {
    const updates: Array<{ node: NodeView; field: NodeParameterUiField; value: unknown }> = []
    const pending = new Set(Object.keys(options.complexParameterDrafts.value)
      .filter(key => editedJsonDraftKeys.has(key) && nodes.some(view => key.startsWith(view.node.node_id + ':'))))
    for (const node of nodes) for (const field of nodeParameterFieldsForNode(node)) {
      const key = buildComplexParameterDraftKey(node, field)
      if (!editedJsonDraftKeys.has(key) || !Object.hasOwn(options.complexParameterDrafts.value, key)) continue
      if (field.readonly || field.hidden || !isJsonParameter(field)) continue
      pending.delete(key)
      const raw = options.complexParameterDrafts.value[key].trim()
      try {
        if (!raw && field.required) {
          throw new Error(translate('workflowEditor.feedback.parameterRequired'))
        }
        const value = raw ? JSON.parse(raw) : undefined
        if (raw && !isJsonParameterValueCompatible(field, value)) throw new Error('JSON type')
        updates.push({ node, field, value })
      } catch (error) {
        options.setErrorMessage(translate('workflowEditor.feedback.invalidParameterJson', {
          node: options.readNodeTitle(node), parameter: options.readParameterLabel(field),
          detail: error instanceof Error ? `: ${error.message}` : '',
        }))
        return false
      }
    }
    if (pending.size) {
      options.setErrorMessage('有未提交的 JSON 草稿，当前节点或字段不可编辑。请先恢复对应的节点定义。')
      return false
    }
    for (const item of updates) {
      updateNodeParameter(item.node, item.field, item.value)
      const key = buildComplexParameterDraftKey(item.node, item.field)
      options.complexParameterDrafts.value[key] = item.value === undefined ? '' : formatWorkflowJson(item.value)
    }
    return true
  }

  function nodeParameterJsonPlaceholder(field: NodeParameterUiField): string {
    const exampleValue = buildSchemaExampleValue(field.json_schema)
    if (exampleValue === undefined) return field.json_schema.type === 'array' ? '[\n  \n]' : '{\n  \n}'
    return formatWorkflowJson(exampleValue)
  }

  function updateNodeParameter(node: NodeView, field: NodeParameterUiField, value: unknown): void {
    const nextParameters = { ...node.node.parameters }
    if (field.json_schema['x-ui-widget'] === 'cloud-source' && value && typeof value === 'object' && (value as Record<string, unknown>).kind === 'asset') {
      const cleared = field.json_schema['x-asset-clears']
      if (Array.isArray(cleared)) for (const key of cleared) if (typeof key === 'string') {
        delete nextParameters[key]
        const draftKey = `${node.node.node_id}:${key}`
        delete options.complexParameterDrafts.value[draftKey]
        editedJsonDraftKeys.delete(draftKey)
      }
    }
    // undefined 表示取消设置；null 和空字符串都是明确的 JSON 值。
    if (value === undefined) {
      delete nextParameters[field.parameter_name]
    } else {
      nextParameters[field.parameter_name] = value
    }
    node.node.parameters = nextParameters
    editedJsonDraftKeys.delete(buildComplexParameterDraftKey(node, field))
    options.setStatusMessage(translate('workflowEditor.feedback.nodeParametersUpdated'))
  }

  function updateNodeParametersByName(node: NodeView, updates: Record<string, unknown>, includeGroupedFields = false): void {
    const fields = includeGroupedFields ? node.definition?.parameter_ui_schema?.fields ?? [] : nodeParameterFieldsForNode(node)
    const parameterNames = new Set(fields.map((field) => field.parameter_name))
    const nextParameters = { ...node.node.parameters }
    let changed = false
    for (const [parameterName, value] of Object.entries(updates)) {
      if (!parameterNames.has(parameterName)) continue
      const draftKey = `${node.node.node_id}:${parameterName}`
      if (value === undefined) {
        if (!(parameterName in nextParameters)) continue
        delete nextParameters[parameterName]
        if (draftKey in options.complexParameterDrafts.value) {
          delete options.complexParameterDrafts.value[draftKey]
        }
        editedJsonDraftKeys.delete(draftKey)
        changed = true
        continue
      }
      nextParameters[parameterName] = cloneWorkflowJsonValue(value)
      if (draftKey in options.complexParameterDrafts.value) {
        options.complexParameterDrafts.value[draftKey] = formatWorkflowJson(value)
      }
      editedJsonDraftKeys.delete(draftKey)
      changed = true
    }
    if (!changed) {
      options.setErrorMessage(translate('workflowEditor.feedback.noTargetParameters', { node: options.readNodeTitle(node) }))
      return
    }
    node.node.parameters = nextParameters
    options.setErrorMessage(null)
    options.setStatusMessage(translate(includeGroupedFields ? 'workflowEditor.feedback.nodeParametersUpdated' : 'workflowEditor.feedback.imageParametersUpdated'))
  }

  return {
    nodeParameterFieldsForNode,
    isJsonParameter,
    isColorMapParameter,
    isStringParameter,
    isNumberParameter,
    isBooleanParameter,
    readNodeParameterTextValue,
    readNodeParameterBooleanValue,
    readNodeParameterEnumIndex,
    nodeParameterEnumOptions,
    updateNodeParameterFromTextEvent,
    updateNodeParameterFromNumberEvent,
    updateNodeParameterFromCheckboxEvent,
    updateNodeParameterFromEnumValue,
    readNodeParameterValue,
    updateNodeParameterValue: updateNodeParameter,
    updateNodeParametersByName,
    readNodeParameterJsonTextValue,
    updateNodeParameterJsonDraft,
    commitNodeParameterJsonDraft,
    commitPendingNodeParameterDrafts,
    hasPendingNodeParameterDrafts,
    applyExtensionParameters,
    resetNodeParameterJsonDrafts,
    nodeParameterJsonPlaceholder,
  }
}

export function applyMissingNodeParameterDefaults(node: WorkflowGraphNode, definition: NodeDefinition): WorkflowGraphNode {
  const defaultParameters = buildInitialNodeParameters(definition)
  const missingParameterNames = Object.keys(defaultParameters).filter((parameterName) => !Object.hasOwn(node.parameters, parameterName))
  if (missingParameterNames.length === 0) return node
  const normalizedParameters = { ...node.parameters }
  for (const parameterName of missingParameterNames) {
    normalizedParameters[parameterName] = defaultParameters[parameterName]
  }
  return {
    ...node,
    parameters: normalizedParameters,
  }
}

export function buildInitialNodeParameters(definition: NodeDefinition): WorkflowJsonObject {
  const nextParameters: WorkflowJsonObject = {}
  // 执行 Schema 是默认值的唯一来源；UI 元数据的 null 不能表示存在默认值。
  const schemaProperties = isWorkflowJsonObject(definition.parameter_schema) && isWorkflowJsonObject(definition.parameter_schema.properties)
    ? definition.parameter_schema.properties
    : null
  for (const [parameterName, propertySchema] of Object.entries(schemaProperties ?? {})) {
    if (!isWorkflowJsonObject(propertySchema) || !Object.hasOwn(propertySchema, 'default')) continue
    nextParameters[parameterName] = cloneWorkflowJsonValue(propertySchema.default)
  }
  return nextParameters
}

function readParameterSchema(definition: NodeDefinition, parameterName: string): WorkflowJsonObject | undefined {
  const properties = definition.parameter_schema.properties
  if (!isWorkflowJsonObject(properties)) return undefined
  const schema = properties[parameterName]
  return isWorkflowJsonObject(schema) ? schema : undefined
}

function buildComplexParameterDraftKey(node: WorkflowNodeParameterView, field: NodeParameterUiField): string {
  return `${node.node.node_id}:${field.parameter_name}`
}

function isJsonParameterValueCompatible(field: NodeParameterUiField, value: unknown): boolean {
  if (field.json_schema.type === 'array') return Array.isArray(value)
  if (field.json_schema.type === 'object') return Boolean(value && typeof value === 'object' && !Array.isArray(value))
  return true
}

function buildSchemaExampleValue(schema: unknown, keyHint = 'value'): unknown {
  if (!isWorkflowJsonObject(schema)) return undefined
  const enumValues = Array.isArray(schema.enum) ? schema.enum : null
  if (enumValues?.length) return enumValues[0]
  if ('default' in schema) return schema.default
  const schemaType = readDisplayText(schema.type)
  if (schemaType === 'object') {
    const properties = isWorkflowJsonObject(schema.properties) ? schema.properties : null
    if (!properties) return {}
    const sample: WorkflowJsonObject = {}
    let propertyCount = 0
    for (const [propertyName, propertySchema] of Object.entries(properties)) {
      if (propertyCount >= 4) break
      sample[propertyName] = buildSchemaExampleValue(propertySchema, propertyName) ?? buildSchemaFallbackValue(propertySchema, propertyName)
      propertyCount += 1
    }
    return sample
  }
  if (schemaType === 'array') {
    const itemSchema = isWorkflowJsonObject(schema.items) ? schema.items : null
    if (!itemSchema) return []
    return [buildSchemaExampleValue(itemSchema, keyHint) ?? buildSchemaFallbackValue(itemSchema, keyHint)]
  }
  return buildSchemaFallbackValue(schema, keyHint)
}

function buildSchemaFallbackValue(schema: unknown, keyHint: string): unknown {
  if (!isWorkflowJsonObject(schema)) return keyHint
  const schemaType = readDisplayText(schema.type)
  if (schemaType === 'integer' || schemaType === 'number') return 0
  if (schemaType === 'boolean') return true
  if (schemaType === 'array') return []
  if (schemaType === 'object') return {}
  if (keyHint === 'path') return 'field.path'
  if (keyHint === 'key') return 'column_key'
  if (keyHint === 'label') return 'Column Label'
  if (keyHint === 'title') return 'Preview Title'
  if (keyHint === 'caption') return 'Image'
  return keyHint
}

function areParameterValuesEqual(leftValue: unknown, rightValue: unknown): boolean {
  if (Object.is(leftValue, rightValue)) return true
  return String(leftValue) === String(rightValue)
}

function selectValueToString(value: WorkflowNodeParameterSelectValue): string {
  return typeof value === 'string' ? value : String(value ?? '')
}

function cloneWorkflowJsonValue<T>(value: T): T {
  if (value === undefined) return value
  return JSON.parse(JSON.stringify(value)) as T
}

function formatWorkflowJson(value: unknown): string {
  if (value === undefined) return ''
  return JSON.stringify(value, null, 2)
}

function isWorkflowJsonObject(value: unknown): value is WorkflowJsonObject {
  return Boolean(value && typeof value === 'object' && !Array.isArray(value))
}

function readDisplayText(value: unknown): string {
  return typeof value === 'string' && value.trim() ? value.trim() : ''
}
