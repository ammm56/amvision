<template>
  <button class="geometry-open" :disabled="disabled" @click="show">{{ title }} · {{ object(modelValue).item_id || (object(object(modelValue).mode).kind==='directional-references'?(zh?'同线多基准':'Multiple datums'):'-') }}</button>
  <Teleport to="body"><ConfirmDialog v-if="open" class="measurement-dialog" :title="title" size="wide" scroll-body confirm-variant="primary" :confirm-label="zh?'应用':'Apply'" :cancel-label="zh?'取消':'Cancel'" :confirm-disabled="!!issues.length||disabled" @confirm="apply" @cancel="open=false">
    <MetrologyWorkspace>
      <template #parameters>
      <section class="measurement-config">
        <label v-if="!height">{{ zh?'测量定义':'Measurement' }}<UiSelect :model-value="settings.kind" @change="changeMode(String($event))" :options="[{value:'local-thickness',label:zh?'分窗厚度 · 联合平面':'Window thickness · joint plane'},{value:'bilateral-thickness',label:zh?'分窗厚度 · 双侧插值':'Window thickness · bilateral tangent'},...[{ value: 'directional-planes', label: String(zh?'两平面方向距离':'Directional plane distance'), disabled: false }], ...[{ value: 'directional-references', label: String(zh?'同线多基准距离':'Same-line multiple datums'), disabled: false }], ...[{ value: 'roi-statistic', label: String(zh?'两区域统计差':'ROI statistic difference'), disabled: false }]]" floating /></label>
        <GeometryFields v-model="draft" :fields="identityFields" />
        <ThicknessSettingsForm v-if="thickness" ref="thicknessForm" v-model="draft" :scope="roiScope" :can-view="matchingRois.length>0" @view="roiView=$event" @visibility="hiddenRois=$event" @region="localRegion=$event" />
        <template v-else>
        <label v-if="!statistic">{{ zh?'查询来源':'Query source' }}<UiSelect :model-value="query.kind" @change="changeQuery(String($event))" :options="[...[{ value: 'configured', label: String(zh?'配置位置和方向':'Configured position and direction'), disabled: false }], ...[{ value: 'pose-uv', label: String(zh?'本次基准坐标 U/V':'Current datum U/V'), disabled: false }]]" floating /></label>
        <GeometryFields :model-value="settings" :fields="fields" :suggestions="suggestions" @update:model-value="setSettings" />
        <ReferenceMeasurementRows v-if="multiple" :model-value="settings.items" :unit="String(draft.length_unit??'')" :suggestions="suggestions" @update:model-value="setSettings({...settings,items:$event})" />
        <template v-if="!statistic&&!multiple">
          <label>{{ zh?'基准支持':'Datum support' }}<UiSelect :model-value="object(settings.reference_policy).kind" @change="changeReference(String($event))" :options="[...[{ value: 'measured-support', label: String(zh?'基准处需实测支持':'Measured support required'), disabled: false }], ...[{ value: 'plane-extension', label: String(zh?'基准平面有限延伸':'Bounded datum plane extension'), disabled: false }]]" floating /></label>
          <GeometryFields v-if="object(settings.reference_policy).kind==='plane-extension'" :model-value="settings" :fields="extensionFields" @update:model-value="setSettings" />
        </template>
        <template v-if="height"><GeometryFields v-model="draft" :fields="searchFields" /><details><summary>{{ zh?'目标局部平面':'Target local plane' }}</summary><GeometrySettingsForm :model-value="object(draft.plane_fit)" :plane="true" @update:model-value="draft=put(draft,'plane_fit',$event)" /></details></template>
        <label v-if="statistic">{{ zh?'统计量':'Statistic' }}<UiSelect :model-value="object(settings.statistic).kind" @change="changeStatistic(String($event))" :options="[...[{ value: 'mean', label: String(zh?'均值':'Mean'), disabled: false }], ...[{ value: 'median', label: String(zh?'中位数':'Median'), disabled: false }], ...[{ value: 'quantile', label: String(zh?'分位数':'Quantile'), disabled: false }]]" floating /></label>
        <GeometryFields v-if="statistic&&object(settings.statistic).kind==='quantile'" :model-value="settings" :fields="quantileFields" @update:model-value="setSettings" />
        <p v-if="candidate" role="status">{{ zh?'候选位置':'Candidate position' }}: {{ candidate.join(', ') }}</p>
        </template>
      </section>
      </template>
      <template #view="{presentation}">
      <section class="measurement-view"><CloudPreviewSelector v-model="previewId" :previews="previews" :changed="changed" :local-region="thickness?localRegion:undefined" :allowed-ports="thickness?['target']:undefined" />
        <RoiCreationTools v-if="thickness&&presentation!=='evidence'" ref="roiCreation" :roi="thicknessForm?.currentRoi" :payload="preview?.payload" :scope="thicknessForm?.regionKey??roiScope" @change="changeRoi" @active="creating=$event" />

        <CloudViewer v-if="preview" :key="preview.id" :presentation="presentation" :payload="preview.payload" :project-id="preview.projectId" :allow-pick="thickness||canPick" :pick-active="thickness?creating:undefined" :edit-rois="thickness?matchingRois:[]" :selected-roi-id="roiView.selectedId" :hidden-roi-ids="hiddenRois" :roi-scope="thicknessForm?.regionKey??roiScope" :candidate="candidate??undefined" @candidate="thickness?roiCreation?.pick($event):pick($event)" @roi-change="changeRoi" />

      </section>
      </template>
      <template #advanced>
      <details v-if="!multiple&&!thickness" class="measurement-quality"><summary>{{ zh?'测量质量':'Measurement quality' }}</summary>
        <GeometryFields :model-value="settings" :fields="qualityFields" @update:model-value="setSettings" />
        <WorkflowLimitRulesEditor :model-value="object(settings.quality_policy).rules" :available-items="measurementQualityItems(statistic,String(draft.length_unit??''),zh)" quality @update:model-value="setSettings(put(settings,'quality_policy.rules',$event))" />
      </details>
      </template>
      <template #issues>
      <p v-if="issues.length" role="alert">{{ zh?'待完善':'Incomplete' }}: {{ issues.join(' · ') }}</p>
      <p v-if="referenceIssues.length" role="status">{{ referenceIssues.join(' · ') }}</p>
      </template>
    </MetrologyWorkspace>
  </ConfirmDialog></Teleport>
</template>
<script setup lang="ts">
import UiSelect from '@/shared/ui/components/Select.vue'
import {parameterSourceSignature} from '@/workflows/workflow-editor/parameters/editor-context'
import {computed,defineAsyncComponent,inject,ref,shallowRef,watch} from 'vue'
import {useI18n} from 'vue-i18n'
import CloudPreviewSelector from './CloudPreviewSelector.vue'
import MetrologyWorkspace from './MetrologyWorkspace.vue'
import ConfirmDialog from '@/shared/ui/components/ConfirmDialog.vue'
import WorkflowLimitRulesEditor from '@/workflows/workflow-editor/components/WorkflowLimitRulesEditor.vue'
import {parameterCloudPreviewsKey,parameterPreviewStateKey,type ParameterEditorSources} from '@/workflows/workflow-editor/parameters/editor-context'
import GeometryFields from './GeometryFields.vue'
import GeometrySettingsForm from './GeometrySettingsForm.vue'
import ReferenceMeasurementRows from './ReferenceMeasurementRows.vue'
import ThicknessSettingsForm from './ThicknessSettingsForm.vue'
import RoiCreationTools from './RoiCreationTools.vue'
import {newThickness,isThickness} from './thickness-form'
import {object,copy,put,vector,type Form,type Field} from './form'
import {newMeasurement,newMeasurementMode,newMeasurementQuery,newReferenceMeasurement,measurementIssues,quantileMethods} from './measurement-form'
import {candidateUV} from './pose-pick'
import {measurementQualityItems} from './quality-items'
defineOptions({inheritAttrs:false})
const props=defineProps<{modelValue:unknown;nodeType:string;disabled?:boolean;inputSources?:ParameterEditorSources;draftIssues?:(value:unknown)=>string[]}>()
const emit=defineEmits<{'update:modelValue':[value:Form]}>()
const CloudViewer=defineAsyncComponent(()=>import('@/workflows/workflow-editor/point-cloud/CloudViewer.vue').then(m=>m.default))
const {locale}=useI18n(),zh=computed(()=>locale.value==='zh-CN'),height=computed(()=>props.nodeType.endsWith('height-query'))
const label=(cn:string,en:string)=>zh.value?cn:en
const title=computed(()=>height.value?label('高度查询','Height query'):label('高差测量','Step measurement'))
const open=ref(false),draft=ref<Form>({}),previewId=ref(''),candidate=ref<number[]|null>(null)
const thicknessForm=ref<InstanceType<typeof ThicknessSettingsForm>>(),roiCreation=ref<InstanceType<typeof RoiCreationTools>>(),creating=ref(false),localRegion=ref<Form|null>(null)
const roiView=ref<{rois:Form[];selectedId:string}>({rois:[],selectedId:''}),hiddenRois=shallowRef<ReadonlySet<string>>(new Set())
const initial=ref(''),changed=computed(()=>JSON.stringify(draft.value)!==initial.value)
const resolve=inject(parameterCloudPreviewsKey,()=>[]),state=inject(parameterPreviewStateKey,()=>({runId:'',succeeded:false}))
const previews=computed(()=>state().succeeded?resolve():[]),preview=computed(()=>previews.value.find(p=>p.id===previewId.value))
const thickness=computed(()=>!height.value&&isThickness(draft.value))
const settings=computed(()=>height.value||thickness.value?draft.value:object(draft.value.mode)),statistic=computed(()=>settings.value.kind==='roi-statistic')
const roiScope=computed(()=>JSON.stringify([state().runId,previewId.value,thickness.value]))
const matchingRois=computed(()=>{const s=object(preview.value?.payload.spatial);return preview.value?roiView.value.rois.filter(r=>r.frame_id===s.frame_id&&r.length_unit===s.length_unit):[]})
function changeRoi(value:Form){const spatial=object(preview.value?.payload.spatial);if(open.value&&!props.disabled&&thickness.value&&preview.value&&value.roi_id===roiView.value.selectedId&&matchingRois.value.some(r=>r.roi_id===value.roi_id)&&value.frame_id===spatial.frame_id&&value.length_unit===spatial.length_unit)thicknessForm.value?.setCurrent(value)}
const multiple=computed(()=>!height.value&&settings.value.kind==='directional-references')
const query=computed(()=>object(settings.value.query))
const previewFrame=computed(()=>object(object(preview.value?.payload.geometry).frame))
const issues=computed(()=>measurementIssues(height.value,draft.value)),referenceIssues=computed(()=>open.value?props.draftIssues?.(draft.value)??[]:[])
const canPick=computed(()=>!statistic.value&&!!preview.value&&draft.value.frame_id===object(preview.value.payload.spatial).frame_id&&draft.value.length_unit===object(preview.value.payload.spatial).length_unit&&(query.value.kind==='configured'||previewFrame.value.state==='found'&&previewFrame.value.pose_id===query.value.pose_id&&previewFrame.value.target_frame_id===query.value.target_frame_id))
const identityFields=computed<Field[]>(()=>[...(!multiple.value?[{path:'item_id',label:label('测量项 ID','Measurement ID')}]:[]),{path:'frame_id',label:label('坐标系 ID','Frame ID')},{path:'length_unit',label:label('长度单位','Length unit'),type:'select',options:['m','mm','um']}])
const fields=computed<Field[]>(()=>[
  ...(statistic.value?[]:[...(!multiple.value?[{path:'reference_feature_id',label:label('基准平面 ID','Reference plane ID')}]:[]),...(!height.value?[{path:'target_feature_id',label:label('目标平面 ID','Target plane ID')}]:[])]),
  ...(statistic.value?[{path:'origin',label:label('投影原点 XYZ','Projection origin XYZ'),type:'vector',unit:String(draft.value.length_unit??'')},{path:'direction',label:label('测量方向（单位向量）','Measurement unit direction'),type:'vector'}] as Field[]:query.value.kind==='pose-uv'?[
    {path:'query.pose_id',label:label('位姿 ID','Pose ID')},{path:'query.target_frame_id',label:label('基准坐标系 ID','Datum frame ID')},{path:'query.uv',label:`U / V (${draft.value.length_unit??'-'})`,type:'pair',components:['U','V']},
  ] as Field[]:[{path:'query.query_position',label:label('查询位置 XYZ','Query position XYZ'),type:'vector',unit:String(draft.value.length_unit??'')},{path:'query.direction',label:label('测量方向（单位向量）','Measurement unit direction'),type:'vector'}] as Field[]),
  ...(statistic.value||multiple.value?[]:[{path:'support_radius',label:label('支持搜索半径','Support radius'),unit:String(draft.value.length_unit??''),type:'number'} as Field]),
])
const searchFields=computed<Field[]>(()=>[{path:'search_radius',label:label('目标搜索半径','Target search radius'),unit:String(draft.value.length_unit??''),type:'number'},{path:'search_interval',label:label('轴向搜索区间（起 / 止）','Axial interval (start / end)'),unit:String(draft.value.length_unit??''),type:'pair',components:[label('起','Start'),label('止','End')]}])
const quantileFields=computed<Field[]>(()=>[{path:'statistic.probability',label:label('分位概率','Quantile probability'),type:'number'},{path:'statistic.method',label:label('分位方法','Quantile method'),type:'select',options:quantileMethods}])
const qualityFields=computed<Field[]>(()=>[{path:'quality_policy.policy_id',label:label('质量策略 ID','Quality policy ID')},{path:'quality_policy.policy_version',label:label('策略版本','Policy version'),type:'number'}])
const extensionFields=computed<Field[]>(()=>[{path:'reference_policy.max_extension_distance',label:label('最大基准延伸距离','Maximum datum extension')+` (${draft.value.length_unit??'-'})`,type:'number'}])
const suggestions=computed(()=>{const ids=(props.inputSources?.features??[]).map(s=>object(s.nodeTypeId.endsWith('height-query')?object(s.parameters.settings).plane_fit:s.parameters.settings).feature_id).filter((v):v is string=>typeof v==='string');const poses=(props.inputSources?.pose??[]).map(s=>object(s.parameters.settings));return {reference_feature_id:ids,target_feature_id:ids,'query.pose_id':poses.map(p=>String(p.pose_id??'')).filter(Boolean),'query.target_frame_id':poses.map(p=>String(p.target_frame_id??'')).filter(Boolean)}})
function show(){draft.value=Object.keys(object(props.modelValue)).length?copy(object(props.modelValue)):newMeasurement(height.value);initial.value=JSON.stringify(draft.value);previewId.value='';candidate.value=null;open.value=true}
function setSettings(value:Form){draft.value=height.value?value:{...draft.value,mode:value}}
function changeMode(kind:string){const {item_id,frame_id,length_unit}=draft.value,common={frame_id,length_unit};draft.value=isThickness({kind})?{...newThickness((object(newMeasurementMode().quality_policy).rules as Form[]).filter(r=>String(r.item_id).startsWith('reference_')),kind==='bilateral-thickness',common),...common,item_id:item_id??''}:kind==='directional-references'?{...common,mode:{kind,target_feature_id:'',query:newMeasurementQuery(),items:[newReferenceMeasurement()]}}:{...common,item_id:item_id??'',mode:newMeasurementMode(kind==='roi-statistic')};candidate.value=null;creating.value=false;roiView.value={rois:[],selectedId:''};localRegion.value=null}
function changeQuery(kind:string){setSettings({...settings.value,query:newMeasurementQuery(kind)});candidate.value=null}
function changeStatistic(kind:string){setSettings({...settings.value,statistic:kind==='quantile'?{kind,probability:null,method:null}:{kind}})}
function changeReference(kind:string){setSettings({...settings.value,reference_policy:kind==='plane-extension'?{kind,max_extension_distance:null}:{kind:'measured-support'}})}
function pick(value:{payload:Record<string,unknown>;xyz:number[]}){
  if(!open.value||props.disabled||!canPick.value||value.payload!==preview.value?.payload||!vector(value.xyz))return
  if(query.value.kind==='pose-uv'){
    const uv=candidateUV(previewFrame.value,value.xyz)
    if(!uv)return
    setSettings({...settings.value,query:{...query.value,uv}})
  }else setSettings({...settings.value,query:{...query.value,query_position:[...value.xyz]}})
  candidate.value=[...value.xyz]
}
function apply(){if(!issues.value.length&&!props.disabled){emit('update:modelValue',copy(draft.value));open.value=false}}
watch([()=>props.modelValue,()=>props.disabled,()=>props.nodeType,()=>parameterSourceSignature(props.inputSources)],()=>{open.value=false;previewId.value='';candidate.value=null})
watch(()=>[state().runId,state().succeeded],()=>{previewId.value='';candidate.value=null})
watch(()=>[previewId.value,draft.value.frame_id,draft.value.length_unit],()=>{candidate.value=null})
watch(()=>[props.inputSources,query.value.kind,query.value.pose_id,query.value.target_frame_id],()=>{candidate.value=null},{deep:true})
watch(()=>[open.value,roiScope.value,thicknessForm.value?.regionKey],()=>{creating.value=false;hiddenRois.value=new Set()})
</script>
<style src="./editor.css" scoped></style>
<style scoped>
.measurement-dialog :deep(.confirm-dialog){width:min(1240px,calc(100vw - 36px))}
.measurement-config{display:grid;gap:12px;min-width:0}
.measurement-view{display:flex;flex-direction:column;gap:12px;min-width:0;min-height:0;height:100%}
.measurement-view>:not(.cloud-viewer){flex:0 0 auto}
.measurement-view :deep(.cloud-stage){min-height:180px}
.measurement-quality{min-width:0}
.measurement-quality>summary{cursor:pointer;padding:8px 0;font-weight:600}
</style>
