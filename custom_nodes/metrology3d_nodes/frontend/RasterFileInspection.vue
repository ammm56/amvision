<template>
  <section class="raster-inspection" :aria-label="label('文件检查','File inspection')">
    <button type="button" :disabled="unavailable || !!rangeIssue" @click="inspect">
      <FileSearch :size="16" />{{ label('检查本次文件','Inspect current file') }}
    </button>
    <fieldset :disabled="unavailable" class="display-range">
      <legend>{{ label('原值显示范围','Raw display range') }}</legend>
      <GeometryFields v-model="rangeDraft" :fields="rangeFields" />
      <div class="range-actions">
        <button type="button" :disabled="unavailable || !!rangeIssue" :title="label('应用显示范围','Apply display range')" :aria-label="label('应用显示范围','Apply display range')" @click="inspect"><SlidersHorizontal :size="16" /></button>
        <button type="button" :disabled="unavailable" :title="label('恢复采样范围','Reset to sampled range')" :aria-label="label('恢复采样范围','Reset to sampled range')" @click="resetRange"><RotateCcw :size="16" /></button>
      </div>
      <p v-if="rangeIssue" role="alert">{{ rangeIssue }}</p>
    </fieldset>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-else-if="pending && state().error" role="alert">{{ state().error }}</p>
    <p v-else-if="busy || (pending && state().phase==='running')" role="status">{{ label('正在检查','Inspecting') }}</p>
    <slot v-if="currentDisplay?.image?.src && facts" name="overview" :image="currentDisplay.image.src" :width="Number(facts.width)" :height="Number(facts.height)">
    <button class="overview" type="button" :aria-label="label('打开原值概览','Open raw overview')" @click="viewerOpen=true">
      <img :src="currentDisplay.image.src" :alt="label('原始标量采样概览','Sampled raw scalar overview')" @pointermove="locateSample" @pointerleave="samplePixel=null" />
    </button>
    </slot>
    <dl v-if="facts">
      <dt>{{ label('文件','File') }}</dt><dd>{{ facts.file_name }}</dd>
      <dt>{{ label('列 × 行','Columns × rows') }}</dt><dd>{{ facts.width }} × {{ facts.height }}</dd>
      <dt>{{ label('原始类型','Raw type') }}</dt><dd>{{ facts.dtype }} · {{ byteOrder }}</dd>
      <dt>{{ label('文件大小','File size') }}</dt><dd>{{ facts.content_length.toLocaleString() }} B</dd>
      <dt>{{ label('结构','Structure') }}</dt><dd>{{ facts.pages }} {{ label('页','page') }} · {{ facts.channels }} {{ label('通道','channel') }} · {{ layoutLabel }}</dd>
      <dt>{{ label('编码','Encoding') }}</dt><dd>{{ compressionLabel }}</dd>
      <dt>{{ label('概览采样','Overview samples') }}</dt><dd>{{ overview.width }} × {{ overview.height }} · {{ overview.sample_count }}</dd>
      <dt>{{ label('对应原像素（列，行）','Source sample (column, row)') }}</dt><dd>{{ samplePixel ? `${samplePixel[0]}, ${samplePixel[1]}` : '—' }}</dd>
      <dt>{{ label('采样原值范围','Sampled raw range') }}</dt><dd>{{ overview.sample_min ?? '—' }} ～ {{ overview.sample_max ?? '—' }}</dd>
      <dt>{{ label('当前图像色标','Current image scale') }}</dt><dd>{{ overview.display_min ?? '—' }} ～ {{ overview.display_max ?? '—' }}</dd>
      <dt>{{ label('非有限采样数','Nonfinite samples') }}</dt><dd>{{ overview.nonfinite_count }} · {{ label('洋红','Magenta') }}</dd>
      <dt>{{ label('结构检查','Structure check') }}</dt><dd>{{ label('通过','Passed') }}</dd>
      <dt>{{ label('全像素校验','Full pixel validation') }}</dt><dd>{{ label('未执行','Not performed') }}</dd>
      <dt>{{ label('物理标定','Physical calibration') }}</dt><dd>{{ label('未应用','Not applied') }}</dd>
    </dl>
    <p v-else-if="!busy && state().phase!=='running' && !error" role="status">{{ label('尚无当前文件检查结果','No current file inspection') }}</p>
  </section>
  <ImageViewer v-if="facts && currentDisplay?.image" :open="viewerOpen" :image="currentDisplay.image" preview-disabled dialog-layer @close="viewerOpen=false" />
</template>

<script setup lang="ts">
import { computed, inject, onBeforeUnmount, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { FileSearch, RotateCcw, SlidersHorizontal } from '@lucide/vue'
import ImageViewer from '@/shared/ui/components/ImageViewer.vue'
import { parameterInputDisplaysKey, parameterInputPreviewKey, parameterNodeContextKey, parameterPreviewStateKey, parameterPreviewResetKey, parameterSourceSignature } from '@/workflows/workflow-editor/parameters/editor-context'
import GeometryFields from './GeometryFields.vue'
import { object, type Form, type Field } from './form'

const props=defineProps<{fileFormat:unknown;disabled?:boolean;sourceNodeId?:string}>()
const {locale}=useI18n(),label=(cn:string,en:string)=>locale.value==='zh-CN'?cn:en
const request=inject(parameterInputPreviewKey,undefined),context=inject(parameterNodeContextKey,undefined)
const targetId=computed(()=>props.sourceNodeId??context?.().nodeId)
const displays=inject(parameterInputDisplaysKey,()=>[]),state=inject(parameterPreviewStateKey,()=>({runId:'',succeeded:false}))
const reset=inject(parameterPreviewResetKey,undefined)
const busy=ref(false),pending=ref(false),error=ref(''),acceptedRun=ref('')
const samplePixel=ref<[number,number]|null>(null)
const viewerOpen=ref(false)
const rangeDraft=ref<Form>({minimum:null,maximum:null})
const rangeFields=computed<Field[]>(()=>[
  {path:'minimum',label:label('显示下限','Display minimum'),type:'number'},
  {path:'maximum',label:label('显示上限','Display maximum'),type:'number'},
])
const rangeIssue=computed(()=>{
  const {minimum,maximum}=rangeDraft.value
  if(minimum===null&&maximum===null)return ''
  return typeof minimum==='number'&&typeof maximum==='number'&&Number.isFinite(minimum)&&Number.isFinite(maximum)&&minimum<maximum
    ?'':label('显示上下限须为有限数值，且下限小于上限','Display bounds must be finite, with minimum less than maximum')
})
const supported=computed(()=>['npy','png','tiff'].includes(String(props.fileFormat)))
const unavailable=computed(()=>props.disabled||busy.value||state().phase==='running'||!request||!context||!supported.value)
let generation=0
function invalidate(){
  const owned=busy.value||!!acceptedRun.value&&acceptedRun.value===state().runId
  generation++;busy.value=false;pending.value=false;error.value='';acceptedRun.value='';samplePixel.value=null;viewerOpen.value=false;rangeDraft.value={minimum:null,maximum:null}
  if(owned)reset?.()
}
watch([()=>props.fileFormat,()=>props.disabled,targetId,()=>context?.().nodeId,()=>parameterSourceSignature(context?.().sources),()=>state().inputRevision],invalidate,{flush:'sync'})
onBeforeUnmount(invalidate)
const currentDisplay=computed(()=>{
  if(!state().succeeded||!acceptedRun.value||state().runId!==acceptedRun.value||!context)return null
  const values=displays(targetId.value!,'file').filter(item=>item.runId===acceptedRun.value&&item.payload.type==='image-preview')
  if(values.length!==1)return null
  return values[0]!
})
const facts=computed(()=>{
  const value=object(currentDisplay.value?.payload.value)
  if(value.format_id!=='amvision.raster-file-inspection.v1'||value.file_format!==props.fileFormat||value.structure_checked!==true||value.pixels_checked!==false||value.calibration_applied!==false)return null
  if(!['width','height','content_length'].every(key=>Number.isSafeInteger(value[key])&&Number(value[key])>0)||typeof value.file_name!=='string'||typeof value.dtype!=='string')return null
  return value as typeof value & {content_length:number}
})
const overview=computed(()=>object(facts.value?.overview))
watch(currentDisplay,()=>{samplePixel.value=null;viewerOpen.value=false},{flush:'sync'})
function locateSample(event:PointerEvent){
  samplePixel.value=null
  if(!facts.value||overview.value.sampling!=='endpoint-grid-floor')return
  const image=event.currentTarget as HTMLImageElement,box=image.getBoundingClientRect()
  const w=Number(overview.value.width),h=Number(overview.value.height)
  if(!(w>0&&h>0&&box.width>0&&box.height>0))return
  const scale=Math.min(box.width/w,box.height/h)
  const x=event.clientX-box.left-(box.width-w*scale)/2,y=event.clientY-box.top-(box.height-h*scale)/2
  if(x<0||y<0||x>=w*scale||y>=h*scale)return
  const column=Math.floor(x/scale),row=Math.floor(y/scale)
  samplePixel.value=[w===1?0:Math.floor(column*(Number(facts.value.width)-1)/(w-1)),h===1?0:Math.floor(row*(Number(facts.value.height)-1)/(h-1))]
}
const byteOrder=computed(()=>facts.value?.byte_order==='little'?label('小端','Little endian'):facts.value?.byte_order==='big'?label('大端','Big endian'):label('无字节序区别','Byte order not applicable'))
const layoutLabel=computed(()=>( {strip:label('条带','Strips'),tile:label('分块','Tiles'),array:label('数组','Array'),png:'PNG'} as Record<string,string>)[String(facts.value?.layout)]??'—')
const compressionLabel=computed(()=>( {1:label('无压缩','Uncompressed'),5:'LZW',8:'Deflate',32946:'Deflate',32773:'PackBits'} as Record<string,string>)[String(facts.value?.compression)]??'—')
async function inspect(){
  if(!request||!context||unavailable.value||rangeIssue.value)return
  const ticket=++generation,previousRun=state().runId
  busy.value=true;pending.value=true;error.value='';acceptedRun.value=''
  try{
    const parameters:Record<string,unknown>={settings:{kind:'file',file_format:String(props.fileFormat)}}
    if(rangeDraft.value.minimum!==null)parameters.overview_range={minimum:rangeDraft.value.minimum,maximum:rangeDraft.value.maximum}
    await request(targetId.value!,'file',parameters,()=>ticket===generation)
    if(ticket===generation&&state().runId!==previousRun)acceptedRun.value=state().runId
  }catch(cause){if(ticket===generation)error.value=cause instanceof Error?cause.message:String(cause)}
  finally{if(ticket===generation)busy.value=false}
}
function resetRange(){if(unavailable.value)return;rangeDraft.value={minimum:null,maximum:null};void inspect()}
</script>

<style scoped>
.raster-inspection{display:grid;gap:8px;min-width:0;padding-bottom:12px;border-bottom:1px solid var(--am-border)}
button{display:flex;align-items:center;justify-content:center;gap:6px;min-height:34px;padding:6px 10px;border:1px solid var(--am-border);border-radius:4px;background:var(--am-input);color:var(--am-text)}
button:disabled{opacity:.55;cursor:not-allowed}dl{display:grid;grid-template-columns:minmax(90px,auto) minmax(0,1fr);gap:6px 12px;margin:0;font-size:12px}dt{color:var(--am-text-muted)}dd{margin:0;overflow-wrap:anywhere}p{margin:0;font-size:12px;overflow-wrap:anywhere}
.overview{padding:0;width:100%;height:240px;background:#141719;overflow:hidden}.overview img{width:100%;height:100%;object-fit:contain}
.display-range{min-width:0;margin:0;padding:8px;border:1px solid var(--am-border)}.display-range legend{font-size:12px}.range-actions{display:flex;justify-content:flex-end;gap:6px;margin-top:8px}.range-actions button{width:34px;padding:6px}
</style>
