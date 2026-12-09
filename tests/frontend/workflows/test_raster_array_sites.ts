import {expect,it} from 'vitest'
import {mount} from '@vue/test-utils'
import {createI18n} from 'vue-i18n'
import SiteResultView from '../../../custom_nodes/metrology3d_nodes/frontend/SiteResultView.vue'
import SurfaceResultView from '../../../custom_nodes/metrology3d_nodes/frontend/SurfaceResultView.vue'
import SiteSettingsEditor from '../../../custom_nodes/metrology3d_nodes/frontend/SiteSettingsEditor.vue'
import UiSelect from '../../../frontend/web-ui/src/shared/ui/components/Select.vue'
import {siteDisplayColumns} from '../../../custom_nodes/metrology3d_nodes/frontend/site-display'
const plugins=()=>[createI18n({legacy:false,locale:'zh-CN'})]

it('switches integral method explicitly without stale or invented support settings',async()=>{
  const w=mount(SiteSettingsEditor,{props:{nodeType:'custom.metrology3d.local-height-integral',modelValue:{half_window:100,radius:70,edge_band:1.5,height_threshold:0.05}},
    global:{plugins:plugins(),stubs:{teleport:true}}})
  await w.get('button').trigger('click')
  const selector=w.getComponent(UiSelect)
  expect(selector.props('modelValue')).toBe('triangle-linear')
  selector.vm.$emit('change','grid-nearest')
  await w.vm.$nextTick()
  expect(w.find('input[aria-label="支持方窗半宽 (px)"]').exists()).toBe(false)
  expect(w.get('[role=alert]').text()).toContain('最大支持距离')
  await w.get('input[aria-label="最大支持距离（标定长度单位）"]').setValue('0.15')
  await w.findAll('button').find(b=>b.text()==='应用')!.trigger('click')
  expect(w.emitted('update:modelValue')?.[0]?.[0]).toEqual({method:'grid-nearest',max_support_distance:.15,radius:70,edge_band:1.5,height_threshold:.05})
  w.unmount()
})

it('uses observation units rather than column captions or a workpiece ID',()=>{
  const cols=['H','dx','estimate','evidence.max_gap','evidence.interpolated_fraction','row'].map(key=>({key,label:key}))
  const row=(unit:string)=>({site_geometry:{format_id:'amvision.raster-site-display.v1',unit}})
  expect(siteDisplayColumns(cols,[row('mm')]).map(c=>c.unit)).toEqual(['mm','mm','mm3','mm',undefined,undefined])
  expect(siteDisplayColumns(cols,[row('mm'),row('m')])).toBe(cols)
  expect(siteDisplayColumns(cols,[{unit:'mm'}])).toBe(cols)
})

it('selects current sites and never draws an absent center or joins two separated section bands',async()=>{
  const g={format_id:'amvision.raster-site-display.v1',search:[30,30],center:[31,29],outer:8,inner:6,disk:5,unit:'mm'}
  const rows=[{id:'A',state:'present',site_geometry:g},{id:'B',state:'absent',site_geometry:{...g,center:null,search:[100,30]}}]
  const w=mount(SiteResultView,{props:{rows,selectedIndex:0},global:{plugins:plugins()}})
  expect(w.findAll('figure')[1]!.findAll('circle')).toHaveLength(4)
  await w.findAll('figure')[0]!.findAll('circle')[1]!.trigger('click')
  expect(w.emitted('select')).toEqual([[1]])
  await w.setProps({selectedIndex:1});expect(w.findAll('figure')[1]!.findAll('circle')).toHaveLength(3)
  w.unmount()
  const v=mount(SurfaceResultView,{props:{value:{kind:'measured-surface-sections',rows:[{id:'s',distances:[0,1,2,3],heights:[0,1,null,0],span:1}]}},global:{plugins:plugins()}})
  expect(v.findAll('polyline')).toHaveLength(1);expect(v.findAll('circle')).toHaveLength(1);v.unmount()
})

it('rejects overlapping exclusion ranges without applying changes',async()=>{
  const range={first_row:1,last_row:1,first_column:2,last_column:2}
  const w=mount(SiteSettingsEditor,{props:{modelValue:{rows:3,columns:3,origin:[1,1],column_anchor:[3,1],row_anchor:[1,3],column_intervals:2,row_intervals:2,exclusions:[range,range]},nodeType:'custom.metrology3d.array-sites'},
    global:{plugins:plugins(),stubs:{teleport:true}}})
  await w.get('button').trigger('click');expect(w.get('[role=alert]').text()).toBe('排除区重叠')
  expect(w.emitted('update:modelValue')).toBeUndefined();w.unmount()
})

it('edits percentiles as percentages without changing the stored recipe precision',async()=>{
  const parameters={core_radius:2,disk_radius:4,ring_inner:6,ring_outer:8,min_core:2,min_disk:8,min_ring:12,presence_quantile:0.99,height_quantile:0.995,presence_height:0.10003983,center_fraction:0.2,noise_floor_raw:1}
  const w=mount(SiteSettingsEditor,{props:{modelValue:parameters,nodeType:'custom.metrology3d.local-protrusions'},
    global:{plugins:plugins(),stubs:{teleport:true}}})
  await w.get('button').trigger('click')
  const input=w.get('input[aria-label="高度分位数"]')
  const reuse=w.get('input[type="checkbox"]')
  expect((reuse.element as HTMLInputElement).checked).toBe(false)
  await reuse.setValue(true)
  expect((input.element as HTMLInputElement).value).toBe('99.5')
  await input.setValue('95')
  expect(w.get('[role=alert]').text()).toContain('有无分位数不能超过高度分位数')
  await w.get('input[aria-label="高度分位数"]').setValue('99.8')
  expect(w.findAll('[role=alert]').map(e=>e.text())).toEqual([])
  const apply=w.findAll('button').find(b=>b.text()==='应用')!
  await apply.trigger('click')
  expect(w.emitted('update:modelValue')?.[0]?.[0]).toEqual({...parameters,height_quantile:0.998,retain_ring_support:true})
  w.unmount()
})

it('shows millimetres to three decimals and does not show a positive solver bound as zero',()=>{
  const w=mount(SurfaceResultView,{props:{value:{kind:'sampled-flatness',unit:'mm',statistics:{zone:{value:0.349152085455,gap:0.000083},selected:4400815,cells:9512}}},global:{plugins:plugins()}})
  expect(w.get('strong').text()).toBe('F = 0.349 mm')
  expect(w.text()).toContain('< 0.001 mm')
  w.unmount()
})
