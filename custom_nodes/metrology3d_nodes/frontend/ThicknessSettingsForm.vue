<template>
  <section class="thickness-form">
    <EvaluationEditor v-if="bilateral" :model-value="object(windows[0]?.datum).evaluation" @update:model-value="setEvaluation" />
    <GeometryFields v-else v-model="draft" :fields="axisFields" />
    <label>{{ label('整体厚度统计','Overall thickness statistic') }}<UiSelect :model-value="draft.core_statistic??'point-median'" :options="[{value:'point-median',label:label('全部核心点中位数','Median of core points')},{value:'raster-row-medians',label:label('原栅格逐行中位数，再取中位数','Median of original raster row medians')}]" floating @change="draft={...draft,core_statistic:$event}" /></label>
    <div class="window-toolbar">
      <label>{{ label('评价窗口','Evaluation window') }}<UiSelect v-model="selected" :options="windows.map((w,i)=>({value:i,label:String(w.window_id||`#${i+1}`)}))" floating /></label>
      <button :title="label('添加窗口','Add window')" :aria-label="label('添加窗口','Add window')" :disabled="windows.length>=8192" @click="add"><Plus :size="18" /></button>
      <button :title="label('删除窗口','Remove window')" :aria-label="label('删除窗口','Remove window')" :disabled="windows.length<=1||!window" @click="remove"><Trash2 :size="18" /></button>
    </div>
    <div class="window-list"><table><thead><tr><th>ID</th><th>{{ label('区间','Interval') }}</th><th>{{ label('局部基准','Local datum') }}</th></tr></thead><tbody><tr v-for="(w,i) in windows" :key="i" :class="{selected:i===selected}"><td><button :aria-pressed="i===selected" @click="selected=i">{{ w.window_id||`#${i+1}` }}</button></td><td>{{ interval(w.interval,i===windows.length-1) }}</td><td>{{ bilateral?`${object(w.plane_fit_a).feature_id||'-'} / ${object(w.plane_fit_b).feature_id||'-'}`:object(w.plane_fit).feature_id||'-' }}</td></tr></tbody></table></div>
    <GeometryFields v-if="window" :model-value="window" :fields="windowFields" @update:model-value="updateWindow" />
    <label>{{ label('局部半高取样','Local half-height sampling') }}<UiSelect :model-value="object(draft.local_sampling).kind" :options="[{value:'core',label:label('使用整体厚度核心','Use thickness core')},{value:'region',label:label('独立实测区域','Separate measured region')}]" floating @change="setSampling" /></label>
    <label>{{ label('编辑区域','Edit region') }}<UiSelect v-model="role" :options="regionOptions" floating /></label>
    <RoiForm ref="roi" :key="regionKey" :model-value="source" :allow-input="false" :can-view="canView" :visibility-scope="regionKey" @update:model-value="setRegion" @view="emit('view',$event)" @visibility="emit('visibility',$event)" />
    <BilateralWindowForm v-if="window&&bilateral" :key="selected" :model-value="window" :unit="String(draft.length_unit??'')" @update:model-value="updateWindow" />
    <template v-else>
      <details v-if="window"><summary>{{ label('本窗联合拟面','Window joint plane fit') }}</summary><GeometrySettingsForm :model-value="object(window.plane_fit)" plane @update:model-value="updateWindow({...window,plane_fit:$event})" /></details>
      <label>{{ label('基准适用范围','Datum applicability') }}<UiSelect :model-value="object(draft.reference_policy).kind" :options="[{value:'measured-support',label:label('基准处需实测支持','Measured support required')},{value:'plane-extension',label:label('基准有限延伸','Bounded datum extension')}]" floating @change="draft={...draft,reference_policy:$event==='plane-extension'?{kind:$event,max_extension_distance:null}:{kind:'measured-support'}}" /></label>
      <GeometryFields v-model="draft" :fields="supportFields" />
      <details><summary>{{ label('完整目标支持质量','Complete target support quality') }}</summary><GeometryFields v-model="draft" :fields="policyFields('quality_policy')" /><WorkflowLimitRulesEditor :model-value="object(draft.quality_policy).rules" :available-items="referenceItems" quality @update:model-value="draft=put(draft,'quality_policy.rules',$event)" /></details>
    </template>
    <details><summary>{{ label('A/B 完整基准支持质量','Complete A/B datum quality') }}</summary><GeometryFields v-model="draft" :fields="policyFields('side_quality_policy')" /><WorkflowLimitRulesEditor :model-value="object(draft.side_quality_policy).rules" :available-items="sideItems" quality @update:model-value="draft=put(draft,'side_quality_policy.rules',$event)" /></details>
  </section>
</template>
<script setup lang="ts">
import {computed,ref,watch} from 'vue'
import {useI18n} from 'vue-i18n'
import {Plus,Trash2} from '@lucide/vue'
import UiSelect from '@/shared/ui/components/Select.vue'
import WorkflowLimitRulesEditor from '@/workflows/workflow-editor/components/WorkflowLimitRulesEditor.vue'
import GeometryFields from './GeometryFields.vue'
import GeometrySettingsForm from './GeometrySettingsForm.vue'
import RoiForm from './RoiForm.vue'
import EvaluationEditor from './EvaluationEditor.vue'
import BilateralWindowForm from './BilateralWindowForm.vue'
import {object,put,copy,type Form,type Field} from './form'
import {newMeasurementMode} from './measurement-form'
import {regionSource,regionValue,regionErrors,newRegion} from './roi-region'
import {newThicknessWindow,thicknessSideMetrics} from './thickness-form'
import {measurementQualityItems} from './quality-items'
const props=defineProps<{modelValue:Form;canView:boolean;scope:string}>()
const emit=defineEmits<{'update:modelValue':[value:Form];view:[value:{rois:Form[];selectedId:string}];visibility:[value:ReadonlySet<string>];region:[value:Form|null]}>()
const {locale}=useI18n(),label=(cn:string,en:string)=>locale.value==='zh-CN'?cn:en
const current=ref(props.modelValue),draft=computed({get:()=>current.value,set:(v:Form)=>{current.value=v;emit('update:modelValue',v)}})
watch(()=>props.modelValue,v=>{current.value=v})
const selected=ref(0),role=ref('core'),roi=ref<InstanceType<typeof RoiForm>>()
const windows=computed(()=>(Array.isArray(draft.value.windows)?draft.value.windows:[]).map(object)),window=computed(()=>windows.value[selected.value])
const bilateral=computed(()=>draft.value.kind==='bilateral-thickness')
const regionOptions=computed(()=>[{value:'core',label:label('整体厚度统计核心','Overall thickness core')},...(object(draft.value.local_sampling).kind==='region'?[{value:'local_sampling',label:label('局部半高取样区域','Local half-height region')}]:[]),{value:'side_a',label:label('本窗 A 侧基准','Window side A datum')},{value:'side_b',label:label('本窗 B 侧基准','Window side B datum')}])
const region=computed(()=>object(role.value==='core'?draft.value.core:role.value==='local_sampling'?object(draft.value.local_sampling).region:window.value?.[role.value]))
const source=computed(()=>regionSource(region.value)),regionKey=computed(()=>JSON.stringify([props.scope,selected.value,role.value]))
const axisFields=computed<Field[]>(()=>[{path:'axis_origin',label:label('分窗轴原点 XYZ','Window axis origin XYZ'),type:'vector',unit:String(draft.value.length_unit??'')},{path:'axis_direction',label:label('分窗单位轴方向','Window unit axis direction'),type:'vector'}])
const windowFields=computed<Field[]>(()=>[{path:'window_id',label:label('窗口 ID','Window ID')},{path:'interval',label:label('轴向区间：起点 / 终点','Axial interval: start / end'),type:'pair',unit:String(draft.value.length_unit??'')}])
const supportFields=computed<Field[]>(()=>[{path:'support_radius',label:label('支持搜索半径','Support search radius'),type:'number',unit:String(draft.value.length_unit??'')},...(object(draft.value.reference_policy).kind==='plane-extension'?[{path:'reference_policy.max_extension_distance',label:label('最大基准延伸距离','Maximum datum extension'),type:'number',unit:String(draft.value.length_unit??'')} as Field]:[])])
const referenceItems=computed(()=>measurementQualityItems(false,String(draft.value.length_unit??''),locale.value==='zh-CN').filter(i=>i.item_id.startsWith('reference_')))
const sideItems=computed(()=>thicknessSideMetrics(String(draft.value.length_unit??'')).map(m=>({...m,label:`${m.item_id[0]!.toUpperCase()} · ${m.item_id.endsWith('count')?label('支持点数','Support count'):m.item_id.endsWith('rms')?label('残差 RMS','Residual RMS'):label('最大残差','Maximum residual')}`})))
function policyFields(path:string):Field[]{return [{path:`${path}.policy_id`,label:label('质量策略 ID','Quality policy ID')},{path:`${path}.policy_version`,label:label('策略版本','Policy version'),type:'number'}]}
function interval(value:unknown,last:boolean){return Array.isArray(value)?`[${value[0]??'-'}, ${value[1]??'-'}${last?']':')'}`:'-'}
function updateWindow(value:Form){draft.value={...draft.value,windows:windows.value.map((w,i)=>i===selected.value?value:w)}}
function setRegion(value:Form){const next=regionValue(value);if(role.value==='core')draft.value={...draft.value,core:next};else if(role.value==='local_sampling')draft.value={...draft.value,local_sampling:{kind:'region',region:next}};else if(window.value)updateWindow({...window.value,[role.value]:next})}
function setSampling(kind:unknown){draft.value={...draft.value,local_sampling:kind==='region'?{kind:'region',region:newRegion()}:{kind:'core'}};role.value=kind==='region'?'local_sampling':'core'}
watch(()=>object(draft.value.local_sampling).kind,kind=>{if(kind!=='region'&&role.value==='local_sampling')role.value='core'})
function add(){const rules=(object(newMeasurementMode().quality_policy).rules as Form[]).filter(r=>String(r.item_id).startsWith('reference_'));draft.value={...draft.value,windows:[...windows.value,newThicknessWindow(bilateral.value,rules,object(windows.value[0]?.datum).evaluation)]};selected.value=windows.value.length-1}
function setEvaluation(value:unknown){draft.value={...draft.value,windows:windows.value.map(w=>({...w,datum:{...object(w.datum),evaluation:copy(value)}}))}}
function remove(){if(windows.value.length<=1)return;draft.value={...draft.value,windows:windows.value.filter((_,i)=>i!==selected.value)};selected.value=Math.min(selected.value,windows.value.length-1)}
watch([region,()=>draft.value.frame_id,()=>draft.value.length_unit],()=>emit('region',regionErrors(region.value,draft.value).length?null:region.value),{immediate:true,deep:true})
defineExpose({currentRoi:computed(()=>roi.value?.current),setCurrent:(value:Form)=>roi.value?.setCurrent(value),regionKey})
</script>
<style src="./editor.css" scoped></style>
<style scoped>
.thickness-form{display:grid;gap:12px;min-width:0}.window-toolbar{display:flex;gap:8px;align-items:end}.window-toolbar label{flex:1;min-width:0}.window-toolbar button{width:32px;height:32px;flex-shrink:0;display:grid;place-items:center;border:1px solid var(--am-border);background:var(--am-input);color:var(--am-text);border-radius:4px}.window-list{overflow:auto;max-height:160px}table{border-collapse:collapse;width:100%;font-size:12px}th,td{text-align:left;padding:6px;border-bottom:1px solid var(--am-border);overflow-wrap:anywhere}.selected{background:var(--am-surface-soft)}td button{color:var(--am-brand-primary);background:none;border:0;cursor:pointer}summary{cursor:pointer;padding:6px 0}
</style>
