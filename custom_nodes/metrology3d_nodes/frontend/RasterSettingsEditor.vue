<template>
  <button class="geometry-open" :disabled="disabled" @click="show">{{ label('标定栅格','Calibrated raster') }}</button>
  <Teleport to="body">
    <ConfirmDialog v-if="open" class="geometry-dialog" :title="label('标定栅格转点云','Raster to cloud')" size="wide" scroll-body
      :confirm-label="label('应用','Apply')" :cancel-label="label('取消','Cancel')" :confirm-disabled="disabled||!rasterValid(draft)" @confirm="apply" @cancel="open=false">
      <MetrologyWorkspace>
        <template #parameters>
          <label>{{ label('输入来源','Input source') }}<UiSelect aria-label="Input source" :model-value="draft.kind" @change="changeInput" :options="[...[{ value: 'file', label: String(label('文件','File')), disabled: false }], ...[{ value: 'local-array', label: String(label('同机标定数组','Same-host calibrated array')), disabled: false }]]" floating /></label>
          <dl v-if="draft.kind==='local-array'"><dt>{{ label('标定来源','Calibration source') }}</dt><dd>{{ label('本次载荷','Current payload') }}</dd></dl>
          <template v-else>
            <GeometryFields v-model="draft" :fields="inputFields" />
            <RasterFileInspection :file-format="draft.file_format" :disabled="disabled" />
            <label class="expected-toggle"><input type="checkbox" :checked="draft.expected!==null" @change="toggleExpected">{{ label('检查文件期望条件','Check expected file properties') }}</label>
            <GeometryFields v-if="draft.expected!==null" v-model="draft" :fields="expectedFields" />
            <label v-if="draft.expected!==null">{{ label('期望类型','Expected type') }}<UiSelect :model-value="object(draft.expected).dtype as string|null" @change="draft=put(draft,'expected.dtype',$event)" :options="[{value:null,label:label('不限制','Unrestricted')},...rasterDtypes.map(value=>({value,label:value}))]" floating /></label>
            <fieldset><legend>{{ label('标定身份与坐标','Calibration and coordinates') }}</legend><GeometryFields v-model="draft" :fields="identityFields" /></fieldset>
            <label>{{ label('投影模型','Projection model') }}<UiSelect aria-label="Projection model" :model-value="projection.kind" @change="changeProjection" :options="[...[{ value: 'rectified-pinhole', label: String(label('已去畸变针孔深度','Rectified pinhole depth')), disabled: false }], ...[{ value: 'orthographic-height', label: String(label('正交高度网格','Orthographic height grid')), disabled: false }]]" floating /></label>
            <label v-if="projection.kind==='rectified-pinhole'">{{ label('深度定义','Depth definition') }}<UiSelect v-model="projection.depth_kind" :options="[...[{ value: 'axial-z', label: String(label('轴向 Z','Axial Z')), disabled: false }], ...[{ value: 'ray-range', label: String(label('沿射线距离','Ray range')), disabled: false }]]" floating /></label>
            <GeometryFields v-model="draft" :fields="projectionFields" />
            <fieldset><legend>{{ label('尺度与无效值','Scale and invalid values') }}</legend><GeometryFields v-model="draft" :fields="valueFields" />
              <div class="sentinels"><span>{{ label('原始无效值','Raw invalid values') }}</span><button type="button" :title="label('添加无效值','Add invalid value')" :aria-label="label('添加无效值','Add invalid value')" @click="addSentinel"><Plus :size="16" /></button></div>
              <div v-for="(_,i) in sentinels" :key="i" class="sentinel"><input type="number" step="any" :aria-label="`${label('原始无效值','Raw invalid value')} ${i+1}`" :value="sentinels[i]??''" @input="setSentinel(i,$event)"><button type="button" :title="label('删除无效值','Remove invalid value')" :aria-label="label('删除无效值','Remove invalid value')" @click="removeSentinel(i)"><Trash2 :size="16" /></button></div>
            </fieldset>
          </template>
        </template>
        <template #view="{presentation}">
          <Button variant="secondary" :disabled="!canPreview" @click="previewCurrent"><Play :size="16" />{{ previewBusy?label('三维预览中','Previewing 3D'):label('预览当前标定','Preview current calibration') }}</Button>
          <p v-if="previewError" role="alert">{{ previewError }}</p>
          <CloudPreviewSelector v-model="previewId" :previews="previews" :changed="previewChanged" auto-select-single />
          <CloudViewer v-if="preview" :key="preview.id" :presentation="presentation" :payload="preview.payload" :project-id="preview.projectId" allow-pick />
        </template>
      </MetrologyWorkspace>
    </ConfirmDialog>
  </Teleport>
</template>
<script setup lang="ts">
import UiSelect from '@/shared/ui/components/Select.vue'
import {parameterSourceSignature} from '@/workflows/workflow-editor/parameters/editor-context'
import {computed,defineAsyncComponent,inject,onBeforeUnmount,ref,watch} from 'vue'
import {useI18n} from 'vue-i18n'
import {Plus,Trash2,Play} from '@lucide/vue'
import Button from '@/shared/ui/components/Button.vue'
import ConfirmDialog from '@/shared/ui/components/ConfirmDialog.vue'
import {parameterCloudPreviewsKey,parameterPreviewStateKey,parameterNodeContextKey,parameterNodePreviewKey,parameterPreviewResetKey,type ParameterEditorSources} from '@/workflows/workflow-editor/parameters/editor-context'
import type {WorkflowJsonObject} from '@/workflows/workflow-editor/types'
import GeometryFields from './GeometryFields.vue'
import RasterFileInspection from './RasterFileInspection.vue'
import MetrologyWorkspace from './MetrologyWorkspace.vue'
import CloudPreviewSelector from './CloudPreviewSelector.vue'
import {copy,object,put,type Form,type Field} from './form'
import {newProjection,newRasterInput,rasterDtypes,rasterValid} from './raster-form'
defineOptions({inheritAttrs:false})
const props=defineProps<{modelValue:unknown;nodeType:string;disabled?:boolean;inputSources?:ParameterEditorSources}>()
const emit=defineEmits<{'update:modelValue':[value:Form]}>()
const CloudViewer=defineAsyncComponent(()=>import('@/workflows/workflow-editor/point-cloud/CloudViewer.vue'))
const {locale}=useI18n(),label=(cn:string,en:string)=>locale.value==='zh-CN'?cn:en
const open=ref(false),draft=ref<Form>(newRasterInput()),previewId=ref('')
const raster=computed(()=>object(draft.value.calibration)),projection=computed(()=>object(raster.value.projection)),validity=computed(()=>object(raster.value.validity))
const sentinels=computed(()=>Array.isArray(validity.value.invalid_raw_values)?validity.value.invalid_raw_values:[])
const resolve=inject(parameterCloudPreviewsKey,()=>[]),state=inject(parameterPreviewStateKey,()=>({runId:'',succeeded:false}))
const context=inject(parameterNodeContextKey,undefined),runNode=inject(parameterNodePreviewKey,undefined),reset=inject(parameterPreviewResetKey,undefined)
const previewBusy=ref(false),previewError=ref(''),acceptedRun=ref(''),previewParameters=ref('')
let generation=0
const previewChanged=computed(()=>!!previewParameters.value&&JSON.stringify(draft.value)!==previewParameters.value)
const previews=computed(()=>state().succeeded&&acceptedRun.value===state().runId&&!previewChanged.value
  ?resolve().filter(view=>view.sourceNodeId===context?.().nodeId&&view.sourcePort==='cloud'):[])
const preview=computed(()=>previews.value.find(p=>p.id===previewId.value))
const canPreview=computed(()=>open.value&&!props.disabled&&!previewBusy.value&&state().phase!=='running'&&!!runNode&&!!context&&rasterValid(draft.value))
const field=(path:string,cn:string,en:string,type?:Field['type'],options?:string[]):Field=>({path,label:label(cn,en),type,options})
const inputFields=computed(()=>[field('file_format','文件格式','File format','select',['npy','png','tiff']),field('calibration.position_dtype','坐标存储类型','Position type','select',['float32','float64'])])
const expectedFields=computed(()=>[field('expected.width','期望列数（可留空）','Expected columns (optional)','number'),field('expected.height','期望行数（可留空）','Expected rows (optional)','number')])
const identityFields=computed(()=>[field('calibration.calibration_id','标定 ID','Calibration ID'),field('calibration.calibration_revision','标定修订','Calibration revision'),field('calibration.spatial.frame_id','输出坐标系','Output frame'),field('calibration.spatial.length_unit','长度单位','Length unit','select',['m','mm','um'])])
const projectionFields=computed(()=>projection.value.kind==='rectified-pinhole'?['fx','fy','cx','cy'].map(n=>field(`calibration.projection.${n}`,`${n}（像素）`,`${n} (pixels)`,'number')):[field('calibration.projection.origin','零行零列零高原点','Zero-height origin at row/column zero','vector'),field('calibration.projection.column_direction','列单位方向','Column unit direction','vector'),field('calibration.projection.row_direction','行单位方向','Row unit direction','vector'),field('calibration.projection.height_direction','高度单位方向','Height unit direction','vector'),field('calibration.projection.column_step','列步距','Column spacing','number'),field('calibration.projection.row_step','行步距','Row spacing','number')])
const valueFields=computed(()=>[field('calibration.value_scale','原值乘数','Raw multiplier','number'),field('calibration.value_offset','物理偏移','Physical offset','number'),field('calibration.validity.minimum','物理下限（空为不限）','Physical minimum (empty: unbounded)','number'),field('calibration.validity.maximum','物理上限（空为不限）','Physical maximum (empty: unbounded)','number')])
function show(){draft.value=props.modelValue&&typeof props.modelValue==='object'?copy(object(props.modelValue)):newRasterInput();if(draft.value.kind==='file'&&draft.value.expected===undefined)draft.value.expected=null;previewId.value='';open.value=true}
function invalidatePreview(){
  const owned=previewBusy.value||!!acceptedRun.value&&acceptedRun.value===state().runId
  generation++;previewBusy.value=false;previewError.value='';acceptedRun.value='';previewId.value=''
  if(owned)reset?.()
}
async function previewCurrent(){
  if(!canPreview.value||!runNode||!context)return
  const ticket=++generation,previous=state().runId
  previewBusy.value=true;previewError.value='';acceptedRun.value='';previewId.value=''
  previewParameters.value=JSON.stringify(draft.value)
  try{
    await runNode(context().nodeId,{settings:copy(draft.value)} as WorkflowJsonObject,()=>ticket===generation&&open.value)
    if(ticket===generation&&state().runId!==previous)acceptedRun.value=state().runId
  }catch(cause){if(ticket===generation)previewError.value=cause instanceof Error?cause.message:String(cause)}
  finally{if(ticket===generation)previewBusy.value=false}
}
function toggleExpected(e:Event){draft.value=put(draft.value,'expected',(e.target as HTMLInputElement).checked?{width:null,height:null,dtype:null}:null)}
function changeInput(e:string | number | boolean | null){draft.value=newRasterInput(String(e))}
function changeProjection(e:string | number | boolean | null){draft.value=put(draft.value,'calibration.projection',newProjection(String(e)))}
function setSentinel(i:number,e:Event){const values=[...sentinels.value],input=e.target as HTMLInputElement;values[i]=input.validity.badInput?NaN:input.value===''?null:Number(input.value);draft.value=put(draft.value,'calibration.validity.invalid_raw_values',values)}
function addSentinel(){draft.value=put(draft.value,'calibration.validity.invalid_raw_values',[...sentinels.value,null])}
function removeSentinel(i:number){draft.value=put(draft.value,'calibration.validity.invalid_raw_values',sentinels.value.filter((_,j)=>i!==j))}
function apply(){if(!props.disabled&&rasterValid(draft.value)){emit('update:modelValue',copy(draft.value));open.value=false}}
watch([()=>props.modelValue,()=>props.nodeType,()=>props.disabled,()=>context?.().nodeId,()=>parameterSourceSignature(props.inputSources)],()=>{open.value=false;invalidatePreview()},{flush:'sync'})
watch(()=>JSON.stringify(draft.value),invalidatePreview,{flush:'sync'})
watch(()=>state().inputRevision,invalidatePreview,{flush:'sync'})
watch(open,value=>{if(!value){invalidatePreview();previewParameters.value=''}},{flush:'sync'})
onBeforeUnmount(invalidatePreview)
</script>
<style src="./editor.css" scoped></style>
<style scoped>
.expected-toggle{display:flex;align-items:center;gap:8px}.expected-toggle input{width:auto}
label{display:grid;gap:6px;margin:10px 0;min-width:0}select,input{width:100%;min-width:0;background:var(--am-input);color:var(--am-text);border:1px solid var(--am-border);border-radius:4px;padding:6px}fieldset{margin:12px 0;padding:10px;border:1px solid var(--am-border);min-width:0}legend{font-size:13px}.sentinels,.sentinel{display:flex;align-items:center;gap:8px;margin-top:8px}.sentinels{justify-content:space-between}.sentinel button,.sentinels button{display:grid;place-items:center;flex:none;width:30px;height:30px}.geometry-dialog :deep(.confirm-dialog){width:min(1240px,calc(100vw - 36px))}
</style>
