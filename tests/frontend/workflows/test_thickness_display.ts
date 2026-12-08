import {expect,it} from 'vitest'
import {mount} from '@vue/test-utils'
import {createI18n} from 'vue-i18n'
import {measurementItems} from '@/workflows/workflow-editor/point-cloud/measurement-display'
import MeasurementSummary from '@/workflows/workflow-editor/point-cloud/MeasurementSummary.vue'
import {createGeometryOverlay} from '@/workflows/workflow-editor/point-cloud/geometry-overlay'
import {rendererUsage} from '@/workflows/workflow-editor/point-cloud/preview-data'
import {Scene,PerspectiveCamera} from 'three'
import UiSelect from '@/shared/ui/components/Select.vue'
import {measurementReason} from '@/workflows/workflow-editor/point-cloud/measurement-labels'
import {object} from '@/workflows/workflow-editor/point-cloud/preview-data'
import ThicknessEvidenceSummary from '@/workflows/workflow-editor/point-cloud/ThicknessEvidenceSummary.vue'
import {halfHeightValid,halfHeightWindows} from '@/workflows/workflow-editor/point-cloud/thickness-display'

function payload(failed=false){
  const support=(role:string,point_count:number)=>({role,point_count,source_point_count:20,sample_origin:'measured',plane:null as unknown,coverage:null,statistic:null,extension:null})
  const windows=['w0','w1'].map((window_id,index)=>{
    const bad=failed&&index===1,n=index===0?9:1,reference=support('reference',10)
    reference.plane={valid:!bad,method:{parameters:{feature_id:window_id}},quality:{metrics:{observation_id:'obs'}}}
    return {window_id,target_count:n,counts:{covered:bad?0:n,extended:0,invalid_target:0,invalid_reference:bad?n:0,outside_support:0,support_quality_failed:0,extension_limit_exceeded:0},diagnostic_median:bad?null:index===0?.2:.4,valid:!bad,reason:bad?'geometry_quality_failed':null,first_failed_source_index:bad?19:null,reference,side_a:support('reference',5),side_b:support('reference',5),side_quality:{usable:!bad,metrics:{observation_id:'obs'}}}
  })
  const parameters={kind:'local-thickness',local_sampling:{kind:'core'},item_id:'thickness',frame_id:'fixture',length_unit:'mm',axis_origin:[0,0,0],axis_direction:[1,0,0],windows:windows.map(w=>({window_id:w.window_id,plane_fit:{feature_id:w.window_id}}))}
  const item={local_sampling:null as Record<string,unknown>|null,kind:'measure-thickness',item_id:'thickness',value:failed?null:.2,valid:!failed,reason:failed?'window_measurement_failed':null,method:{method_id:'measure-thickness',method_version:1,parameters},quality:{usable:!failed,metrics:{observation_id:'obs',items:[]}},input:{content_sha256:'0'.repeat(64),point_count:20,source_point_count:20,reason:null},support:[support('target',10)],windows,outside_count:0,outside_source_index:null,diagnostic_count:failed?9:10,diagnostic_median:.2,geometry:failed?null:{kind:'window-statistic',origin:[0,0,0],direction:[1,0,0],endpoints:null}}
  return {observation_id:'obs',spatial:{frame_id:'fixture',length_unit:'mm'},measurements:{format_id:'amvision.measurement-evidence3d.v1',observation_id:'obs',frame_id:'fixture',length_unit:'mm',items:[item]}}
}

it('reads independent samples without replacing the core value and clears selection on item switch',async()=>{
  const p=payload(),item=p.measurements.items[0]!
  item.method.parameters.local_sampling={kind:'region'}
  item.local_sampling={...structuredClone(item),value:undefined,local_sampling:undefined}
  const local=item.local_sampling
  expect(halfHeightValid(item)).toBe(true)
  expect(halfHeightWindows(item)).toEqual(local.windows)
  const items=measurementItems(p)
  const w=mount(ThicknessEvidenceSummary,{props:{item:items[0],zh:true,unit:'mm',precision:4}})
  try{
    w.getComponent(UiSelect).vm.$emit('update:modelValue','local');await w.vm.$nextTick()
    expect(w.text()).toContain('取样状态')
    await w.setProps({item:measurementItems(payload())[0]})
    expect(w.text()).not.toContain('取样状态')
  }finally{w.unmount()}
  local.valid=false;local.reason='window_measurement_failed'
  expect(halfHeightValid(item)).toBe(false)
  expect(()=>measurementItems(p)).toThrow('cloud_preview_invalid')
})

it.each(['zh-CN','en-US'])('shows complete windows and separates failed diagnostics in %s',async(locale)=>{
  const good=measurementItems(payload()),bad=measurementItems(payload(true)),w=mount(MeasurementSummary,{props:{items:good,selected:'thickness',unit:'mm'},global:{plugins:[createI18n({legacy:false,locale})]}})
  try{
    expect(w.text()).toContain('0.2000');expect(w.text()).toContain('w0');expect(w.text()).toContain('w1')
    expect(w.text()).toContain(locale==='zh-CN'?'全核心点精确中位厚度':'exact median of all core points')
    const grouped=payload()
    object(grouped.measurements.items[0]!.method.parameters).core_statistic='raster-row-medians'
    await w.setProps({items:measurementItems(grouped)})
    expect(w.text()).not.toContain(locale==='zh-CN'?'全核心点精确中位厚度':'exact median of all core points')
    expect(w.text()).toContain(locale==='zh-CN'?'原栅格逐行中位数':'Median of original raster row medians')
    await w.setProps({items:bad})
    expect(w.get('.measurement-value').text()).toBe('-');expect(w.text()).toContain('19')
    expect(w.text()).toContain(locale==='zh-CN'?'不是有效厚度':'not valid thickness')
    expect(w.get('.thickness-evidence').text()).toContain('0.2000')
    w.getComponent(UiSelect).vm.$emit('update:modelValue','raw')
    await w.vm.$nextTick()
    expect(w.get('.thickness-evidence').text()).not.toContain('0.2000')
    await w.setProps({items:[],selected:''})
    expect(w.text()).not.toContain('w0');expect(w.text()).not.toContain('w1')
  }finally{w.unmount()}
})

it('explains failed local plane direction without dropping the diagnostic code',()=>{
  expect(measurementReason('normal_direction_ambiguous',true)).toContain('基准法向正方向无法确定')
  expect(measurementReason('normal_direction_ambiguous',false)).toContain('normal_direction_ambiguous')
  expect(measurementReason('invalid_thickness_source',true)).toBe('厚度来源无效，不能确定半高边界 (invalid_thickness_source)')
  expect(measurementReason('target_not_found',false)).toBe('No measured boundary matches the target (target_not_found)')
})

it.each(['window','counts','observation','source','diagnostic','value','endpoint'])('rejects corrupted %s instead of partial success',change=>{
  const p=payload(),item=p.measurements.items[0]!,w=item.windows[0]!
  if(change==='window')item.windows.pop()
  else if(change==='counts')w.counts.covered--
  else if(change==='observation')w.side_quality.metrics.observation_id='old'
  else if(change==='source')w.side_a.source_point_count++
  else if(change==='diagnostic')item.diagnostic_count--
  else if(change==='value')item.value=.3
  else (item.geometry as Record<string,unknown>).endpoints=[[0,0,0],[0,0,.2]]
  expect(()=>measurementItems(p)).toThrow('cloud_preview_invalid')
})

it('does not invent a single dimension line or retain GPU allocations for regional thickness',()=>{
  const scene=new Scene(),overlay=createGeometryOverlay(scene,new PerspectiveCamera(),document.createElement('canvas'),[0,0,0],{max_points:100,max_data_bytes:10000,max_cpu_bytes:100000,max_gpu_bytes:100000,max_canvas_pixels:10000,max_position_error:.01},()=>{},()=>{},e=>{throw e})
  try{overlay.update({payload:payload(),selectedMeasurement:'thickness'});expect(rendererUsage()).toEqual({cpuBytes:0,gpuBytes:0});overlay.update({payload:payload(true)});expect(rendererUsage()).toEqual({cpuBytes:0,gpuBytes:0})}finally{overlay.dispose()}
})

function bilateralPayload(failed=false):Record<string,unknown>{
  const p:Record<string,unknown>=payload(),item=object((object(p.measurements).items as unknown[])[0]),method=object(item.method),parameters=object(method.parameters)
  parameters.kind='bilateral-thickness';delete parameters.axis_origin;delete parameters.axis_direction
  const windows=(item.windows as unknown[]).map(object)
  parameters.windows=windows.map(w=>({window_id:w.window_id,plane_fit_a:{feature_id:`${w.window_id}-a`},plane_fit_b:{feature_id:`${w.window_id}-b`},datum:{evaluation:{frame_id:'fixture',length_unit:'mm',origin:[0,0,0],rotation:[[1,0,0],[0,1,0],[0,0,1]]},side_a:{feature_id:`${w.window_id}-a`,u:0},side_b:{feature_id:`${w.window_id}-b`,u:10}}}))
  object(item.geometry).direction=[0,1,0]
  for(const w of windows){
    w.kind='bilateral-tangent';w.diagnostic_count=w.target_count
    for(const side of ['a','b'])object(w[`side_${side}`]).plane={valid:true,method:{parameters:{feature_id:`${w.window_id}-${side}`}},quality:{metrics:{observation_id:'obs'}}}
    delete w.reference
    w.checks={side_a:structuredClone(w.counts),side_b:structuredClone(w.counts),failure_a:null,failure_b:null,outside_count:0,outside_source_index:null,reference_reason:null}
  }
  if(failed){
    const w=windows[1]!,q=object(w.checks),counts=object(w.counts)
    counts.covered=0;counts.outside_support=1;w.valid=false;w.reason='target_support_failed';w.first_failed_source_index=19
    for(const side of ['a','b']){
      q[`side_${side}`]=structuredClone(counts)
      q[`failure_${side}`]={source_index:19,v:3,state:4,failed_checks:18,support:{...object(w[`side_${side}`]),coverage:{covered:false,count:0}}}
    }
    item.valid=false;item.value=null;item.reason='window_measurement_failed';item.geometry=null;object(item.quality).usable=false
  }
  return p
}

it.each(['zh-CN','en-US'])('shows bilateral method and both failed sources without using a plane in %s',async locale=>{
  const w=mount(MeasurementSummary,{props:{items:measurementItems(bilateralPayload()),selected:'thickness',unit:'mm'},global:{plugins:[createI18n({legacy:false,locale})]}})
  try{
    expect(w.text()).toContain(locale==='zh-CN'?'双侧局部切平面':'Bilateral local tangent datum')
    expect(w.text()).toContain(locale==='zh-CN'?'非曲面最短距离':'not shortest surface distance')
    await w.setProps({items:measurementItems(bilateralPayload(true))})
    expect(w.get('.measurement-value').text()).toBe('-')
    expect(w.get('.thickness-evidence').text()).toContain('19 / 3.0000')
    expect(w.findAll('.anchor-checks')[1]!.text()).toContain(locale==='zh-CN'?'1 点，1 失败':'1 points, 1 failed')
    await w.setProps({items:measurementItems(payload())})
    expect(w.findAll('.anchor-checks')).toHaveLength(0)
  }finally{w.unmount()}
})

it.each(['missing-side','count','source','identity','reference','failure','frame','geometry'])('rejects bilateral %s corruption',change=>{
  const p=bilateralPayload(true),item=object((object(p.measurements).items as unknown[])[0]),w=object((item.windows as unknown[])[1]),q=object(w.checks)
  if(change==='missing-side')delete w.side_b
  else if(change==='count')object(q.side_a).outside_support=0
  else if(change==='source')object(q.failure_a).source_index=99
  else if(change==='identity')object(object(object(w.side_a).plane).method).parameters={feature_id:'other'}
  else if(change==='reference')w.reference=w.side_a
  else if(change==='failure')q.failure_b=null
  else if(change==='frame')object(object(object((object(object(item.method).parameters).windows as unknown[])[1]).datum).evaluation).frame_id='other'
  else item.geometry={kind:'window-statistic',origin:[0,0,0],direction:[0,1,0],endpoints:null}
  expect(()=>measurementItems(p)).toThrow('cloud_preview_invalid')
})
