/** 工作台内建表单。节点包贡献由 WorkflowNodeExtension 按目录优先解析。 */
import { defineAsyncComponent } from 'vue'
import type { NodeDefinition } from '../types'

const limits = defineAsyncComponent(() => import('../components/WorkflowLimitRulesEditor.vue'))
const calibration = defineAsyncComponent(() => import('../components/WorkflowCalibrationPointsEditor.vue'))

export function isCalibrationDefinition(definition: NodeDefinition | null) {
  if (!definition) return false
  const properties = definition.parameter_schema.properties as Record<string, { type?: string; items?: { properties?: object } }> | undefined
  if (!properties || !['image_width', 'image_height', 'plane_id', 'model', 'unit', 'max_validation_error']
    .every(key => Object.hasOwn(properties, key))) return false
  return ['control_points', 'validation_points'].every(key => {
    const field = properties[key]
    const fields = field?.items?.properties
    return field?.type === 'array' && !!fields && Object.hasOwn(fields, 'image') && Object.hasOwn(fields, 'world')
  })
}

export function builtinEditor(definition: NodeDefinition | null, field: string) {
  if (definition?.node_type_id === 'core.rule.check-limits' && field === 'rules') return limits
  if (['control_points', 'validation_points'].includes(field) && isCalibrationDefinition(definition)) return calibration
}
