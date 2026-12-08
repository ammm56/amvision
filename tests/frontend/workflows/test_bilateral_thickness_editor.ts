import {afterEach,expect,it,vi} from 'vitest'
import {mount,flushPromises} from '@vue/test-utils'
import {createI18n} from 'vue-i18n'
import MeasurementSettingsEditor from '../../../custom_nodes/metrology3d_nodes/frontend/MeasurementSettingsEditor.vue'
import ThicknessSettingsForm from '../../../custom_nodes/metrology3d_nodes/frontend/ThicknessSettingsForm.vue'
import BilateralWindowForm from '../../../custom_nodes/metrology3d_nodes/frontend/BilateralWindowForm.vue'
import ThicknessContourForm from '../../../custom_nodes/metrology3d_nodes/frontend/ThicknessContourForm.vue'
import EvaluationEditor from '../../../custom_nodes/metrology3d_nodes/frontend/EvaluationEditor.vue'
import GeometrySettingsForm from '../../../custom_nodes/metrology3d_nodes/frontend/GeometrySettingsForm.vue'
import {measurementIssues,measurementRecipeValidator} from '../../../custom_nodes/metrology3d_nodes/frontend/measurement-form'
import {thicknessContourConnections,thicknessContourIssues,thicknessContourSources} from '../../../custom_nodes/metrology3d_nodes/frontend/thickness-contour-form'
import {copy,object} from '../../../custom_nodes/metrology3d_nodes/frontend/form'
import {chooseSelect,selectWithOption} from './select-control'
const {readFileSync}=await vi.importActual<{readFileSync:(path:string,encoding:'utf8')=>string}>('node:fs')
const {env}=await vi.importActual<{env:Record<string,string|undefined>}>('node:process')
const folder=env.AMVISION_BILATERAL_FORM_DIR
const data=()=>JSON.parse(readFileSync(`${folder}/parameters.json`,'utf8'))
vi.mock('@/workflows/workflow-editor/point-cloud/CloudViewer.vue',()=>({default:{template:'<div />'}}))
const wrappers:ReturnType<typeof mount>[]=[]
afterEach(()=>{wrappers.forEach(w=>w.unmount());wrappers.length=0;document.body.innerHTML=''})
const button=(name:string)=>[...document.querySelectorAll('button')].find(b=>b.textContent?.trim()===name)!
function editor(){const p=data().thickness,w=mount(MeasurementSettingsEditor,{props:{modelValue:p,nodeType:'custom.metrology3d.measure-step'},attachTo:document.body,global:{plugins:[createI18n({legacy:false,locale:'en-US'})]}});wrappers.push(w);return {p,w}}
it.skipIf(!folder)('accepts the backend bilateral contract and rejects incompatible wiring',()=>{
  const p=data().thickness,node={node_type_id:'custom.metrology3d.measure-step',parameters:{settings:p}} as never
  expect(measurementIssues(false,p)).toEqual([])
  expect(measurementRecipeValidator(node,{target:[{nodeId:'c',nodeTypeId:'custom.metrology3d.filter-valid',parameters:{}}]},false)).toEqual([])
  expect(measurementRecipeValidator(node,{target:[]},false)).not.toEqual([])
})
it.skipIf(!folder).each(['binding','algorithm','evaluation','anchor','radius','extension','quality','gap','duplicate','obsolete'])('rejects bilateral %s misconfiguration',change=>{
  const p=data().thickness,w=p.windows[0]
  if(change==='binding')w.datum.side_a.feature_id='foreign'
  else if(change==='algorithm')w.plane_fit_a.algorithm={kind:'ransac-svd'}
  else if(change==='evaluation')w.datum.evaluation.origin[0]=1
  else if(change==='anchor')w.datum.side_a.u=w.datum.side_b.u
  else if(change==='radius')w.datum.side_a.support_radius=null
  else if(change==='extension')w.datum.side_b.reference_policy={kind:'plane-extension'}
  else if(change==='quality')w.datum.side_b.quality_policy.rules=[]
  else if(change==='gap')w.interval[1]-=.1
  else if(change==='duplicate')p.windows[1].plane_fit_a.feature_id=w.plane_fit_a.feature_id
  else p.support_radius=5
  expect(measurementIssues(false,p).length).toBeGreaterThan(0)
})
it.skipIf(!folder)('edits A/B independently and shares evaluation without mutating saved parameters',async()=>{
  const {p,w}=editor(),before=JSON.stringify(p)
  await w.get('button').trigger('click');await flushPromises()
  expect(button('Apply').disabled).toBe(false)
  expect(document.querySelector('select')).toBeNull()
  const panel=w.findComponent(BilateralWindowForm),plane=panel.getComponent(GeometrySettingsForm)
  expect(plane.props('svdOnly')).toBe(true)
  plane.vm.$emit('update:modelValue',{...copy(plane.props('modelValue')),feature_id:'new-a'});await flushPromises()
  let settings=object(w.getComponent(ThicknessSettingsForm).props('modelValue'))
  let first=object((settings.windows as unknown[])[0])
  expect(object(object(first.datum).side_a).feature_id).toBe('new-a')
  await chooseSelect(selectWithOption(panel,'b'),'b')
  expect(panel.getComponent(GeometrySettingsForm).props('modelValue')).toEqual(p.windows[0].plane_fit_b)
  const e=w.getComponent(EvaluationEditor),evaluation=copy(e.props('modelValue')) as Record<string,unknown>
  evaluation.origin=[1,0,0];e.vm.$emit('update:modelValue',evaluation);await flushPromises()
  settings=object(w.getComponent(ThicknessSettingsForm).props('modelValue'))
  expect((settings.windows as unknown[]).every(win=>JSON.stringify(object(object(win).datum).evaluation)===JSON.stringify(evaluation))).toBe(true)
  button('Cancel').click();await flushPromises()
  expect(w.emitted('update:modelValue')).toBeUndefined();expect(JSON.stringify(p)).toBe(before)
})
it.skipIf(!folder)('keeps new windows incomplete and discards foreign method fields on switching',async()=>{
  const {w}=editor();await w.get('button').trigger('click');await flushPromises()
  document.querySelector<HTMLButtonElement>('[aria-label="Add window"]')!.click();await flushPromises()
  expect(button('Apply').disabled).toBe(true)
  document.querySelector<HTMLButtonElement>('[aria-label="Remove window"]')!.click();await flushPromises()
  expect(button('Apply').disabled).toBe(false)
  await chooseSelect(selectWithOption(w,'local-thickness'),'local-thickness')
  const p=object(w.getComponent(ThicknessSettingsForm).props('modelValue'))
  expect(p.kind).toBe('local-thickness');expect(object((p.windows as unknown[])[0]).datum).toBeUndefined()
  expect(button('Apply').disabled).toBe(true)
  await chooseSelect(selectWithOption(w,'bilateral-thickness'),'bilateral-thickness')
  expect(object(w.getComponent(ThicknessSettingsForm).props('modelValue')).axis_origin).toBeUndefined()
  await w.setProps({inputSources:{target:[]}});expect(document.querySelector('[role="dialog"]')).toBeNull()
})
it.skipIf(!folder)('checks the same evaluation, half-height method and explicit residual limit',()=>{
  const d=data(),source={nodeId:'t',nodeTypeId:'custom.metrology3d.measure-step',parameters:{settings:d.thickness}},sources={evidence:[source],features:[source]}
  expect(thicknessContourSources(sources)).toHaveLength(1)
  expect(thicknessContourConnections(d.boundary,sources,false)).toEqual([])
  expect(thicknessContourIssues(d.boundary.method.source,d.boundary.evaluation)).toEqual([])
  delete d.boundary.method.source.scalar
  expect(thicknessContourConnections(d.boundary,sources,false)).toContain('Half-height method must match the connected thickness method')
  d.boundary.method.source.scalar={max_half_height_residual:null}
  expect(thicknessContourIssues(d.boundary.method.source,d.boundary.evaluation)).toContain('half height / residual limit')
  d.boundary.evaluation.origin=[1,0,0]
  expect(thicknessContourConnections(d.boundary,sources,false)).toContain('Bilateral half height requires the thickness evaluation and +N direction')
})
it.skipIf(!folder)('selects a bilateral source with explicit empty limit and clears old check bands',async()=>{
  const d=data(),w=mount(ThicknessContourForm,{props:{modelValue:d.boundary.method.source,selected:0,sources:[d.thickness]},global:{plugins:[createI18n({legacy:false,locale:'en-US'})]}});wrappers.push(w)
  await chooseSelect(selectWithOption(w,'plane'),'plane')
  const update=w.emitted('update:modelValue')!.at(-1)![0] as Record<string,unknown>
  expect(update.scalar).toBeUndefined()
  await w.setProps({modelValue:update})
  await chooseSelect(selectWithOption(w,'bilateral'),'bilateral')
  const next=w.emitted('update:modelValue')!.at(-1)![0] as Record<string,unknown>
  expect(next.scalar).toEqual({max_half_height_residual:null});expect(next.direction).toEqual([0,0,1])
  const evaluation=w.emitted('evaluation')!.at(-1)![0]
  expect(evaluation).toEqual(d.thickness.windows[0].datum.evaluation)
  expect(evaluation).not.toBe(d.thickness.windows[0].datum.evaluation)
})
