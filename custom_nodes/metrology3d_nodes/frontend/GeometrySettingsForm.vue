<template>
  <section class="geometry-settings-form">
      <div class="geometry-toolbar">
        <label v-if="plane">{{ zh?'算法':'Algorithm' }}<UiSelect :model-value="object(draft.algorithm).kind" @change="algorithm(String($event))" :options="[{ value: 'svd', label: 'SVD', disabled: false }, ...(!svdOnly?[{ value: 'ransac-svd', label: 'RANSAC + SVD', disabled: false }]:[])]" floating /></label>
        <template v-else>
          <label>{{ zh?'原点':'Origin' }}<UiSelect :model-value="object(draft.origin).kind" @change="origin(String($event))" :options="[...[{ value: 'anchor-projection', label: String(zh?'锚点投影':'Anchor projection'), disabled: false }], ...[{ value: 'three-planes', label: String(zh?'三面交点':'Three-plane intersection'), disabled: false }]]" floating /></label>
          <label>{{ zh?'X 轴':'X axis' }}<UiSelect :model-value="object(draft.x_axis).kind" :disabled="object(draft.origin).kind==='three-planes'" @change="axis(String($event))" :options="[...[{ value: 'direction', label: String(zh?'显式方向':'Explicit direction'), disabled: false }], ...[{ value: 'plane-intersection', label: String(zh?'主次面交线':'Datum intersection'), disabled: false }]]" floating /></label>
        </template>
      </div>
      <GeometryFields v-model="draft" :fields="fields" :suggestions="suggestions" />
      <GeometryFields v-model="draft" :fields="[{path:'quality_policy.policy_id',label:zh?'质量策略 ID':'Quality policy ID'},{path:'quality_policy.policy_version',label:zh?'质量策略版本':'Quality policy version',type:'number'}]" />
      <WorkflowLimitRulesEditor :model-value="object(draft.quality_policy).rules" :available-items="geometryQualityItems(plane,object(draft.origin).kind==='three-planes',zh)" quality @update:model-value="draft=put(draft,'quality_policy.rules',$event)" />

  </section>
</template>
<script setup lang="ts">
import UiSelect from '@/shared/ui/components/Select.vue'
import {computed,ref,watch} from 'vue'
import {useI18n} from 'vue-i18n'
import WorkflowLimitRulesEditor from '@/workflows/workflow-editor/components/WorkflowLimitRulesEditor.vue'
import type {ParameterEditorSources} from '@/workflows/workflow-editor/parameters/editor-context'
import {normalizeLimitRule} from '@/workflows/workflow-editor/parameters/limit-rules'
import GeometryFields from './GeometryFields.vue'
import {geometryQualityItems} from './quality-items'
import {object,put,type Form,type Field} from './form'
const props=defineProps<{modelValue:Form;plane:boolean;inputSources?:ParameterEditorSources;svdOnly?:boolean}>()
const emit=defineEmits<{'update:modelValue':[value:Form]}>()
const {locale}=useI18n(),zh=computed(()=>locale.value==='zh-CN'),plane=computed(()=>props.plane)
const currentDraft=ref(props.modelValue)
const draft=computed({get:()=>currentDraft.value,set:(value:Form)=>{currentDraft.value=value;emit('update:modelValue',value)}})
watch(()=>props.modelValue,value=>{currentDraft.value=value})
const suggestions=computed(()=>{const ids=(props.inputSources?.features??[]).filter(s=>s.nodeTypeId==='custom.metrology3d.fit-plane').map(s=>object(s.parameters.settings).feature_id).filter((v):v is string=>typeof v==='string');return {'primary_feature_id':ids,'x_axis.secondary_feature_id':ids,'origin.tertiary_feature_id':ids}})
const fields=computed<Field[]>(()=>{
  const label=(cn:string,en:string)=>zh.value?cn:en,vector=(path:string,cn:string,en:string):Field=>({path,label:label(cn,en),type:'vector'})
  if(plane.value)return [
    {path:'feature_id',label:label('特征 ID','Feature ID')},vector('positive_normal','正法向（单位向量）','Positive unit normal'),{path:'min_orientation_cosine',label:label('最小定向余弦','Minimum orientation cosine'),type:'number'},
    ...(object(draft.value.algorithm).kind==='ransac-svd'?[{path:'algorithm.distance_threshold',label:label('内点距离阈值（点云单位）','Inlier distance (cloud unit)'),type:'number'},{path:'algorithm.sample_size',label:label('采样点数','Sample count'),type:'number'},{path:'algorithm.iterations',label:label('迭代次数','Iterations'),type:'number'},{path:'algorithm.probability',label:label('成功概率','Probability'),type:'number'}] as Field[]:[]),
  ]
  return [
    {path:'pose_id',label:label('位姿 ID','Pose ID')},{path:'target_frame_id',label:label('目标坐标系 ID','Target frame ID')},{path:'primary_feature_id',label:label('主基准特征 ID','Primary datum ID')},vector('positive_z','Z 正方向（单位向量）','Positive unit Z'),
    ...(object(draft.value.origin).kind==='anchor-projection'?[vector('origin.anchor','源坐标锚点 XYZ','Source anchor XYZ')]:[{path:'origin.tertiary_feature_id',label:label('第三基准特征 ID','Tertiary datum ID')}]),
    ...(object(draft.value.x_axis).kind==='direction'?[vector('x_axis.direction','X 正方向（单位向量）','Positive unit X')]:[{path:'x_axis.secondary_feature_id',label:label('次基准特征 ID','Secondary datum ID')},vector('x_axis.positive_direction','交线正方向（单位向量）','Positive unit intersection direction')]),
  ]
})
function algorithm(kind:string){draft.value={...draft.value,algorithm:kind==='svd'?{kind}:{kind,distance_threshold:null,sample_size:null,iterations:null,probability:null}}}
function axis(kind:string){draft.value={...draft.value,x_axis:kind==='direction'?{kind,direction:[null,null,null]}:{kind,secondary_feature_id:'',positive_direction:[null,null,null]}}}
function origin(kind:string){draft.value={...draft.value,origin:kind==='anchor-projection'?{kind,anchor:[null,null,null]}:{kind,tertiary_feature_id:''}};const q=object(draft.value.quality_policy),rules=(Array.isArray(q.rules)?q.rules:[]).map(normalizeLimitRule).filter(r=>r.item_id!=='origin_condition');if(kind==='three-planes'){if(object(draft.value.x_axis).kind!=='plane-intersection')axis('plane-intersection');rules.push(normalizeLimitRule({item_id:'origin_condition',unit:'1'}))}draft.value=put(draft.value,'quality_policy.rules',rules)}
</script>
<style src="./editor.css" scoped></style>
<style scoped>.geometry-settings-form{display:grid;gap:12px;min-width:0}</style>
