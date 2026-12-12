<template>
  <section class="half-height-form">
    <label>{{ label('同次厚度来源','Current thickness source') }}<UiSelect :model-value="draft.thickness_item_id" :options="sources.map(s=>({value:String(s.item_id),label:String(s.item_id)}))" floating @change="selectSource(String($event))" /></label>
    <label>{{ label('半高构造','Half-height construction') }}<UiSelect :model-value="draft.scalar===undefined?'plane':'bilateral'" :options="[{value:'plane',label:label('局部平面半高','Local plane half height')},{value:'bilateral',label:label('双侧厚度标量等值线','Bilateral thickness scalar contour')}]" floating @change="changeConstruction(String($event))" /></label>
    <p v-if="draft.scalar!==undefined">{{ label('窗界方向 +N','Check-band direction +N') }}: {{ draft.direction }}</p>
    <GeometryFields v-model="draft" :fields="fields" :suggestions="suggestions" />
    <div class="seam-toolbar">
      <label>{{ label('相邻窗界','Adjacent windows') }}<UiSelect :model-value="selected" :options="seams.map((s,i)=>({value:i,label:`${s.left_window_id||'?'} → ${s.right_window_id||'?'}`}))" floating @update:model-value="emit('update:selected',Number($event))" /></label>
      <button :title="label('添加检查带','Add check band')" :aria-label="label('添加检查带','Add check band')" :disabled="seams.length>=8191" @click="add"><Plus :size="18" /></button>
      <button :title="label('删除检查带','Remove check band')" :aria-label="label('删除检查带','Remove check band')" :disabled="!seam" @click="remove"><Trash2 :size="18" /></button>
    </div>
    <GeometryFields v-if="seam" :model-value="seam" :fields="seamFields" :suggestions="windowSuggestions" @update:model-value="updateSeam" />
  </section>
</template>
<script setup lang="ts">
import {computed} from 'vue'
import {useI18n} from 'vue-i18n'
import {Plus,Trash2} from '@lucide/vue'
import UiSelect from '@/shared/ui/components/Select.vue'
import GeometryFields from './GeometryFields.vue'
import {copy,object,type Form,type Field} from './form'
import {newThicknessSeam} from './thickness-contour-form'
const props=defineProps<{modelValue:Form;selected:number;sources:Form[]}>()
const emit=defineEmits<{'update:modelValue':[value:Form];'update:selected':[value:number];evaluation:[value:Form]}>()
const {locale}=useI18n(),label=(cn:string,en:string)=>locale.value==='zh-CN'?cn:en
const draft=computed({get:()=>props.modelValue,set:(v:Form)=>emit('update:modelValue',v)})
const seams=computed(()=>(Array.isArray(draft.value.seams)?draft.value.seams:[]).map(object)),seam=computed(()=>seams.value[props.selected])
const source=computed(()=>props.sources.find(s=>s.item_id===draft.value.thickness_item_id))
const suggestions=computed(()=>({thickness_item_id:props.sources.map(s=>String(s.item_id))}))
const windowSuggestions=computed(()=>{const windows=Array.isArray(source.value?.windows)?source.value!.windows.map((w:unknown)=>String(object(w).window_id)):[];return {left_window_id:windows,right_window_id:windows}})
const fields=computed<Field[]>(()=>[...(props.sources.length?[]:[{path:'thickness_item_id',label:label('厚度量 ID','Thickness item ID')}]),...(draft.value.scalar===undefined?[{path:'direction',label:label('窗界比较单位方向','Check-band unit direction'),type:'vector'} as Field]:[{path:'scalar.max_half_height_residual',label:label('最大半高重算残差','Maximum recomputed half-height residual'),type:'number',unit:String(draft.value.length_unit??'')} as Field])])
const seamFields=computed<Field[]>(()=>[
  {path:'seam_id',label:label('检查带 ID','Check band ID')},{path:'left_window_id',label:label('左窗','Left window')},{path:'right_window_id',label:label('右窗','Right window')},
  {path:'max_datum_difference',label:label('最大基准位置差','Maximum datum difference'),type:'number',unit:String(draft.value.length_unit??'')},
  {path:'max_half_height_difference',label:label('最大半高位置差','Maximum half-height difference'),type:'number',unit:String(draft.value.length_unit??'')},
])
function updateSeam(value:Form){draft.value={...draft.value,seams:seams.value.map((s,i)=>i===props.selected?value:s)}}
function construction(value:Form,kind:string):Form{
  const {scalar:_,...plain}=value
  if(kind!=='bilateral')return plain
  const known=props.sources.find(s=>s.item_id===value.thickness_item_id),windows=known?.windows
  const evaluation=object(object(Array.isArray(windows)?object(windows[0]).datum:null).evaluation)
  const rotation=evaluation.rotation
  if(known?.kind==='bilateral-thickness'&&Array.isArray(rotation))emit('evaluation',copy(evaluation))
  return {...plain,scalar:{max_half_height_residual:null},direction:Array.isArray(rotation)?rotation.map(r=>Array.isArray(r)?r[2]:null):[null,null,null]}
}
function changeConstruction(kind:string){draft.value=construction(draft.value,kind)}
function selectSource(item:string){const known=props.sources.find(s=>s.item_id===item);draft.value=construction({...draft.value,thickness_item_id:item,seams:[]},known?.kind==='bilateral-thickness'?'bilateral':'plane');emit('update:selected',0)}
function add(){const i=seams.value.length,windows=Array.isArray(source.value?.windows)?source.value!.windows.map(object):[];draft.value={...draft.value,seams:[...seams.value,{...newThicknessSeam(),left_window_id:windows[i]?.window_id??'',right_window_id:windows[i+1]?.window_id??''}]};emit('update:selected',i)}
function remove(){draft.value={...draft.value,seams:seams.value.filter((_,i)=>i!==props.selected)};emit('update:selected',0)}
</script>
<style src="./editor.css" scoped></style>
<style scoped>
.half-height-form{display:grid;gap:10px;min-width:0}.seam-toolbar{display:flex;gap:8px;align-items:end;flex-wrap:wrap}.seam-toolbar label{flex:1;min-width:140px}.seam-toolbar button{width:32px;height:32px;display:grid;place-items:center;border:1px solid var(--am-border);background:var(--am-input);color:var(--am-text);border-radius:4px}
</style>
