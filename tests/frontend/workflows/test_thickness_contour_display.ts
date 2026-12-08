import {expect,it,vi} from 'vitest'
import {mount} from '@vue/test-utils'
import {createI18n} from 'vue-i18n'
import {curveItems} from '@/workflows/workflow-editor/point-cloud/boundary-display'
import {measurementItems} from '@/workflows/workflow-editor/point-cloud/measurement-display'
import BoundarySummary from '@/workflows/workflow-editor/point-cloud/BoundarySummary.vue'
const {readFileSync}=await vi.importActual<{readFileSync:(path:string,encoding:'utf8')=>string}>('node:fs')
const {env}=await vi.importActual<{env:Record<string,string|undefined>}>('node:process')
const path=env.AMVISION_T5_DISPLAY
const payload=()=>JSON.parse(readFileSync(path!,'utf8')).payload

it.skipIf(!path)('reads actual published evidence independent of JSON key order',()=>{
  const p=payload(),curve=p.geometry.curves[0]
  expect(curveItems(p)).toHaveLength(1)
  const measurements=measurementItems(p)
  expect(measurements.map(i=>[i.item_id,i.valid,i.value,i.reason])).toEqual(p.measurements.items.map((i:Record<string,unknown>)=>[i.item_id,i.valid,i.value,i.reason]))
  curve.method.parameters.method.source=Object.fromEntries(Object.entries(curve.method.parameters.method.source).reverse())
  expect(curveItems(p)).toHaveLength(1)
})
it.skipIf(!path).each(['source','half','window','seam','count','valid','index'])('rejects damaged published %s without partial display',change=>{
  const p=payload(),r=p.geometry.curves[0].method.resolution,e=r.thickness
  if(change==='source')e.parameters.thickness_item_id='wrong'
  else if(change==='half')e.planes[0].height=999
  else if(change==='window')e.planes.reverse()
  else if(change==='seam')e.seams=[]
  else if(change==='count')e.seams[0].comparable_count=e.seams[0].support_count+1
  else if(change==='valid')e.valid=!e.valid
  else e.seams[0].first_failed_source_index=e.thickness.input.source_point_count
  expect(()=>curveItems(p)).toThrow('cloud_preview_invalid')
})
it.skipIf(!path).each(['zh-CN','en-US'])('renders and clears published windows in %s',async locale=>{
  const items=curveItems(payload()),w=mount(BoundarySummary,{props:{items,selected:items[0]!.feature_id,selectedSegment:''},global:{plugins:[createI18n({legacy:false,locale})]}})
  try{
    expect(w.text()).toContain(locale==='zh-CN'?'分窗半高与检查带':'Window half heights and check bands')
    const e=payload().geometry.curves[0].method.resolution.thickness
    if(!items[0]!.valid)expect(w.text()).not.toContain(locale==='zh-CN'?'源点':'Source points')
    for(const p of e.planes)expect(w.text()).toContain(p.window_id)
    for(const s of e.seams)expect(w.text()).toContain(s.reason??(locale==='zh-CN'?'检查通过':'Check passed'))
    await w.setProps({items:[],selected:''})
    expect(w.text()).not.toContain(locale==='zh-CN'?'分窗半高与检查带':'Window half heights and check bands')
  }finally{w.unmount()}
})
