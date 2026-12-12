<template>
  <button type="button" class="geometry-open" :disabled="disabled" @click="show">{{ title }}</button>
  <Teleport to="body">
    <ConfirmDialog v-if="open" :title="title" size="wide" scroll-body confirm-variant="primary" :confirm-label="zh?'应用':'Apply'" :cancel-label="zh?'取消':'Cancel'" :confirm-disabled="disabled||!!issue"
      @confirm="apply" @cancel="open=false">
      <section class="site-form">
        <template v-if="layout || rings">
          <div class="tools"><button v-for="p in layout?anchors:radii" :key="p" type="button" :aria-pressed="pick===p" @click="pick=p">{{ displayName(p) }}</button></div>
          <RasterFileInspection v-if="upstream" :source-node-id="upstream" file-format="tiff" :disabled="disabled">
            <template #overview="{image,width,height}">
              <svg class="teach" :viewBox="'-0.5 -0.5 '+width+' '+height" role="img" :aria-label="title" @click="setPoint($event,width,height)">
                <image :href="image" x="-.5" y="-.5" :width="width" :height="height" preserveAspectRatio="none"/>
                <g v-for="dot in dots" :key="dot.id"><circle :cx="dot.x" :cy="dot.y" :r="width/620" :fill="dot.excluded?'#9da8ab':rings&&focused?.id===dot.id?'#ffb200':'#54ead8'"><title>{{ dot.id }}</title></circle></g>
                <text v-for="dot in dots.filter(d=>d.label)" :key="dot.id" :x="dot.x" :y="dot.y-width/420" :font-size="width/66" fill="white">{{dot.id}}</text>
              </svg>
              <figure v-if="rings&&focused" class="ring-detail">
                <figcaption>{{focused.id}} · {{displayName(pick)}}</figcaption>
                <svg class="teach" :viewBox="ringBox" role="img" :aria-label="focused.id" @click="setRadius">
                  <image :href="image" x="-.5" y="-.5" :width="width" :height="height" preserveAspectRatio="none"/>
                  <circle v-for="(key,i) in radii" :key="key" :cx="focused.x" :cy="focused.y" :r="Math.max(0,Number(draft[key])||0)" fill="none" :stroke="pick===key?'#ffb200':'#5eeed7'" :stroke-dasharray="i%2?'4 3':undefined" vector-effect="non-scaling-stroke"/>
                </svg>
              </figure>
            </template>
          </RasterFileInspection>
        </template>
        <fieldset v-for="group in fieldGroups" :key="group.title">
          <legend>{{group.title}}</legend>
          <GeometryFields :model-value="formValues" :fields="group.fields" @update:model-value="updateFields($event)"/>
        </fieldset>
        <label v-if="rings"><input v-model="draft.retain_ring_support" type="checkbox" :disabled="disabled"> {{ zh?'供本次板面测量复用实测环带':'Reuse observed rings for this run’s surface measurement' }}</label>
        <template v-if="kind==='surface-sections'">
          <fieldset v-for="(band,i) in bands" :key="i">
            <legend>{{zh?'截面':'Section'}} {{i+1}}</legend>
            <label>{{zh?'名称':'Name'}} <input :value="band.name" @input="updateBand(i,{...band,name:($event.target as HTMLInputElement).value})"></label>
            <GeometryFields :model-value="band" :fields="bandFields" @update:model-value="updateBand(i,$event)"/>
            <button type="button" :aria-label="zh?'删除截面':'Remove section'" @click="draft.bands=bands.filter((_,j)=>i!==j)"><Trash2 :size="16"/></button>
          </fieldset>
          <button type="button" :disabled="bands.length>=64" @click="draft.bands=[...bands,{}]"><Plus :size="16"/>{{zh?'截面':'Section'}}</button>
        </template>
        <template v-if="layout">
          <fieldset v-for="(range,i) in exclusions" :key="i"><legend>{{zh?'排除区':'Excluded range'}} {{i+1}}</legend>
            <GeometryFields :model-value="range" :fields="rangeFields" @update:model-value="updateRange(i,$event)"/>
            <button type="button" :aria-label="zh?'删除排除区':'Remove range'" @click="draft.exclusions=exclusions.filter((_,j)=>i!==j)"><Trash2 :size="16"/></button>
          </fieldset>
          <button type="button" @click="draft.exclusions=[...exclusions,{}]"><Plus :size="16"/>{{zh?'排除区':'Excluded range'}}</button>
        </template>
        <p v-if="issue" role="alert">{{issue}}</p>
      </section>
    </ConfirmDialog>
  </Teleport>
</template>
<script setup lang="ts">
import {computed,inject,ref,watch} from 'vue'
import {useI18n} from 'vue-i18n'
import {Plus,Trash2} from '@lucide/vue'
import ConfirmDialog from '@/shared/ui/components/ConfirmDialog.vue'
import {parameterEditorSourcesKey,parameterSourceSignature,type ParameterEditorSources} from '@/workflows/workflow-editor/parameters/editor-context'
import RasterFileInspection from './RasterFileInspection.vue'
import GeometryFields from './GeometryFields.vue'
import {copy,object,type Field,type Form} from './form'
defineOptions({inheritAttrs:false})
const props=defineProps<{modelValue:unknown;nodeType:string;disabled?:boolean;inputSources?:ParameterEditorSources}>()
const emit=defineEmits<{'update:modelValue':[Form]}>()
const zh=computed(()=>useLocale.value==='zh-CN'),{locale:useLocale}=useI18n()
const kind=computed(()=>props.nodeType.split('.').at(-1)??''),layout=computed(()=>kind.value==='array-sites')
const title=computed(()=>zh.value?(titles[kind.value]??kind.value):kind.value.replaceAll('-',' '))
const titles:Record<string,string>={'array-sites':'阵列示教','local-protrusions':'局部凸起','array-offsets':'阵列偏移','local-height-integral':'高度积分估计','terminal-coplanarity':'端点共面度','sampled-flatness':'实测表面平面度','surface-sections':'实测表面截面'}
const anchors=['origin','column_anchor','row_anchor'],pick=ref('origin')
const rings=computed(()=>kind.value==='local-protrusions'),radii=['core_radius','disk_radius','ring_inner','ring_outer']
const sourcesFor=inject(parameterEditorSourcesKey,undefined),selectedSite=ref('')
const arrayInput=computed(()=>props.inputSources?.sites?.find(s=>s.nodeTypeId==='custom.metrology3d.array-sites'))
const cloudSources=computed(()=>layout.value?props.inputSources:arrayInput.value?sourcesFor?.(arrayInput.value.nodeId):undefined)
const keys:Record<string,string[]>={'array-sites':['rows','columns',...anchors,'column_intervals','row_intervals'],
  'local-protrusions':['core_radius','disk_radius','ring_inner','ring_outer','min_core','min_disk','min_ring','presence_quantile','height_quantile','presence_height','center_fraction','noise_floor_raw'],
  'array-offsets':['min_distance','min_scale','scale_multiplier','iterations'],'surface-sections':['width','bin_length'],
  'terminal-coplanarity':['lower_fraction','upper_fraction','max_iterations'],'sampled-flatness':['layer_distance','grid_pitch','min_cell_count','zone_accuracy']}
const names:Record<string,string>={rows:'行数',columns:'列数',origin:'原点',column_anchor:'同行参照',row_anchor:'同列参照',column_intervals:'列间隔数',row_intervals:'行间隔数',
core_radius:'中央半径 (px)',disk_radius:'测量盘半径 (px)',ring_inner:'板环内半径 (px)',ring_outer:'板环外半径 (px)',min_core:'最少中央点数',min_disk:'最少盘内点数',min_ring:'最少板环点数',presence_quantile:'有无分位数',height_quantile:'高度分位数',presence_height:'凸起高度阈值',center_fraction:'中心权重起始比例',noise_floor_raw:'原码稳健尺度下界',
min_distance:'最小距离门限',min_scale:'尺度下界',scale_multiplier:'尺度倍数',iterations:'迭代上限',half_window:'支持方窗半宽 (px)',radius:'积分半径 (px)',height_threshold:'高度阈值',edge_band:'触边带宽 (px)',first_row:'起始行',last_row:'终止行',first_column:'起始列',last_column:'终止列',lower_fraction:'帽区起始分位',upper_fraction:'帽区终止分位',max_iterations:'迭代上限',layer_distance:'板层距离',grid_pitch:'代表格距',min_cell_count:'每格最少点数',zone_accuracy:'求解允许误差'}
const displayName=(k:string)=>zh.value?(({width:'带宽',bin_length:'分箱长度',start:'起点 U/V',end:'终点 U/V',method:'积分方法',max_support_distance:'最大支持距离（标定长度单位）'} as Record<string,string>)[k]??names[k]??k):k.replaceAll('_',' ')
const bandFields=computed<Field[]>(()=>['start','end'].map(path=>({path,label:displayName(path),type:'pair'})))
const percentages=['presence_quantile','height_quantile','center_fraction','lower_fraction','upper_fraction']
const activeKeys=computed(()=>kind.value==='local-height-integral'?['method','radius','height_threshold','edge_band',draft.value.method==='grid-nearest'?'max_support_distance':'half_window']:keys[kind.value]??[])
const fields=computed<Field[]>(()=>activeKeys.value.map(k=>({path:k,label:displayName(k),type:k==='method'?'select':anchors.includes(k)?'pair':'number',
  options:k==='method'?['grid-nearest','triangle-linear']:undefined,
  unit:anchors.includes(k)?'px':percentages.includes(k)?'%':undefined,
  components:anchors.includes(k)?(zh.value?['列 X','行 Y']:['Column X','Row Y']):undefined})))
const fieldGroups=computed(()=>{
  const definitions=layout.value?[
    [zh.value?'阵列大小':'Array size',['rows','columns']],
    [zh.value?'原图示教':'Image anchors',[...anchors,'column_intervals','row_intervals']],
  ] as const:rings.value?[
    [zh.value?'测量盘与背景环':'Disk and background ring',radii],
    [zh.value?'最少实测点数':'Minimum observed points',['min_core','min_disk','min_ring']],
    [zh.value?'高度与中心':'Height and center',['presence_quantile','height_quantile','presence_height','center_fraction','noise_floor_raw']],
  ] as const:[[title.value,activeKeys.value]] as const
  return definitions.map(([title,paths])=>({title,fields:fields.value.filter(f=>(paths as readonly string[]).includes(f.path))}))
})
const rangeFields=computed<Field[]>(()=>['first_row','last_row','first_column','last_column'].map(k=>({path:k,label:displayName(k),type:'number'})))
const open=ref(false),draft=ref<Form>({})
const formValues=computed(()=>Object.fromEntries(Object.entries(draft.value).map(([k,v])=>[k,percentages.includes(k)&&typeof v==='number'?Number((v*100).toPrecision(15)):v])))
function updateFields(next:Form){
  // 只换算实际编辑的百分数字段，不因改动其他参数而重舍入原配方。
  const result={...next}
  if(kind.value==='local-height-integral'&&next.method!==draft.value.method){
    delete result[next.method==='grid-nearest'?'half_window':'max_support_distance']
  }
  for(const k of percentages){
    if(!(k in next))continue
    const v=next[k]
    result[k]=Object.is(v,formValues.value[k])?draft.value[k]:typeof v==='number'?v/100:v
  }
  draft.value=result
}
const exclusions=computed<Form[]>(()=>Array.isArray(draft.value.exclusions)?draft.value.exclusions:[])
const bands=computed<Form[]>(()=>Array.isArray(draft.value.bands)?draft.value.bands:[])
function updateBand(i:number,next:Form){draft.value.bands=bands.value.map((r,j)=>i===j?next:r)}
const upstream=computed(()=>cloudSources.value?.cloud?.find(s=>s.nodeTypeId==='custom.metrology3d.raster-to-cloud'&&object(s.parameters.settings).file_format==='tiff')?.nodeId)
function updateRange(i:number,next:Form){draft.value.exclusions=exclusions.value.map((r,j)=>i===j?next:r)}
function show(){draft.value=copy(object(props.modelValue));if(layout.value&&!draft.value.exclusions)draft.value.exclusions=[];if(kind.value==='local-height-integral'&&draft.value.method===undefined)draft.value.method=draft.value.half_window!==undefined?'triangle-linear':'grid-nearest';pick.value=rings.value?'disk_radius':'origin';selectedSite.value='';open.value=true}
function apply(){if(!props.disabled&&!issue.value){emit('update:modelValue',copy(draft.value));open.value=false}}
watch([()=>props.nodeType,()=>props.modelValue,()=>props.disabled,()=>parameterSourceSignature(props.inputSources??{}),()=>parameterSourceSignature(cloudSources.value)],()=>{open.value=false})
function setPoint(e:MouseEvent,w:number,h:number){
  if(props.disabled)return
  const svg=e.currentTarget as SVGSVGElement, m=svg.getScreenCTM()
  if(!m)return
  const p=new DOMPoint(e.clientX,e.clientY).matrixTransform(m.inverse())
  if(p.x<-.5||p.y<-.5||p.x>=w-.5||p.y>=h-.5)return
  if(rings.value){
    let distance=12/Math.hypot(m.a,m.b),id=''
    for(const d of dots.value){const delta=Math.hypot(p.x-d.x,p.y-d.y)
      if(delta<distance){distance=delta;id=d.excluded?'':d.id}}
    if(id)selectedSite.value=id
    return
  }
  draft.value={...draft.value,[pick.value]:[Math.round(p.x),Math.round(p.y)]}
}
const issue=computed(()=>{
  const d=draft.value,bad=zh.value?'检查数值、区间和示教方向':'Check values, ranges and teach direction'
  for(const f of fields.value){const v=d[f.path];if(f.type==='select'?!f.options?.includes(String(v)):f.type==='pair'?!(Array.isArray(v)&&v.length===2&&v.every(Number.isFinite)):!Number.isFinite(v))return (zh.value?'请填写：':'Enter: ')+f.label}
  const n=(k:string)=>Number(d[k])
  const positiveInts=['min_core','min_disk','min_ring','iterations','max_iterations','half_window','min_cell_count']
  for(const f of fields.value){
    if(positiveInts.includes(f.path)&&!Number.isSafeInteger(d[f.path]))return displayName(f.path)
    if(f.type==='number' && !(layout.value || ['presence_quantile','height_quantile','center_fraction','lower_fraction','upper_fraction'].includes(f.path)) && n(f.path)<=0)return displayName(f.path)
    if(['presence_quantile','height_quantile','center_fraction','lower_fraction','upper_fraction'].includes(f.path)&&(n(f.path)<0||n(f.path)>1))return displayName(f.path)
  }
  if(rings.value){
    if(!(n('core_radius')<=n('disk_radius')&&n('disk_radius')<n('ring_inner')&&n('ring_inner')<n('ring_outer')))return zh.value?'半径顺序：中央 ≤ 测量盘 < 背景环内半径 < 背景环外半径':'Radii: core ≤ disk < inner ring < outer ring'
    if(n('min_ring')<6||n('min_core')>n('min_disk'))return zh.value?'背景环至少 6 个点；中央最少点数不能超过盘内最少点数':'Ring needs at least 6 points; core minimum cannot exceed disk minimum'
    if(n('presence_quantile')>n('height_quantile')||n('center_fraction')>=1)return zh.value?'有无分位数不能超过高度分位数；中心权重起始比例必须小于 100%':'Presence percentile cannot exceed height percentile; center fraction must be below 100%'
  }
  if(kind.value==='terminal-coplanarity'&&!(n('lower_fraction')<n('upper_fraction')&&n('max_iterations')<=100))return bad
  if(kind.value==='local-height-integral'&&!(n('edge_band')<n('radius')&&(d.method==='grid-nearest'||n('radius')<=n('half_window'))))return bad
  if(kind.value==='array-offsets'&&n('iterations')>100)return displayName('iterations')
  if(kind.value==='surface-sections'){
    const unique=new Set(),pair=(v:unknown):v is number[]=>Array.isArray(v)&&v.length===2&&v.every(Number.isFinite)
    if(!bands.value.length||bands.value.length>64)return bad
    for(const b of bands.value){
      if(typeof b.name!=='string'||!/^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$/.test(b.name)||unique.has(b.name)||!pair(b.start)||!pair(b.end)||b.start.every((v,i)=>v===(b.end as number[])[i]))return bad
      unique.add(b.name)
    }
  }
  if(layout.value){const [o,c,r]=anchors.map(k=>d[k] as number[]) as [number[],number[],number[]]
    if(!['rows','columns','column_intervals','row_intervals'].every(k=>Number.isSafeInteger(d[k])&&Number(d[k])>0)||Number(d.rows)*Number(d.columns)>8192||Number(d.column_intervals)>=Number(d.columns)||Number(d.row_intervals)>=Number(d.rows))return bad
    if((c[0]!-o[0]!)*(r[1]!-o[1]!)-(r[0]!-o[0]!)*(c[1]!-o[1]!)<=0)return bad
    if(exclusions.value.some(a=>!rangeFields.value.every(f=>Number.isSafeInteger(a[f.path])&&Number(a[f.path])>=1)||Number(a.first_row)>Number(a.last_row)||Number(a.last_row)>Number(d.rows)||Number(a.first_column)>Number(a.last_column)||Number(a.last_column)>Number(d.columns)))return bad
    const skipped=new Set<number>()
    for(const a of exclusions.value)for(let i=Number(a.first_row);i<=Number(a.last_row);i++)for(let j=Number(a.first_column);j<=Number(a.last_column);j++){
      const k=(i-1)*Number(d.columns)+j
      if(skipped.has(k))return zh.value?'排除区重叠':'Overlapping exclusions'
      skipped.add(k)
    }
    if(skipped.size===Number(d.rows)*Number(d.columns))return zh.value?'无评价位置':'No evaluation sites'
  }
  return ''
})
const dots=computed(()=>{
  const out:{id:string;x:number;y:number;excluded:boolean;label:boolean}[]=[]
  if(!(layout.value||rings.value)||layout.value&&issue.value)return out
  const d=layout.value?draft.value:object(arrayInput.value?.parameters.settings),o=d.origin as number[],c=d.column_anchor as number[],r=d.row_anchor as number[]
  if(![o,c,r].every(p=>Array.isArray(p)&&p.length===2&&p.every(Number.isFinite))||
    ![d.rows,d.columns,d.column_intervals,d.row_intervals].every(v=>Number.isSafeInteger(v)&&Number(v)>0)||Number(d.rows)*Number(d.columns)>8192)return out
  const skipped=Array.isArray(d.exclusions)?d.exclusions.map(object):[]
  for(let i=0;i<Number(d.rows);i++)for(let j=0;j<Number(d.columns);j++)out.push({id:'R'+String(i+1).padStart(2,'0')+'C'+String(j+1).padStart(2,'0'),
    x:o[0]!+(c[0]!-o[0]!)*j/Number(d.column_intervals)+(r[0]!-o[0]!)*i/Number(d.row_intervals),
    y:o[1]!+(c[1]!-o[1]!)*j/Number(d.column_intervals)+(r[1]!-o[1]!)*i/Number(d.row_intervals),
    excluded:skipped.some(e=>i+1>=Number(e.first_row)&&i+1<=Number(e.last_row)&&j+1>=Number(e.first_column)&&j+1<=Number(e.last_column)),
    label:(i===0&&j===0)||(i===0&&j===Number(d.column_intervals))||(j===0&&i===Number(d.row_intervals))})
  return out
})
const focused=computed(()=>dots.value.find(d=>d.id===selectedSite.value&&!d.excluded)??dots.value.find(d=>!d.excluded))
const ringBox=computed(()=>{const d=focused.value,r=Math.max(1,...radii.map(k=>Number(draft.value[k])||0))*1.35
  return d?[d.x-r,d.y-r,2*r,2*r].join(' '):'0 0 1 1'})
function setRadius(event:MouseEvent){
  const d=focused.value,m=(event.currentTarget as SVGSVGElement).getScreenCTM()
  if(!d||!m||props.disabled||!radii.includes(pick.value))return
  const p=new DOMPoint(event.clientX,event.clientY).matrixTransform(m.inverse())
  draft.value={...draft.value,[pick.value]:Math.round(100*Math.hypot(p.x-d.x,p.y-d.y))/100}
}
</script>
<style scoped src="./editor.css"></style>
<style scoped>
.site-form{display:grid;gap:12px}.site-form button{display:inline-flex;align-items:center;gap:6px;padding:5px 9px;background:var(--am-input);color:var(--am-text);border:1px solid var(--am-border);border-radius:4px}.tools{display:flex;gap:6px}.tools [aria-pressed=true]{font-weight:700;border-color:currentColor}.teach{width:100%;max-height:52vh;background:#121718;cursor:crosshair}fieldset{min-width:0;border:1px solid var(--am-border)}
</style>
