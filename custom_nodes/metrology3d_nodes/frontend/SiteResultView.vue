<template>
  <section v-if="sites.length" class="site-results" :aria-label="label('阵列点位','Array sites')">
    <figure>
      <figcaption>{{label('阵列点位','Array sites')}} · {{sites.length}}</figcaption>
      <svg :viewBox="bounds" role="img" :aria-label="label('评价位置图','Evaluated sites')">
        <circle v-for="s in sites" :key="s.index" :cx="s.xy[0]" :cy="s.xy[1]" :r="s.index===selectedIndex?radius*1.65:radius" :fill="s.index===selectedIndex?'#ffb200':s.state==='present'?'#219d8b':s.state==='absent'?'#879396':'#c44e54'" @click="emit('select',s.index)"><title>{{s.id}} · {{s.state}}</title></circle>
      </svg>
    </figure>
    <figure v-if="g && selected">
      <figcaption>{{selected.id}} · {{label('背景环 / 测量盘 / 实测中心','Background ring / disk / measured center')}}<template v-if="selected.method"> · {{geometryOptionLabel('method',String(selected.method),locale==='zh-CN')}}</template></figcaption>
      <svg :viewBox="localBox" role="img" :aria-label="String(selected.id)">
        <circle v-for="r in [g.outer,g.inner,g.disk]" :key="r" cx="0" cy="0" :r="r" fill="none" stroke="currentColor" vector-effect="non-scaling-stroke"/>
        <circle v-for="(p,i) in edges" :key="'edge'+i" :cx="p[0]" :cy="p[1]" :r="g.outer/70" fill="#be7427"/>
        <circle v-if="g.center" :cx="g.center[0]-g.search[0]" :cy="g.center[1]-g.search[1]" :r="g.outer/30" fill="#008575"/>
      </svg>
    </figure>
    <figure v-if="section.length">
      <figcaption>{{label('轴向截面：实测 / 插值','Axial section: observed / interpolated')}} ({{g?.unit}}) · {{evidence.section_row}}</figcaption>
      <svg viewBox="0 0 210 105" role="img" :aria-label="label('实测与插值截面','Observed and interpolated section')">
        <circle v-for="(p,i) in section" :key="i" :cx="p.x" :cy="p.y" r="2" :fill="p.observed?'#008575':'#be7427'"><title>{{formatMeasurement(p.z,g?.unit)}} {{g?.unit}}</title></circle>
      </svg>
    </figure>
  </section>
</template>
<script setup lang="ts">
import {computed} from 'vue'
import {useI18n} from 'vue-i18n'
import {object} from './form'
import {siteGeometry} from './site-display'
import {geometryOptionLabel} from './field-options'
import {formatMeasurement} from '@/shared/ui/image-viewer/result-format'
type XY=[number,number]
const props=defineProps<{rows:Record<string,unknown>[];selectedIndex:number|null}>()
const emit=defineEmits<{select:[index:number]}>()
const {locale}=useI18n(), label=(cn:string,en:string)=>locale.value==='zh-CN'?cn:en
const pair=(v:unknown):v is XY=>Array.isArray(v)&&v.length===2&&v.every(Number.isFinite)
function read(row:Record<string,unknown>|undefined){
  const s=siteGeometry(row)
  if(!s||!pair(s.search)||!Number.isFinite(s.outer)||Number(s.outer)<=0)return null
  return {search:s.search,center:pair(s.center)?s.center:null,outer:Number(s.outer),inner:Number(s.inner),disk:Number(s.disk),unit:s.unit}
}
const sites=computed(()=>props.rows.flatMap((r,index)=>{const item=read(r);return item?[{index,id:r.id,state:r.state,xy:item.search}]:[]}))
const selected=computed(()=>props.selectedIndex===null?null:props.rows[props.selectedIndex])
const g=computed(()=>read(selected.value??undefined)),evidence=computed(()=>object(selected.value?.evidence))
const extents=computed(()=>{const x=sites.value.map(s=>s.xy[0]),y=sites.value.map(s=>s.xy[1]);return [Math.min(...x),Math.min(...y),Math.max(...x),Math.max(...y)] as const})
const radius=computed(()=>Math.max(1,(extents.value[2]-extents.value[0])/Math.max(4,Math.sqrt(sites.value.length)*3)))
const bounds=computed(()=>{const [x,y,X,Y]=extents.value,r=radius.value*2;return [x-r,y-r,X-x+2*r,Y-y+2*r].join(' ')})
const localBox=computed(()=>{const r=(g.value?.outer??1)*1.1;return [-r,-r,2*r,2*r].join(' ')})
function records(encoded:unknown,stride:number,maximum:number){
  if(typeof encoded!=='string'||!encoded||encoded.length>4*Math.ceil(maximum*stride/3))return null
  try{const bytes=Uint8Array.from(atob(encoded),v=>v.charCodeAt(0))
    return bytes.length%stride===0&&bytes.length<=maximum*stride?new DataView(bytes.buffer):null
  }catch{return null}
}
const edges=computed(()=>{const e=records(evidence.value.edge_xy_i32le,8,96),s=g.value?.search;if(!e||!s)return []
  // 后端使用偶数舍入；在半像素处仍按后端实际窗口定位。
  const pixel=(n:number)=>n%1===0.5?2*Math.round(n/2):Math.round(n)
  return Array.from({length:e.byteLength/8},(_,i)=>[e.getInt32(8*i,true)+pixel(s[0])-s[0],e.getInt32(8*i+4,true)+pixel(s[1])-s[1]])})
const section=computed(()=>{const e=records(evidence.value.section_x_z_seen_le,13,49)
  if(!e?.byteLength)return []
  const z:number[]=[],x:number[]=[],m:boolean[]=[]
  for(let i=0;i<e.byteLength;i+=13){
    const h=e.getFloat64(i+4,true),seen=e.getUint8(i+12);if(!Number.isFinite(h)||seen>1)return []
    x.push(e.getInt32(i,true));z.push(h);m.push(seen===1)
  }
  const lo=Math.min(...z),span=Math.max(...z)-lo,first=Math.min(...x),width=Math.max(...x)-first
  return z.map((v,i)=>({z:v,observed:m[i],x:5+200*(x[i]-first)/(width||1),y:100-95*(v-lo)/(span||1)}))})
</script>
<style scoped>
.site-results{display:flex;gap:12px;flex-wrap:wrap;align-items:flex-start;color:var(--am-text);overflow:auto;max-height:40%}.site-results figure{margin:0;min-width:150px;flex:1}.site-results figcaption{font-size:12px}.site-results svg{display:block;width:100%;height:135px}.site-results figure:first-child circle{cursor:pointer}
</style>
