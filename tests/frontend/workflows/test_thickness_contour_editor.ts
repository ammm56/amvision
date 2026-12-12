import {afterEach,expect,it,vi} from 'vitest'
import {flushPromises,mount} from '@vue/test-utils'
import {createI18n} from 'vue-i18n'
import BoundarySettingsEditor from '../../../custom_nodes/metrology3d_nodes/frontend/BoundarySettingsEditor.vue'
import ThicknessContourForm from '../../../custom_nodes/metrology3d_nodes/frontend/ThicknessContourForm.vue'
import {newBoundaryMethod,newBoundarySettings,boundaryRecipeValidator} from '../../../custom_nodes/metrology3d_nodes/frontend/boundary-form'
import {newThicknessContourSource,newThicknessSeam,thicknessContourIssues,thicknessContourConnections} from '../../../custom_nodes/metrology3d_nodes/frontend/thickness-contour-form'
import {selectWithOption,chooseSelect} from './select-control'
import type {ParameterEditorSources} from '@/workflows/workflow-editor/parameters/editor-context'
vi.mock('@/workflows/workflow-editor/point-cloud/CloudViewer.vue',()=>({default:{template:'<div />'}}))
afterEach(()=>{document.body.innerHTML='';vi.clearAllMocks()})
const evaluation={frame_id:'fixture',length_unit:'mm',origin:[0,0,0],rotation:[[1,0,0],[0,1,0],[0,0,1]]}
const sourceNode={nodeId:'t',nodeTypeId:'custom.metrology3d.measure-step',parameters:{settings:{kind:'local-thickness',item_id:'t',windows:[{window_id:'w0'},{window_id:'w1'}]}}}
const sources:ParameterEditorSources={evidence:[{...sourceNode,outputPort:'evidence'}],features:[{...sourceNode,outputPort:'features'}]}
function form(){return {...newBoundarySettings('extract-boundary'),evaluation,method:{...newBoundaryMethod('local-half-height'),numeric_tolerance:null,source:{...newThicknessContourSource(evaluation),thickness_item_id:'t',direction:[0,0,1],seams:[{...newThicknessSeam(),seam_id:'s',left_window_id:'w0',right_window_id:'w1',max_half_height_difference:null}]}}}}

it('never inserts numeric defaults and validates full window adjacency',()=>{
  const p=form()
  expect(p.method.numeric_tolerance).toBeNull()
  expect(p.method.source.seams[0]!.max_half_height_difference).toBeNull()
  expect(thicknessContourIssues(p.method.source,evaluation)).not.toEqual([])
  expect(thicknessContourConnections(p,sources,true)).toEqual([])
  p.method.source.seams=[]
  expect(thicknessContourConnections(p,sources,true)).toContain('检查带必须按顺序覆盖全部相邻窗界')
})
it('rejects wrong evidence method, repeated input and unrelated window datums',()=>{
  const p=form()
  for(const bad of [
    {...sources,evidence:[sources.evidence![0]!,sources.evidence![0]!] },
    {...sources,features:[{...sources.features![0]!,nodeId:'other'}]},
    {...sources,pose:[{...sources.features![0]!,outputPort:'pose'}]},
    {...sources,evidence:[{...sources.evidence![0]!,parameters:{settings:{kind:'directional'}}}]},
  ])expect(thicknessContourConnections(p,bad,true).length).toBeGreaterThan(0)
  const issues=boundaryRecipeValidator({node_type_id:'custom.metrology3d.extract-boundary',parameters:{settings:p}} as never,sources,true)
  expect(issues).not.toContain('等高提取需要当前平面特征')
})
it.each(['zh-CN','en-US'])('uses existing controls for seam source, ROI selection and cancellation in %s',async(locale)=>{
  const model=form(),before=JSON.stringify(model),w=mount(BoundarySettingsEditor,{props:{modelValue:model,nodeType:'custom.metrology3d.extract-boundary',inputSources:sources},attachTo:document.body,global:{plugins:[createI18n({legacy:false,locale})]}})
  try{
    await w.get('button').trigger('click');await flushPromises()
    expect(w.findComponent(ThicknessContourForm).exists()).toBe(true)
    expect(document.querySelector('select')).toBeNull()
    await chooseSelect(selectWithOption(w,'seam'),'seam')
    expect(document.body.textContent).toContain(locale==='zh-CN'?'窗界检查带 ROI':'Window check-band ROI')
    const child=w.findComponent(ThicknessContourForm)
    child.vm.$emit('update:modelValue',{...model.method.source,seams:[]});await flushPromises()
    expect(document.body.textContent).not.toContain('Window check-band ROI')
    const cancel=[...document.querySelectorAll('button')].find(b=>b.textContent?.trim()===(locale==='zh-CN'?'取消':'Cancel'))!
    cancel.click();await flushPromises()
    expect(w.emitted('update:modelValue')).toBeUndefined()
    expect(JSON.stringify(model)).toBe(before)
    await w.get('button').trigger('click');await flushPromises()
    await chooseSelect(selectWithOption(w,'projection'),'projection')
    expect(w.findComponent(ThicknessContourForm).exists()).toBe(false)
    await w.setProps({inputSources:{}});expect(document.querySelector('[role=dialog]')).toBeNull()
  }finally{w.unmount()}
})
