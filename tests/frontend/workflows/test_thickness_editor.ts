import {afterEach,expect,it,vi} from 'vitest'
import {ref} from 'vue'
import {mount,flushPromises} from '@vue/test-utils'
import {createI18n} from 'vue-i18n'
import MeasurementSettingsEditor from '../../../custom_nodes/metrology3d_nodes/frontend/MeasurementSettingsEditor.vue'
import ThicknessSettingsForm from '../../../custom_nodes/metrology3d_nodes/frontend/ThicknessSettingsForm.vue'
import RoiForm from '../../../custom_nodes/metrology3d_nodes/frontend/RoiForm.vue'
import CloudPreviewSelector from '../../../custom_nodes/metrology3d_nodes/frontend/CloudPreviewSelector.vue'
import {measurementIssues,measurementMetrics,measurementRecipeValidator,measurementNumericItems} from '../../../custom_nodes/metrology3d_nodes/frontend/measurement-form'
import {thicknessSideMetrics} from '../../../custom_nodes/metrology3d_nodes/frontend/thickness-form'
import {boundaryRecipeValidator,newBoundarySettings} from '../../../custom_nodes/metrology3d_nodes/frontend/boundary-form'
import {normalizeLimitRule} from '@/workflows/workflow-editor/parameters/limit-rules'
import {chooseSelect,selectWithOption} from './select-control'
import type {WorkflowGraphNode} from '@/workflows/workflow-editor/types'
import {copy,object} from '../../../custom_nodes/metrology3d_nodes/frontend/form'
import {parameterCloudPreviewsKey,parameterPreviewStateKey} from '@/workflows/workflow-editor/parameters/editor-context'
vi.mock('@/workflows/workflow-editor/point-cloud/CloudViewer.vue',()=>({default:{name:'ThicknessTestViewer',props:['payload','editRois'],emits:['roi-change'],template:'<div></div>'}}))

const region=(name:string)=>({roi_id:name,rois:[{roi_id:name,frame_id:'fixture',length_unit:'mm',kind:'box',geometry:{center:[0,0,0],size:[2,2,1],rotation:[[1,0,0],[0,1,0],[0,0,1]]}}]})
function settings(){return {kind:'local-thickness',local_sampling:{kind:'core'},item_id:'t',frame_id:'fixture',length_unit:'mm',axis_origin:[0,0,0],axis_direction:[1,0,0],core:region('core'),support_radius:2,reference_policy:{kind:'measured-support'},quality_policy:{policy_id:'support',policy_version:1,rules:measurementMetrics(false,'mm').filter(m=>m.item_id.startsWith('reference_')).map(m=>normalizeLimitRule({...m,...(m.item_id.endsWith('count')?{lower:3}:m.item_id.endsWith('covered')?{lower:1}:m.item_id.endsWith('cosine')?{lower:.1}:{upper:2})}))},side_quality_policy:{policy_id:'sides',policy_version:1,rules:thicknessSideMetrics('mm').map(m=>normalizeLimitRule({...m,...(m.item_id.endsWith('count')?{lower:3}:{upper:.01})}))},windows:['w0','w1'].map((window_id,i)=>({window_id,interval:[i,i+1],side_a:region('a'),side_b:region('b'),plane_fit:{feature_id:window_id,positive_normal:[0,0,1],min_orientation_cosine:.5,algorithm:{kind:'svd'},quality_policy:{policy_id:window_id,policy_version:1,rules:['inlier_count','tangent_ratio','normal_gap','rms','max_residual'].map(item_id=>normalizeLimitRule({item_id,unit:['rms','max_residual'].includes(item_id)?'mm':'1',...(['rms','max_residual'].includes(item_id)?{upper:.01}:{lower:item_id==='inlier_count'?3:.1})}))}}}))}}
const wrappers:ReturnType<typeof mount>[]=[]
afterEach(()=>{wrappers.forEach(w=>w.unmount());wrappers.length=0;document.body.innerHTML=''})
function editor(){const p=settings(),w=mount(MeasurementSettingsEditor,{props:{modelValue:p,nodeType:'custom.metrology3d.measure-step'},attachTo:document.body,global:{plugins:[createI18n({legacy:false,locale:'en-US'})]}});wrappers.push(w);return {p,w}}
const button=(text:string)=>[...document.querySelectorAll('button')].find(b=>b.textContent?.trim()===text)!
it('keeps half-height region edits separate from the complete core and cancels safely',async()=>{
  const {p,w}=editor();await w.get('button').trigger('click');await flushPromises()
  await chooseSelect(selectWithOption(w,'region'),'region');await flushPromises()
  expect(button('Apply').disabled).toBe(true)
  const form=w.getComponent(ThicknessSettingsForm)
  expect(object(form.props('modelValue').local_sampling).kind).toBe('region')
  expect(form.props('modelValue').core).toEqual(p.core)
  await chooseSelect(selectWithOption(w,'local_sampling'),'core');await flushPromises()
  expect(w.getComponent(CloudPreviewSelector).props('localRegion')).toEqual(p.core)
  button('Cancel').click();await flushPromises()
  expect(p.local_sampling).toEqual({kind:'core'})
  expect(w.emitted('update:modelValue')).toBeUndefined()
})
it('selects the overall statistic without changing local half-height sampling',async()=>{
  const {w}=editor();await w.get('button').trigger('click');await flushPromises()
  await chooseSelect(selectWithOption(w,'raster-row-medians'),'raster-row-medians');await flushPromises()
  const p=w.getComponent(ThicknessSettingsForm).props('modelValue')
  expect(p.core_statistic).toBe('raster-row-medians')
  expect(p.local_sampling).toEqual({kind:'core'})
  expect(measurementIssues(false,{...p,core_statistic:'unknown'})).toContain('core_statistic')
  expect(button('Apply').disabled).toBe(false)
})
it('does not reuse window thickness as an old two-plane contour ratio',()=>{
  const p=newBoundarySettings('extract-boundary')
  p.method={kind:'pose-contour',reference_feature_id:'datum',height:{kind:'measurement-ratio',item_id:'t',reference_feature_id:'datum',target_feature_id:'top',ratio:.5,order:'target-above'},numeric_tolerance:.0001}
  const node={node_id:'edge',node_type_id:'custom.metrology3d.extract-boundary',parameters:{settings:p}} as unknown as WorkflowGraphNode
  const issues=boundaryRecipeValidator(node,{evidence:[{nodeId:'t',nodeTypeId:'custom.metrology3d.measure-step',parameters:{settings:settings()}}]},false)
  expect(issues).toContain('Window thickness is not a two-plane contour ratio source')
})
it('validates contiguous windows, complete independent quality and exclusive input',()=>{
  const p=settings();expect(measurementIssues(false,p)).toEqual([])
  const node={node_id:'t',node_type_id:'custom.metrology3d.measure-step',parameters:{settings:p}} as unknown as WorkflowGraphNode
  const source={nodeId:'cloud',nodeTypeId:'custom.metrology3d.filter-valid',parameters:{}}
  expect(measurementRecipeValidator(node,{target:[source]},false)).toEqual([])
  expect(measurementRecipeValidator(node,{target:[source],reference:[source]},false)).toContain('Local thickness requires only one target cloud input')
  expect(measurementNumericItems({nodeId:'t',nodeTypeId:node.node_type_id,parameters:node.parameters})).toEqual([{item_id:'t',unit:'mm'}])
  p.windows[1]!.interval=[1.1,2];expect(measurementIssues(false,p).some(s=>s.includes('intervals'))).toBe(true)
  p.windows[1]!.interval=[1,2];p.side_quality_policy.rules[0]!.lower=null;expect(measurementIssues(false,p).some(s=>s.includes('side quality'))).toBe(true)
})
it('edits the selected ROI locally, cancels and applies without mutating the old recipe',async()=>{
  const {p,w}=editor();await w.get('button').trigger('click');await flushPromises()
  expect(w.findComponent(ThicknessSettingsForm).exists()).toBe(true)
  expect(w.getComponent(CloudPreviewSelector).props('allowedPorts')).toEqual(['target'])
  expect(w.getComponent(CloudPreviewSelector).props('localRegion')).toEqual(p.core)
  await chooseSelect(selectWithOption(w,'side_a'),'side_a')
  const roi=w.getComponent(RoiForm),draft=copy(roi.props('modelValue'))
  object(object(draft.roi).geometry).center=[3,4,5]
  roi.vm.$emit('update:modelValue',draft);await flushPromises()
  expect(p.windows[0]!.side_a.rois[0]!.geometry.center).toEqual([0,0,0])
  const selected=object(w.getComponent(CloudPreviewSelector).props('localRegion'))
  expect(object(object((selected.rois as unknown[])[0]).geometry).center).toEqual([3,4,5])
  button('Cancel').click();await flushPromises();expect(w.emitted('update:modelValue')).toBeUndefined()
  await w.get('button').trigger('click');await flushPromises();button('Apply').click();await flushPromises()
  expect(w.emitted('update:modelValue')?.[0]?.[0]).toEqual(p)
})
it('requires explicit parameters for a new window and does not carry thickness fields into another method',async()=>{
  const {w}=editor();await w.get('button').trigger('click');await flushPromises()
  document.querySelector<HTMLButtonElement>('[aria-label="Add window"]')!.click();await flushPromises()
  expect(button('Apply').disabled).toBe(true)
  document.querySelector<HTMLButtonElement>('[aria-label="Remove window"]')!.click();await flushPromises()
  expect(button('Apply').disabled).toBe(false)
  await chooseSelect(selectWithOption(w,'roi-statistic'),'roi-statistic')
  expect(w.findComponent(ThicknessSettingsForm).exists()).toBe(false)
  expect(button('Apply').disabled).toBe(true)
  expect(w.getComponent(CloudPreviewSelector).props('allowedPorts')).toBeUndefined()
})
it('invalidates nested editing on source or task changes without emitting stale parameters',async()=>{
  const {w}=editor();await w.get('button').trigger('click');await flushPromises()
  await w.setProps({inputSources:{target:[]}});expect(document.querySelector('[role=dialog]')).toBeNull()
  await w.get('button').trigger('click');await w.setProps({modelValue:{...settings(),item_id:'other'}})
  expect(document.querySelector('[role=dialog]')).toBeNull();expect(w.emitted('update:modelValue')).toBeUndefined()
})
it('rejects wrong-space and late ROI changes while preserving the selected window draft',async()=>{
  const p=settings(),state=ref({runId:'one',succeeded:true})
  const payload={spatial:{frame_id:'fixture',length_unit:'mm'}},views=[{id:'view',label:'Input',projectId:'p',payload}]
  const w=mount(MeasurementSettingsEditor,{props:{modelValue:p,nodeType:'custom.metrology3d.measure-step'},attachTo:document.body,global:{plugins:[createI18n({legacy:false,locale:'en-US'})],provide:{[parameterCloudPreviewsKey as symbol]:()=>views,[parameterPreviewStateKey as symbol]:()=>state.value}}});wrappers.push(w)
  await w.get('button').trigger('click');await chooseSelect(selectWithOption(w,'view'),'view');await flushPromises()
  const cloud=w.getComponent({name:'ThicknessTestViewer'})
  const original=p.core.rois[0]!,changed={...copy(original),geometry:{...copy(original.geometry),center:[.5,0,0]}}
  cloud.vm.$emit('roi-change',{...changed,frame_id:'foreign'});await flushPromises()
  expect(w.getComponent(CloudPreviewSelector).props('localRegion')).toEqual(p.core)
  cloud.vm.$emit('roi-change',changed);await flushPromises()
  expect(object(w.getComponent(CloudPreviewSelector).props('localRegion')).rois).toEqual([changed])
  state.value={runId:'two',succeeded:false};await flushPromises()
  cloud.vm.$emit('roi-change',original);await flushPromises()
  expect(object(w.getComponent(CloudPreviewSelector).props('localRegion')).rois).toEqual([changed])
  expect(p.core.rois[0]).toEqual(original)
})
