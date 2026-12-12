import { selectWithOption, chooseSelect } from './select-control'
import {afterEach,expect,it,vi} from 'vitest'
import {mount,flushPromises} from '@vue/test-utils'
import {createI18n} from 'vue-i18n'
import {reactive} from 'vue'
import {parameterCloudPreviewsKey,parameterNodeContextKey,parameterNodePreviewKey,parameterPreviewStateKey,parameterPreviewResetKey} from '@/workflows/workflow-editor/parameters/editor-context'
import RasterSettingsEditor from '../../../custom_nodes/metrology3d_nodes/frontend/RasterSettingsEditor.vue'
import {newRasterInput,newProjection,rasterValid} from '../../../custom_nodes/metrology3d_nodes/frontend/raster-form'
import {object,put} from '../../../custom_nodes/metrology3d_nodes/frontend/form'
import { resolveTrustedParameterEditor } from './trusted-editor-test-support'
vi.mock('@/workflows/workflow-editor/point-cloud/CloudViewer.vue',()=>({__esModule:true,default:{template:'<div class="cloud-viewer" data-testid="raster-cloud" />'}}))
afterEach(()=>{document.body.innerHTML=''})
const valid=()=>({kind:'file',file_format:'npy',expected:null,calibration:{...object(newRasterInput().calibration),calibration_id:'camera',calibration_revision:'r1',spatial:{length_unit:'mm',unit_source:'configuration',frame_id:'fixture',axes:{handedness:'right',axis_labels:['X','Y','Z'],definition_source:'configuration'}},projection:{kind:'rectified-pinhole',depth_kind:'axial-z',fx:2,fy:3,cx:1,cy:1},value_scale:1,value_offset:0,position_dtype:'float32'}})
const button=(text:string)=>[...document.querySelectorAll('button')].find(b=>b.textContent?.trim()===text)!
it('validates three projections and rejects hidden conflicting calibration',async()=>{
  expect(await resolveTrustedParameterEditor('custom.metrology3d.raster-to-cloud','settings')).toBe(RasterSettingsEditor)
  expect(rasterValid(newRasterInput())).toBe(false)
  expect(rasterValid(newRasterInput('local-array'))).toBe(true)
  expect(rasterValid({...valid(),kind:'local-array'})).toBe(false)
  expect(rasterValid(valid())).toBe(true)
  expect(rasterValid(put(valid(),'calibration.projection.depth_kind','ray-range'))).toBe(true)
  const height=put(valid(),'calibration.projection',{kind:'orthographic-height',origin:[0,0,0],column_direction:[1,0,0],row_direction:[0,1,0],height_direction:[0,0,1],column_step:.1,row_step:.2})
  expect(rasterValid(height)).toBe(true)
  for(const [path,value] of [['calibration.projection.row_direction',[1,0,0]],['calibration.width',0],['calibration.dtype','float16'],['calibration.validity.minimum',NaN]])expect(rasterValid(put(height,path as string,value))).toBe(false)
  expect(rasterValid({...valid(),file_format:'png'})).toBe(true)
  expect(rasterValid({...valid(),file_format:'tiff',expected:{width:null,height:null,dtype:'float64'}})).toBe(false)
  expect(rasterValid({...valid(),expected:{width:0,height:null,dtype:null}})).toBe(false)
  expect(rasterValid({...valid(),expected:{width:4,height:3,dtype:'float32'}})).toBe(true)
  expect(newProjection('orthographic-height')).not.toHaveProperty('fx')
})
it('applies fixed file calibration; switches atomically and discards cancelled or stale drafts',async()=>{
  const w=mount(RasterSettingsEditor,{props:{modelValue:valid(),nodeType:'custom.metrology3d.raster-to-cloud'},attachTo:document.body,global:{plugins:[createI18n({legacy:false,locale:'en-US'})]}})
  try{
    await w.get('button').trigger('click');await flushPromises();expect(button('Apply').disabled).toBe(false)
    expect(document.querySelector('[aria-label="Columns"]')).toBeNull()
    expect(document.querySelector('[aria-label="Raw type"]')).toBeNull()
    button('Apply').click();await flushPromises();expect(w.emitted('update:modelValue')![0]![0]).toEqual(valid())
    await w.get('button').trigger('click');await flushPromises()
    await chooseSelect(selectWithOption(w,'local-array'),'local-array')
    expect(document.querySelector('[aria-label="Projection model"]')).toBeNull()
    button('Apply').click();await flushPromises();expect(w.emitted('update:modelValue')![1]![0]).toEqual({kind:'local-array'})
    await w.get('button').trigger('click');await flushPromises();button('Cancel').click();await flushPromises();expect(w.emitted('update:modelValue')).toHaveLength(2)
    await w.get('button').trigger('click');await flushPromises();await w.setProps({inputSources:{file:[]}});expect(document.querySelector('[role=dialog]')).toBeNull()
    await w.get('button').trigger('click');await flushPromises();await w.setProps({disabled:true});expect(document.querySelector('[role=dialog]')).toBeNull()
    await w.setProps({disabled:false});await w.get('button').trigger('click');await flushPromises();w.unmount();expect(document.querySelector('[role=dialog]')).toBeNull()
  }finally{w.unmount()}
})

it('keeps optional expectations separate and permits clearing them without changing calibration',async()=>{
  const w=mount(RasterSettingsEditor,{props:{modelValue:valid(),nodeType:'custom.metrology3d.raster-to-cloud'},attachTo:document.body,global:{plugins:[createI18n({legacy:false,locale:'en-US'})]}})
  try{
    await w.get('button').trigger('click');await flushPromises()
    const toggle=document.querySelector<HTMLInputElement>('.expected-toggle input')!
    toggle.click();await flushPromises()
    const columns=document.querySelector<HTMLInputElement>('[aria-label="Expected columns (optional)"]')!
    columns.value='7';columns.dispatchEvent(new Event('input',{bubbles:true}));await flushPromises()
    await chooseSelect(selectWithOption(w,'uint16'),'uint16')
    button('Apply').click();await flushPromises()
    const applied=w.emitted('update:modelValue')![0]![0] as ReturnType<typeof valid>
    expect(applied.expected).toEqual({width:7,height:null,dtype:'uint16'})
    expect(applied.calibration).toEqual(valid().calibration)
    await w.setProps({modelValue:applied});await w.get('button').trigger('click');await flushPromises()
    await chooseSelect(selectWithOption(w,'uint16'),null)
    button('Apply').click();await flushPromises()
    expect((w.emitted('update:modelValue')![1]![0] as any).expected).toEqual({width:7,height:null,dtype:null})
  }finally{w.unmount()}
})

it('previews current calibration without applying it and releases stale or cancelled temporary results',async()=>{
  const state=reactive({runId:'old',succeeded:false,phase:'idle',inputRevision:0})
  const request=vi.fn(async()=>{state.runId='preview';state.phase='running'})
  const reset=vi.fn(()=>{state.runId='';state.succeeded=false;state.phase='idle'})
  const values=[{id:'raster:cloud.editor-preview',sourceNodeId:'raster',sourcePort:'cloud',projectId:'p',label:'Current cloud',payload:{spatial:{frame_id:'fixture',length_unit:'mm'}}},{id:'other',sourceNodeId:'other',sourcePort:'cloud',projectId:'p',label:'Other cloud',payload:{}}]
  const model=valid(),original=structuredClone(model)
  const w=mount(RasterSettingsEditor,{props:{modelValue:model,nodeType:'custom.metrology3d.raster-to-cloud'},attachTo:document.body,global:{plugins:[createI18n({legacy:false,locale:'en-US'})],provide:{[parameterNodeContextKey as symbol]:()=>({nodeId:'raster',cloudPorts:[],sources:{}}),[parameterNodePreviewKey as symbol]:request,[parameterPreviewStateKey as symbol]:()=>state,[parameterPreviewResetKey as symbol]:reset,[parameterCloudPreviewsKey as symbol]:()=>values}}})
  const set=async(label:string,value:string)=>{const input=document.querySelector<HTMLInputElement>(`[aria-label="${label}"]`)!;input.value=value;input.dispatchEvent(new Event('input',{bubbles:true}));await flushPromises()}
  try{
    await w.get('button').trigger('click');await flushPromises()
    await set('Raw multiplier','0.25');await set('Physical offset','-10')
    button('Preview current calibration').click();await flushPromises()
    const args=request.mock.calls[0] as unknown as [string,{settings:any},()=>boolean]
    expect(args[0]).toBe('raster');expect(args[1].settings.calibration).toMatchObject({value_scale:.25,value_offset:-10})
    expect(args[2]()).toBe(true);expect(model).toEqual(original);expect(w.emitted('update:modelValue')).toBeUndefined()
    state.succeeded=true;state.phase='ready';await flushPromises()
    expect(w.findComponent({name:'CloudPreviewSelector'}).props('previews')).toEqual([values[0]])
    expect(w.findComponent({name:'CloudPreviewSelector'}).props('modelValue')).toBe(values[0]!.id)
    expect(document.querySelector('.workspace-view > [data-testid="raster-cloud"]')).not.toBeNull()
    await set('Physical offset','-11')
    expect(reset).toHaveBeenCalledOnce();expect(args[2]()).toBe(false)
    expect(w.findComponent({name:'CloudPreviewSelector'}).props('previews')).toEqual([])
    expect(document.querySelector('[data-testid="raster-cloud"]')).toBeNull()
    button('Preview current calibration').click();await flushPromises()
    state.succeeded=true;state.phase='ready';await flushPromises()
    button('Cancel').click();await flushPromises()
    expect(reset).toHaveBeenCalledTimes(2);expect(w.emitted('update:modelValue')).toBeUndefined()
    await w.get('button').trigger('click');await flushPromises()
    expect((document.querySelector('[aria-label="Raw multiplier"]') as HTMLInputElement).value).toBe('1')
    await set('Raw multiplier','');expect(button('Preview current calibration').disabled).toBe(true)
  }finally{w.unmount()}
})

it('discards pending node preview on input replacement and cannot accept its late result',async()=>{
  const state=reactive({runId:'old',succeeded:false,phase:'idle',inputRevision:0})
  let finish!:()=>void
  const request=vi.fn(()=>new Promise<void>(resolve=>{finish=resolve})),reset=vi.fn()
  const w=mount(RasterSettingsEditor,{props:{modelValue:valid(),nodeType:'custom.metrology3d.raster-to-cloud'},attachTo:document.body,global:{plugins:[createI18n({legacy:false,locale:'en-US'})],provide:{[parameterNodeContextKey as symbol]:()=>({nodeId:'raster',cloudPorts:[],sources:{}}),[parameterNodePreviewKey as symbol]:request,[parameterPreviewStateKey as symbol]:()=>state,[parameterPreviewResetKey as symbol]:reset,[parameterCloudPreviewsKey as symbol]:()=>[{id:'raster:cloud.editor-preview',sourceNodeId:'raster',sourcePort:'cloud',payload:{},projectId:'p',label:'Late'}]}}})
  try{
    await w.get('button').trigger('click');await flushPromises();button('Preview current calibration').click();await flushPromises()
    const current=(request.mock.calls[0] as unknown as [unknown,unknown,()=>boolean])[2]
    state.inputRevision++;await flushPromises();expect(current()).toBe(false);expect(reset).toHaveBeenCalledOnce()
    state.runId='late';state.succeeded=true;finish();await flushPromises()
    expect(w.findComponent({name:'CloudPreviewSelector'}).props('previews')).toEqual([])
    reset.mockClear();w.unmount();expect(reset).not.toHaveBeenCalled()
  }finally{w.unmount()}
})
