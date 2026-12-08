import {expect,it} from 'vitest'
import {mount} from '@vue/test-utils'
import {createI18n} from 'vue-i18n'
import SiteResultView from '../../../custom_nodes/metrology3d_nodes/frontend/SiteResultView.vue'
import SurfaceResultView from '../../../custom_nodes/metrology3d_nodes/frontend/SurfaceResultView.vue'
import SiteSettingsEditor from '../../../custom_nodes/metrology3d_nodes/frontend/SiteSettingsEditor.vue'
const plugins=()=>[createI18n({legacy:false,locale:'zh-CN'})]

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
