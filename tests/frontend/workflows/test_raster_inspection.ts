import {afterEach,expect,it,vi} from 'vitest'
import {reactive,ref} from 'vue'
import {mount,flushPromises} from '@vue/test-utils'
import {createI18n} from 'vue-i18n'
import RasterFileInspection from '../../../custom_nodes/metrology3d_nodes/frontend/RasterFileInspection.vue'
import ImageViewer from '@/shared/ui/components/ImageViewer.vue'
import type {PreviewViewerImage} from '@/workflows/workflow-editor/preview/useWorkflowPreviewDisplays'
import {parameterInputDisplaysKey,parameterInputPreviewKey,parameterNodeContextKey,parameterPreviewStateKey,parameterPreviewResetKey} from '@/workflows/workflow-editor/parameters/editor-context'

const wrappers:Array<ReturnType<typeof mount>>=[]
afterEach(()=>{for(const w of wrappers.splice(0))w.unmount();document.body.innerHTML=''})
function setup(snapshotState=false){
  const state=reactive({runId:'old',succeeded:false,phase:'idle',error:'',inputRevision:0}),node=ref('raster')
  const facts={format_id:'amvision.raster-file-inspection.v1',file_format:'tiff',file_name:'actual.tiff',width:9000,height:19950,content_length:359100222,dtype:'uint16',byte_order:'big',channels:1,pages:1,layout:'strip',compression:1,structure_checked:true,pixels_checked:false,calibration_applied:false,overview:{width:18,height:40,sample_count:720,sampling:'endpoint-grid-floor',sample_min:0,sample_max:34141,nonfinite_count:0}}
  const image:PreviewViewerImage={nodeId:'raster',title:'Raw scalar overview',src:'blob:test-overview',displaySrc:null,sourceSrc:null,statusText:'',transportKind:'preview-memory',mediaType:'image/jpeg',width:18,height:40,objectKey:null,displayWidth:18,displayHeight:40,displayObjectKey:null,sourceWidth:18,sourceHeight:40,sourceObjectKey:null,displayScale:1,previewImageKind:null,overlays:[],interaction:null}
  const results=ref([{runId:'old',payload:{type:'image-preview',value:facts},image}])
  const request=vi.fn(async()=>{state.runId='new';state.phase='running'})
  const reset=vi.fn(()=>{state.runId='';state.succeeded=false;state.phase='idle'})
  const w=mount(RasterFileInspection,{attachTo:document.body,props:{fileFormat:'tiff'},global:{plugins:[createI18n({legacy:false,locale:'en-US',missingWarn:false,fallbackWarn:false})],provide:{[parameterPreviewResetKey as symbol]:reset,[parameterInputPreviewKey as symbol]:request,[parameterPreviewStateKey as symbol]:()=>snapshotState?{...state}:state,[parameterNodeContextKey as symbol]:()=>({nodeId:node.value,cloudPorts:[],sources:{}}),[parameterInputDisplaysKey as symbol]:()=>results.value}}})
  wrappers.push(w)
  const finish=async()=>{results.value=[{runId:state.runId,payload:{type:'image-preview',value:facts},image}];state.succeeded=true;state.phase='ready';await flushPromises()}
  return {w,state,node,facts,results,request,finish,image,reset}
}
it('checks current format without calibration or draft mutation and renders only the accepted run',async()=>{
  const {w,state,request,finish,image}=setup()
  expect(w.text()).not.toContain('actual.tiff')
  await w.get('button').trigger('click');await flushPromises()
  expect(request).toHaveBeenCalledWith('raster','file',{settings:{kind:'file',file_format:'tiff'}},expect.any(Function))
  expect(w.get('button').attributes('disabled')).toBeDefined()
  await finish()
  expect(w.text()).toContain('actual.tiff');expect(w.text()).toContain('9000 × 19950')
  expect(w.text()).toContain('Big endian');expect(w.text()).toContain('Not performed');expect(w.text()).toContain('Not applied')
  expect(w.emitted('update:modelValue')).toBeUndefined()
  await w.get('.overview').trigger('click')
  expect(w.getComponent(ImageViewer).props()).toMatchObject({open:true,dialogLayer:true,previewDisabled:true,image})
  expect(w.get('img').attributes('src')).toBe('blob:test-overview')
  state.runId='another';await flushPromises();expect(w.text()).not.toContain('actual.tiff')
})
it('does not invalidate an input when the real provider rebuilds its state snapshot during execution',async()=>{
  const {w,state,finish,reset}=setup(true)
  await w.get('button').trigger('click');await flushPromises()
  expect(reset).not.toHaveBeenCalled();expect(state.phase).toBe('running')
  await finish();expect(w.text()).toContain('actual.tiff')
  expect(reset).not.toHaveBeenCalled()
  state.inputRevision++;await flushPromises()
  expect(reset).toHaveBeenCalledOnce();expect(w.text()).not.toContain('actual.tiff')
})
it('uses explicit display bounds only for the inspection and resets to sampled range',async()=>{
  const {w,request,finish}=setup()
  await w.get('input[aria-label="Display minimum"]').setValue('32000')
  expect(w.get('button[aria-label="Apply display range"]').attributes('disabled')).toBeDefined()
  await w.get('input[aria-label="Display maximum"]').setValue('32100')
  await w.get('button[aria-label="Apply display range"]').trigger('click');await flushPromises()
  expect(request).toHaveBeenLastCalledWith('raster','file',{settings:{kind:'file',file_format:'tiff'},overview_range:{minimum:32000,maximum:32100}},expect.any(Function))
  expect(w.emitted('update:modelValue')).toBeUndefined()
  await finish()
  await w.get('button[aria-label="Reset to sampled range"]').trigger('click');await flushPromises()
  expect(request).toHaveBeenLastCalledWith('raster','file',{settings:{kind:'file',file_format:'tiff'}},expect.any(Function))
  expect((w.get('input[aria-label="Display minimum"]').element as HTMLInputElement).value).toBe('')
})
it('rejects reversed and constant ranges and clears range on identity change',async()=>{
  const {w,request,node}=setup()
  for(const maximum of ['9','10']){
    await w.get('input[aria-label="Display minimum"]').setValue('10')
    await w.get('input[aria-label="Display maximum"]').setValue(maximum)
    expect(w.get('[role=alert]').text()).toContain('minimum less than maximum')
    await w.get('button').trigger('click');expect(request).not.toHaveBeenCalled()
  }
  node.value='other';await flushPromises()
  expect((w.get('input[aria-label="Display minimum"]').element as HTMLInputElement).value).toBe('')
  expect(w.find('[role=alert]').exists()).toBe(false)
})
it('keeps the image above the editor, consumes Escape and restores focus without applying a draft',async()=>{
  const {w,finish}=setup()
  await w.get('button').trigger('click');await finish()
  const opener=w.get<HTMLButtonElement>('.overview')
  opener.element.focus();await opener.trigger('click');await flushPromises()
  const dialog=document.querySelector<HTMLElement>('.image-viewer')!
  expect(dialog.style.zIndex).toBe('90');expect(document.activeElement).toBe(dialog)
  expect(document.body.style.overflow).toBe('hidden')
  const escaped=vi.fn();window.addEventListener('keydown',escaped)
  try{
    const event=new KeyboardEvent('keydown',{key:'Escape',bubbles:true,cancelable:true})
    dialog.dispatchEvent(event);await flushPromises()
    expect(event.defaultPrevented).toBe(true);expect(escaped).not.toHaveBeenCalled()
    expect(document.querySelector('.image-viewer')).toBeNull()
    expect(document.activeElement).toBe(opener.element)
    expect(document.body.style.overflow).toBe('')
    expect(w.text()).toContain('actual.tiff');expect(w.emitted('update:modelValue')).toBeUndefined()
  }finally{window.removeEventListener('keydown',escaped)}
})
it('removes an open overview when its result expires or its editor unmounts',async()=>{
  const {w,finish,state}=setup()
  await w.get('button').trigger('click');await finish();await w.get('.overview').trigger('click')
  expect(document.querySelector('.image-viewer')).not.toBeNull()
  state.succeeded=false;await flushPromises();expect(document.querySelector('.image-viewer')).toBeNull()
  state.succeeded=true;await flushPromises();expect(document.querySelector('.image-viewer')).toBeNull()
  await w.get('.overview').trigger('click');w.unmount();await flushPromises()
  expect(document.querySelector('.image-viewer')).toBeNull()
})
it('keeps Tab navigation within the nested image without moving focus in ordinary viewers',async()=>{
  const {w,finish,image}=setup()
  await w.get('button').trigger('click');await finish();await w.get('.overview').trigger('click')
  const dialog=document.querySelector<HTMLElement>('.image-viewer')!
  const controls=Array.from(dialog.querySelectorAll<HTMLButtonElement>('button:not(:disabled)'))
  for(const control of controls)vi.spyOn(control,'getClientRects').mockReturnValue([{}] as unknown as DOMRectList)
  const tab=(shiftKey=false)=>dialog.dispatchEvent(new KeyboardEvent('keydown',{key:'Tab',shiftKey,bubbles:true,cancelable:true}))
  controls.at(-1)!.focus();tab();expect(document.activeElement).toBe(controls[0])
  controls[0]!.focus();tab(true);expect(document.activeElement).toBe(controls.at(-1))
  w.unmount();await flushPromises()
  const ordinary=mount(ImageViewer,{attachTo:document.body,props:{open:true,image},global:{plugins:[createI18n({legacy:false,locale:'en-US',missingWarn:false,fallbackWarn:false})]}})
  wrappers.push(ordinary)
  const active=document.activeElement
  await flushPromises();expect(document.activeElement).toBe(active)
  expect(document.querySelector<HTMLElement>('.image-viewer')!.style.zIndex).toBe('')
})
it('invalidates accepted facts when format changes or results expire',async()=>{
  const {w,state,finish}=setup()
  await w.get('button').trigger('click');await finish();expect(w.text()).toContain('actual.tiff')
  state.succeeded=false;state.phase='stale';await flushPromises();expect(w.text()).not.toContain('actual.tiff')
  state.succeeded=true;await w.setProps({fileFormat:'npy'});expect(w.text()).not.toContain('actual.tiff')
})
it('ignores a late failure after node switch and after unmount',async()=>{
  const {w,request,node}=setup()
  let reject!:(error:Error)=>void
  request.mockImplementation(()=>new Promise((_,bad)=>{reject=bad}))
  await w.get('button').trigger('click');node.value='other';await flushPromises()
  reject(new Error('old node failure'));await flushPromises();expect(w.text()).not.toContain('old node failure')
  await w.get('button').trigger('click');w.unmount();reject(new Error('unmounted'));await flushPromises()
})
it('shows failures without retaining an older successful file and permits retry',async()=>{
  const {w,request,finish}=setup()
  await w.get('button').trigger('click');await finish()
  request.mockRejectedValueOnce(new Error('Invalid file'))
  await w.get('button').trigger('click');await flushPromises()
  expect(w.get('[role=alert]').text()).toBe('Invalid file');expect(w.text()).not.toContain('actual.tiff')
  expect(w.get('button').attributes('disabled')).toBeUndefined()
})
it('invalidates a replaced input and discards late success without releasing an unrelated run',async()=>{
  const {w,state,request,finish,reset}=setup()
  await w.get('button').trigger('click');await finish()
  state.inputRevision++;await flushPromises()
  expect(reset).toHaveBeenCalledOnce();expect(w.text()).not.toContain('actual.tiff')
  let done!:()=>void
  request.mockImplementationOnce(()=>new Promise<void>(resolve=>{done=resolve}))
  await w.get('button').trigger('click')
  const isCurrent=(request.mock.calls.at(-1) as unknown as [unknown,unknown,unknown,()=>boolean])[3]
  expect(isCurrent()).toBe(true)
  state.inputRevision++;await flushPromises();expect(isCurrent()).toBe(false)
  state.runId='late';state.succeeded=true;done();await flushPromises()
  expect(w.text()).not.toContain('actual.tiff')
  reset.mockClear();state.runId='another-editor';w.unmount();expect(reset).not.toHaveBeenCalled()
})
it('maps overview samples to original pixels without treating letterbox or JPEG colors as raw data',async()=>{
  const {w,finish,state}=setup()
  await w.get('button').trigger('click');await finish()
  const img=w.get('img')
  vi.spyOn(img.element,'getBoundingClientRect').mockReturnValue({left:0,top:0,width:200,height:200,right:200,bottom:200,x:0,y:0,toJSON:()=>({})})
  img.element.dispatchEvent(new MouseEvent('pointermove',{clientX:56,clientY:1}));await flushPromises()
  expect(w.text()).toContain('0, 0')
  img.element.dispatchEvent(new MouseEvent('pointermove',{clientX:144,clientY:199}));await flushPromises()
  expect(w.text()).toContain('8999, 19949')
  img.element.dispatchEvent(new MouseEvent('pointermove',{clientX:1,clientY:1}));await flushPromises()
  expect(w.text()).not.toContain('8999, 19949')
  state.succeeded=false;await flushPromises();expect(w.find('img').exists()).toBe(false)
})
