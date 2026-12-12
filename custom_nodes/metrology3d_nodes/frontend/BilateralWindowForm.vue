<template>
  <section class="bilateral-window">
    <label>{{ label('拟面与锚点','Plane and anchor') }}<UiSelect v-model="side" :options="[{value:'a',label:label('A 侧实测支持','Side A measured support')},{value:'b',label:label('B 侧实测支持','Side B measured support')}]" floating /></label>
    <GeometrySettingsForm :key="side" :model-value="plane" plane svd-only @update:model-value="setPlane" />
    <GeometryFields :model-value="anchor" :fields="anchorFields" @update:model-value="setAnchor" />
    <label>{{ label('本侧基准适用范围','This side datum applicability') }}<UiSelect :model-value="object(anchor.reference_policy).kind" :options="[{value:'measured-support',label:label('需实测支持','Measured support required')},{value:'plane-extension',label:label('有限延伸','Bounded extension')}]" floating @change="setAnchor({...anchor,reference_policy:$event==='plane-extension'?{kind:$event,max_extension_distance:null}:{kind:'measured-support'}})" /></label>
    <GeometryFields :model-value="anchor" :fields="policyFields" @update:model-value="setAnchor" />
    <WorkflowLimitRulesEditor :model-value="object(anchor.quality_policy).rules" :available-items="referenceItems" quality @update:model-value="setAnchor(put(anchor,'quality_policy.rules',$event))" />
  </section>
</template>
<script setup lang="ts">
import {computed,ref} from 'vue'
import {useI18n} from 'vue-i18n'
import UiSelect from '@/shared/ui/components/Select.vue'
import WorkflowLimitRulesEditor from '@/workflows/workflow-editor/components/WorkflowLimitRulesEditor.vue'
import GeometrySettingsForm from './GeometrySettingsForm.vue'
import GeometryFields from './GeometryFields.vue'
import {measurementQualityItems} from './quality-items'
import {object,put,type Form,type Field} from './form'
const props=defineProps<{modelValue:Form;unit:string}>()
const emit=defineEmits<{'update:modelValue':[value:Form]}>()
const {locale}=useI18n(),label=(cn:string,en:string)=>locale.value==='zh-CN'?cn:en,side=ref('a')
const datum=computed(()=>object(props.modelValue.datum)),plane=computed(()=>object(props.modelValue[`plane_fit_${side.value}`])),anchor=computed(()=>object(datum.value[`side_${side.value}`]))
const anchorFields=computed<Field[]>(()=>[{path:'u',label:label('横向锚点 U','Transverse anchor U'),type:'number',unit:props.unit},{path:'support_radius',label:label('本侧支持搜索半径','Side support radius'),type:'number',unit:props.unit}])
const policyFields=computed<Field[]>(()=>[...(object(anchor.value.reference_policy).kind==='plane-extension'?[{path:'reference_policy.max_extension_distance',label:label('本侧最大延伸距离','Side maximum extension'),type:'number',unit:props.unit} as Field]:[]),{path:'quality_policy.policy_id',label:label('本侧支持质量 ID','Side support quality ID')},{path:'quality_policy.policy_version',label:label('策略版本','Policy version'),type:'number'}])
const referenceItems=computed(()=>measurementQualityItems(false,props.unit,locale.value==='zh-CN').filter(i=>i.item_id.startsWith('reference_')))
function setAnchor(value:Form){emit('update:modelValue',{...props.modelValue,datum:{...datum.value,[`side_${side.value}`]:value}})}
function setPlane(value:Form){emit('update:modelValue',{...props.modelValue,[`plane_fit_${side.value}`]:value,datum:{...datum.value,[`side_${side.value}`]:{...anchor.value,feature_id:value.feature_id}}})}
</script>
<style src="./editor.css" scoped></style>
<style scoped>.bilateral-window{display:grid;gap:12px;min-width:0}</style>
