<template>
  <select :disabled="disabled" :value="options.findIndex(row=>Object.is(row.value,modelValue))" @change="select">
    <option v-for="(row,index) in options" :key="index" :value="index" :disabled="row.disabled">{{ row.label }}</option>
  </select>
</template>
<script setup lang="ts">
const props=defineProps<{options:{value:unknown;label:string;disabled?:boolean}[];modelValue?:unknown;disabled?:boolean;floating?:boolean}>()
const emit=defineEmits<{'update:modelValue':[unknown]; change:[unknown]}>()
function select(event:Event){
  const item=props.options[Number((event.target as HTMLSelectElement).value)]
  if(!item||item.disabled)return
  emit('update:modelValue',item.value)
  emit('change',item.value)
}
</script>
