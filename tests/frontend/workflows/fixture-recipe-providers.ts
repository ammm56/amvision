/** 仅供包内源码的单元测试使用。 */
import { connectorNumericItems } from '../../../custom_nodes/connector_nodes/frontend/numeric-items'
import { connectorRecipeValidator } from '../../../custom_nodes/connector_nodes/frontend/recipe-validation'
import type { NumericItemProviders } from '@/workflows/workflow-editor/parameters/static-numeric-items'
import type { RecipeValidator } from '@/workflows/workflow-editor/parameters/recipe-validation'
import {geometryRecipeValidator} from '../../../custom_nodes/metrology3d_nodes/frontend/recipe-validation'
import {measurementNumericItems,measurementRecipeValidator} from '../../../custom_nodes/metrology3d_nodes/frontend/measurement-form'
import {boundaryRecipeValidator} from '../../../custom_nodes/metrology3d_nodes/frontend/boundary-form'
import {dimensionNumericItems,dimensionRecipeValidator} from '../../../custom_nodes/metrology3d_nodes/frontend/dimension-form'
import {relationNumericItems,relationRecipeValidator} from '../../../custom_nodes/metrology3d_nodes/frontend/relation-form'
import {deviationNumericItems,deviationRecipeValidator} from '../../../custom_nodes/metrology3d_nodes/frontend/deviation-form'

export const trustedNumericItemProviders:NumericItemProviders={
  'custom.metrology3d.measure-deviation':deviationNumericItems,
  'custom.metrology3d.measure-relation':relationNumericItems,
  'custom.metrology3d.measure-extents':dimensionNumericItems,
  'custom.metrology3d.measure-edge-pair':dimensionNumericItems,
  'custom.metrology3d.measure-hole':dimensionNumericItems,
  'custom.metrology3d.measure-arc':dimensionNumericItems,
  'custom.metrology3d.height-query':measurementNumericItems,
  'custom.metrology3d.measure-step':measurementNumericItems,
  'custom.connector.measure':connectorNumericItems,
  'custom.connector.pin-array-locate':connectorNumericItems,
}
export const trustedRecipeValidators:Readonly<Record<string,RecipeValidator>>={
  'custom.metrology3d.measure-deviation':deviationRecipeValidator,
  'custom.metrology3d.measure-relation':relationRecipeValidator,
  'custom.metrology3d.measure-extents':dimensionRecipeValidator,
  'custom.metrology3d.measure-edge-pair':dimensionRecipeValidator,
  'custom.metrology3d.measure-hole':dimensionRecipeValidator,
  'custom.metrology3d.measure-arc':dimensionRecipeValidator,
  'custom.metrology3d.extract-boundary':boundaryRecipeValidator,
  'custom.metrology3d.fit-line':boundaryRecipeValidator,
  'custom.metrology3d.fit-circle':boundaryRecipeValidator,
  'custom.metrology3d.height-query':measurementRecipeValidator,
  'custom.metrology3d.measure-step':measurementRecipeValidator,
  'custom.metrology3d.crop-roi':geometryRecipeValidator,
  'custom.metrology3d.fit-plane':geometryRecipeValidator,
  'custom.metrology3d.build-frame':geometryRecipeValidator,
  'custom.connector.measure':connectorRecipeValidator,
  'custom.connector.pin-array-locate':connectorRecipeValidator,
}
