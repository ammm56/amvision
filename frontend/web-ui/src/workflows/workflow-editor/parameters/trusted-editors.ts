/** 随前端发行的显式注册表；manifest 不能注入任意浏览器代码。 */
import PinLayoutEditor from '../../../../../../custom_nodes/connector_nodes/frontend/PinLayoutEditor.vue'
import MeasurementEditor from '../../../../../../custom_nodes/connector_nodes/frontend/MeasurementEditor.vue'
import WorkflowCalibrationPointsEditor from '../components/WorkflowCalibrationPointsEditor.vue'
import WorkflowLimitRulesEditor from '../components/WorkflowLimitRulesEditor.vue'
import type { Component } from 'vue'
import RoiEditor from '../../../../../../custom_nodes/metrology3d_nodes/frontend/RoiEditor.vue'
import GeometrySettingsEditor from '../../../../../../custom_nodes/metrology3d_nodes/frontend/GeometrySettingsEditor.vue'
import MeasurementSettingsEditor from '../../../../../../custom_nodes/metrology3d_nodes/frontend/MeasurementSettingsEditor.vue'
import BoundarySettingsEditor from '../../../../../../custom_nodes/metrology3d_nodes/frontend/BoundarySettingsEditor.vue'
import DimensionSettingsEditor from '../../../../../../custom_nodes/metrology3d_nodes/frontend/DimensionSettingsEditor.vue'
import RelationSettingsEditor from '../../../../../../custom_nodes/metrology3d_nodes/frontend/RelationSettingsEditor.vue'
import DeviationSettingsEditor from '../../../../../../custom_nodes/metrology3d_nodes/frontend/DeviationSettingsEditor.vue'
import DenoiseSettingsEditor from '../../../../../../custom_nodes/metrology3d_nodes/frontend/DenoiseSettingsEditor.vue'
import ResampleSettingsEditor from '../../../../../../custom_nodes/metrology3d_nodes/frontend/ResampleSettingsEditor.vue'
import NormalsSettingsEditor from '../../../../../../custom_nodes/metrology3d_nodes/frontend/NormalsSettingsEditor.vue'
import PoseSettingsEditor from '../../../../../../custom_nodes/metrology3d_nodes/frontend/PoseSettingsEditor.vue'
import RegistrationSettingsEditor from '../../../../../../custom_nodes/metrology3d_nodes/frontend/RegistrationSettingsEditor.vue'
import RasterSettingsEditor from '../../../../../../custom_nodes/metrology3d_nodes/frontend/RasterSettingsEditor.vue'
import SiteSettingsEditor from '../../../../../../custom_nodes/metrology3d_nodes/frontend/SiteSettingsEditor.vue'
import ProfileSettingsEditor from '../../../../../../custom_nodes/metrology3d_nodes/frontend/ProfileSettingsEditor.vue'
import HeightMapSettingsEditor from '../../../../../../custom_nodes/metrology3d_nodes/frontend/HeightMapSettingsEditor.vue'
import CloudFileSettingsEditor from '../../../../../../custom_nodes/metrology3d_nodes/frontend/CloudFileSettingsEditor.vue'
import PlaneSupportEditor from '../../../../../../custom_nodes/metrology3d_nodes/frontend/PlaneSupportEditor.vue'
import CloudDataSettingsEditor from '../../../../../../custom_nodes/metrology3d_nodes/frontend/CloudDataSettingsEditor.vue'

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
