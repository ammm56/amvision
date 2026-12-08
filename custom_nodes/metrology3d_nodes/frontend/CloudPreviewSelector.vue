<template>
  <section class="preview-source">
    <div v-if="ports.length" class="input-preview">
      <label>{{ zh?'本节点点云输入':'This node input' }}<UiSelect v-model="inputPort" :options="[...(ports ?? []).flatMap((port) => [{ value: port, label: String(port), disabled: false }])]" floating /></label>
      <button :disabled="!connected||busy||state().phase==='running'" @click="loadInput(false)"><RefreshCw :size="16" />{{ zh?'查看输入点云':'Preview input cloud' }}</button>
      <button v-if="localRegion!==undefined" :disabled="!localRegion||!connected||busy||state().phase==='running'" @click="loadInput(true)"><ScanSearch :size="16" />{{ zh?'查看 ROI 内点云':'Preview cloud inside ROI' }}</button>
    </div>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-if="state().error" role="alert">{{ state().error }}</p>
    <label>{{ zh?'点云显示':'Point cloud view' }}<UiSelect :model-value="modelValue" @change="emit('update:modelValue',String($event))" :options="[...[{ value: '', label: String(zh?'未选择':'None'), disabled: false }], ...(views ?? []).flatMap((view) => [{ value: view.id, label: String(view.label) + ' · ' + String(space(view)), disabled: false }])]" floating /></label>
    <p v-if="changed" role="status">{{ zh?'参数已修改，结果未更新':'Parameters changed; results not updated' }}</p>
    <p v-if="selected" class="source-identity" :title="state().runId">{{ selected.id }} · {{ space(selected) }}</p>
    <p v-else role="status">{{ message }}</p>
    <p v-if="localRun&&localRun===state().runId&&selected" role="status">{{ zh?'局部输入显示':'Local input view' }}</p>
  </section>
</template>
<script setup lang="ts">
import UiSelect from '@/shared/ui/components/Select.vue'
import {computed,inject,onBeforeUnmount,ref,watch} from 'vue'
import {RefreshCw,ScanSearch} from '@lucide/vue'
import type {WorkflowJsonObject} from '@/workflows/workflow-editor/types'
import {useI18n} from 'vue-i18n'
import {parameterPreviewStateKey,parameterNodeContextKey,parameterInputPreviewKey,parameterPreviewResetKey,parameterSourceSignature,type ParameterCloudPreview} from '@/workflows/workflow-editor/parameters/editor-context'
import {object} from './form'
const props=defineProps<{modelValue:string;previews:ParameterCloudPreview[];changed?:boolean;autoSelectSingle?:boolean;localRegion?:WorkflowJsonObject|null;allowedPorts?:string[]}>(),emit=defineEmits<{'update:modelValue':[value:string]}>()
const {locale}=useI18n(),zh=computed(()=>locale.value==='zh-CN')
const state=inject(parameterPreviewStateKey,()=>({runId:'',succeeded:false,phase:'idle' as const}))
const context=inject(parameterNodeContextKey,undefined),request=inject(parameterInputPreviewKey,undefined)
const reset=inject(parameterPreviewResetKey,undefined),acceptedRun=ref(''),localRun=ref(''),localRequest=ref(false)
const ports=computed(()=>(context?.().cloudPorts??[]).filter(port=>!props.allowedPorts||props.allowedPorts.includes(port))),inputPort=ref(''),busy=ref(false),error=ref('')
let generation=0
function invalidateRequest(){
  const owned=busy.value||!!acceptedRun.value&&acceptedRun.value===state().runId
  generation++;busy.value=false;error.value='';acceptedRun.value='';localRun.value='';localRequest.value=false
  if(owned)reset?.()
}
onBeforeUnmount(invalidateRequest)
watch(ports,values=>{if(!values.includes(inputPort.value))inputPort.value=values[0]??''},{immediate:true})
const source=computed(()=>{const sources=context?.().sources[inputPort.value]??[];return sources.length===1?sources[0]:undefined})
const connected=computed(()=>!!source.value&&!!request)
const views=computed(()=>ports.value.length?props.previews.filter(view=>view.sourceNodeId===source.value?.nodeId&&view.sourcePort===source.value?.outputPort):props.previews)
const selected=computed(()=>views.value.find(v=>v.id===props.modelValue))
watch([()=>inputPort.value,()=>context?.().nodeId,()=>parameterSourceSignature(context?.().sources),()=>state().inputRevision],()=>{invalidateRequest();emit('update:modelValue','')},{flush:'sync'})
watch(()=>JSON.stringify(props.localRegion),()=>{if(localRequest.value||localRun.value===state().runId&&!!localRun.value){invalidateRequest();emit('update:modelValue','')}},{flush:'sync'})
watch(()=>[views.value.map(view=>view.id).join('|'),props.modelValue,props.autoSelectSingle],()=>{
  // 自动选择与失效清除由同一组件负责，避免父子 post watcher 相互覆盖。
  const automatic=props.autoSelectSingle||!!source.value&&ports.value.length>0
  if(!selected.value)emit('update:modelValue',automatic&&views.value.length===1?views.value[0]!.id:'')
},{immediate:true,flush:'post'})
async function loadInput(local=false){
  if(!connected.value||busy.value||local&&!props.localRegion)return
  const display=local?{region:JSON.parse(JSON.stringify(props.localRegion)) as WorkflowJsonObject}:undefined
  const ticket=++generation,previousRun=state().runId;busy.value=true;error.value='';acceptedRun.value='';localRun.value='';localRequest.value=local
  try{
    if(display)await request!(context!().nodeId,inputPort.value,undefined,()=>ticket===generation,display)
    else await request!(context!().nodeId,inputPort.value,undefined,()=>ticket===generation)
    if(ticket===generation&&state().runId!==previousRun){acceptedRun.value=state().runId;if(local)localRun.value=state().runId}
  }catch(cause){if(ticket===generation)error.value=cause instanceof Error?cause.message:String(cause)}finally{if(ticket===generation)busy.value=false}
}
const message=computed(()=>{
  if(ports.value.length&&!source.value)return zh.value?'点云输入需连接唯一上游':'Connect a unique upstream cloud'
  if(views.value.length)return zh.value?'尚未选择当前显示':'Current display not selected'
  const phase=state().phase
  return phase==='running'?(zh.value?'当前 Preview 正在运行':'Current Preview is running'):phase==='failed'?(zh.value?'当前 Preview 未成功':'Current Preview did not succeed'):phase==='stale'?(zh.value?'结果已过期，需重新 Preview':'Results expired; Preview required'):(zh.value?'没有当前成功运行的三维显示':'No 3D display from a current successful run')
})
function space(view:ParameterCloudPreview){const s=object(view.payload.spatial);return `${s.frame_id??'-'} / ${s.length_unit??'-'}`}
</script>
<style scoped>
.preview-source{display:grid;gap:6px;min-width:0}label{display:grid;gap:4px;font-size:12px}select{width:100%;min-width:0;padding:6px;border:1px solid var(--am-border);border-radius:4px;background:var(--am-input);color:var(--am-text)}p{margin:0;font-size:12px;overflow-wrap:anywhere}.source-identity{color:var(--am-text-muted)}
.input-preview{display:flex;align-items:end;gap:8px;flex-wrap:wrap}.input-preview label{flex:1;min-width:100px}.input-preview button{display:flex;align-items:center;gap:6px;padding:7px;border:1px solid var(--am-border);border-radius:4px;background:var(--am-input);color:var(--am-text)}
@container(min-width:650px){.preview-source{grid-template-columns:minmax(0,1fr) minmax(0,1fr);align-items:end}.preview-source>p{grid-column:1/-1}}
</style>
