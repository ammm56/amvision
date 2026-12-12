/** 随前端发行的显式注册表；manifest 不能注入任意浏览器代码。 */
import { defineAsyncComponent, type Component } from 'vue'

const PinLayoutEditor = defineAsyncComponent(() => import('../../../../../../custom_nodes/connector_nodes/frontend/PinLayoutEditor.vue'))
const MeasurementEditor = defineAsyncComponent(() => import('../../../../../../custom_nodes/connector_nodes/frontend/MeasurementEditor.vue'))
const WorkflowCalibrationPointsEditor = defineAsyncComponent(() => import('../components/WorkflowCalibrationPointsEditor.vue'))
const WorkflowLimitRulesEditor = defineAsyncComponent(() => import('../components/WorkflowLimitRulesEditor.vue'))
const RoiEditor = defineAsyncComponent(() => import('../../../../../../custom_nodes/metrology3d_nodes/frontend/RoiEditor.vue'))
const GeometrySettingsEditor = defineAsyncComponent(() => import('../../../../../../custom_nodes/metrology3d_nodes/frontend/GeometrySettingsEditor.vue'))
const MeasurementSettingsEditor = defineAsyncComponent(() => import('../../../../../../custom_nodes/metrology3d_nodes/frontend/MeasurementSettingsEditor.vue'))
const BoundarySettingsEditor = defineAsyncComponent(() => import('../../../../../../custom_nodes/metrology3d_nodes/frontend/BoundarySettingsEditor.vue'))
const DimensionSettingsEditor = defineAsyncComponent(() => import('../../../../../../custom_nodes/metrology3d_nodes/frontend/DimensionSettingsEditor.vue'))
const RelationSettingsEditor = defineAsyncComponent(() => import('../../../../../../custom_nodes/metrology3d_nodes/frontend/RelationSettingsEditor.vue'))
const DeviationSettingsEditor = defineAsyncComponent(() => import('../../../../../../custom_nodes/metrology3d_nodes/frontend/DeviationSettingsEditor.vue'))
const DenoiseSettingsEditor = defineAsyncComponent(() => import('../../../../../../custom_nodes/metrology3d_nodes/frontend/DenoiseSettingsEditor.vue'))
const ResampleSettingsEditor = defineAsyncComponent(() => import('../../../../../../custom_nodes/metrology3d_nodes/frontend/ResampleSettingsEditor.vue'))
const NormalsSettingsEditor = defineAsyncComponent(() => import('../../../../../../custom_nodes/metrology3d_nodes/frontend/NormalsSettingsEditor.vue'))
const PoseSettingsEditor = defineAsyncComponent(() => import('../../../../../../custom_nodes/metrology3d_nodes/frontend/PoseSettingsEditor.vue'))
const RegistrationSettingsEditor = defineAsyncComponent(() => import('../../../../../../custom_nodes/metrology3d_nodes/frontend/RegistrationSettingsEditor.vue'))
const RasterSettingsEditor = defineAsyncComponent(() => import('../../../../../../custom_nodes/metrology3d_nodes/frontend/RasterSettingsEditor.vue'))
const SiteSettingsEditor = defineAsyncComponent(() => import('../../../../../../custom_nodes/metrology3d_nodes/frontend/SiteSettingsEditor.vue'))
const ProfileSettingsEditor = defineAsyncComponent(() => import('../../../../../../custom_nodes/metrology3d_nodes/frontend/ProfileSettingsEditor.vue'))
const HeightMapSettingsEditor = defineAsyncComponent(() => import('../../../../../../custom_nodes/metrology3d_nodes/frontend/HeightMapSettingsEditor.vue'))
const CloudFileSettingsEditor = defineAsyncComponent(() => import('../../../../../../custom_nodes/metrology3d_nodes/frontend/CloudFileSettingsEditor.vue'))
const PlaneSupportEditor = defineAsyncComponent(() => import('../../../../../../custom_nodes/metrology3d_nodes/frontend/PlaneSupportEditor.vue'))
const CloudDataSettingsEditor = defineAsyncComponent(() => import('../../../../../../custom_nodes/metrology3d_nodes/frontend/CloudDataSettingsEditor.vue'))

const editors: Record<string, Component> = { 'core.rule.check-limits:rules':WorkflowLimitRulesEditor, 'custom.connector.pin-array-locate:layout': PinLayoutEditor, 'custom.connector.measure:items': MeasurementEditor,
  'custom.opencv.planar-calibrate:control_points':WorkflowCalibrationPointsEditor, 'custom.opencv.planar-calibrate:validation_points':WorkflowCalibrationPointsEditor }
export function trustedParameterEditor(nodeType: string, parameter: string): Component | undefined {
  if(nodeType==='custom.metrology3d.filter-valid'&&['finite_fields','sentinels'].includes(parameter)||nodeType==='custom.metrology3d.cloud-preview'&&parameter==='color')return CloudDataSettingsEditor
  if(nodeType==='custom.metrology3d.fit-plane'&&['support','settings'].includes(parameter))return PlaneSupportEditor
  if(nodeType==='custom.metrology3d.read-cloud'&&parameter==='file_options')return CloudFileSettingsEditor
  if(nodeType==='custom.metrology3d.measure-deviation'&&parameter==='settings')return DeviationSettingsEditor
  if(nodeType==='custom.metrology3d.measure-relation'&&parameter==='settings')return RelationSettingsEditor
  if(nodeType==='custom.metrology3d.cloud-to-height-map'&&parameter==='settings')return HeightMapSettingsEditor
  if(nodeType==='custom.metrology3d.profiles-to-cloud'&&parameter==='settings')return ProfileSettingsEditor
  if(nodeType==='custom.metrology3d.raster-to-cloud'&&parameter==='settings')return RasterSettingsEditor
  if(parameter==='settings'&&['array-sites','local-protrusions','array-offsets','local-height-integral','sampled-flatness','terminal-coplanarity','surface-sections'].some(k=>nodeType==='custom.metrology3d.'+k))return SiteSettingsEditor
  if(nodeType==='custom.metrology3d.register-cloud'&&parameter==='settings')return RegistrationSettingsEditor
  if(['custom.metrology3d.invert-pose','custom.metrology3d.compose-pose'].includes(nodeType)&&parameter==='settings')return PoseSettingsEditor
  if(nodeType==='custom.metrology3d.estimate-normals'&&parameter==='settings')return NormalsSettingsEditor
  if(nodeType==='custom.metrology3d.resample-cloud'&&parameter==='settings')return ResampleSettingsEditor
  if(nodeType==='custom.metrology3d.denoise-cloud'&&parameter==='settings')return DenoiseSettingsEditor
  if(['custom.metrology3d.measure-extents','custom.metrology3d.measure-edge-pair','custom.metrology3d.measure-hole','custom.metrology3d.measure-arc'].includes(nodeType)&&parameter==='settings')return DimensionSettingsEditor
  if(['custom.metrology3d.extract-boundary','custom.metrology3d.fit-line','custom.metrology3d.fit-circle'].includes(nodeType)&&parameter==='settings')return BoundarySettingsEditor
  if(nodeType==='custom.metrology3d.crop-roi'&&parameter==='source')return RoiEditor
  if(['custom.metrology3d.fit-plane','custom.metrology3d.build-frame'].includes(nodeType)&&parameter==='settings')return GeometrySettingsEditor
  if(['custom.metrology3d.height-query','custom.metrology3d.measure-step'].includes(nodeType)&&parameter==='settings')return MeasurementSettingsEditor
  return editors[`${nodeType}:${parameter}`]
}
