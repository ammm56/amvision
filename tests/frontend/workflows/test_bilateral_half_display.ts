import {expect,it,vi} from 'vitest'
import {mount} from '@vue/test-utils'
import {createI18n} from 'vue-i18n'
import {curveItems} from '@/workflows/workflow-editor/point-cloud/boundary-display'
import BoundarySummary from '@/workflows/workflow-editor/point-cloud/BoundarySummary.vue'
const {readFileSync}=await vi.importActual<{readFileSync:(path:string,encoding:'utf8')=>string}>('node:fs')
const {env}=await vi.importActual<{env:Record<string,string|undefined>}>('node:process')
const path=env.AMVISION_BILATERAL_DISPLAY_DIR
const payload=(kind='valid')=>JSON.parse(readFileSync(`${path}/${kind}.json`,'utf8')).payload

it.skipIf(!path).each(['valid','invalid','residual','real'])('reads actual bilateral %s output',kind=>{
  const p=payload(kind),items=curveItems(p)
  expect(items).toHaveLength(1)
  expect(items[0]?.valid).toBe(kind==='valid')
})
it.skipIf(!path).each(['height','side','scalar','direction','plane','index','weights','residual','count','executed','reason','gap','missing'])('rejects damaged bilateral %s',change=>{
  const p=payload(),e=p.geometry.curves[0].method.resolution.thickness,w=e.intersection.windows[0]
  if(change==='height')e.bilateral[0].half_thickness=1
  else if(change==='side')e.bilateral[0].side_a_feature_id='wrong'
  else if(change==='scalar')delete e.parameters.scalar
  else if(change==='direction')e.parameters.direction=[0,0,-1]
  else if(change==='plane')e.planes=[{}]
  else if(change==='index')w.residual_edge.source_indices[0]=e.thickness.input.source_point_count
  else if(change==='weights')w.residual_edge.weights=[.4,.9]
  else if(change==='residual')w.max_half_height_residual=1
  else if(change==='count')w.checked_count++
  else if(change==='executed')w.executed=false
  else if(change==='reason')e.intersection.reason='half_height_residual_exceeded'
  else if(change==='gap')e.intersection.unjoined_edge_count=e.intersection.candidate_edge_count+1
  else delete e.intersection
  expect(()=>curveItems(p)).toThrow('cloud_preview_invalid')
})
it.skipIf(!path).each(['zh-CN','en-US'])('renders bilateral values and clears them on task change in %s',async locale=>{
  const items=curveItems(payload()),w=mount(BoundarySummary,{props:{items,selected:items[0]!.feature_id,selectedSegment:''},global:{plugins:[createI18n({legacy:false,locale})]}})
  try{
    expect(w.text()).toContain(locale==='zh-CN'?'半厚度':'Half thickness')
    expect(w.text()).toContain(locale==='zh-CN'?'极值源像素':'Extremum source pixels')
    expect(w.text()).toContain('w0-a')
    await w.setProps({items:curveItems(payload('residual'))})
    expect(w.text()).toContain('half_height_residual_exceeded')
    expect(w.text()).toContain(locale==='zh-CN'?'未执行':'Not executed')
    await w.setProps({items:curveItems(payload('invalid'))})
    expect(w.text()).not.toContain(locale==='zh-CN'?'极值源像素':'Extremum source pixels')
    expect(w.text()).toContain('invalid_thickness_source')
    await w.setProps({items:[],selected:''})
    expect(w.text()).not.toContain('w0-a')
  }finally{w.unmount()}
})

it.skipIf(!path).each(['line','circle'])('validates inherited half-height evidence in %s',kind=>{
  const p=payload('invalid'),boundary=structuredClone(p.geometry.curves[0]),f=p.geometry.curves[0]
  f.kind=kind
  f.method={method_id:kind==='line'?'fit-line':'fit-circle',method_version:1,parameters:{evaluation:boundary.method.parameters.evaluation},evaluation:boundary.method.resolution.evaluation,boundary}
  expect(curveItems(p)[0]?.valid).toBe(false)
  boundary.method.resolution.thickness.bilateral[0].side_a_feature_id='wrong'
  expect(()=>curveItems(p)).toThrow('cloud_preview_invalid')
})
