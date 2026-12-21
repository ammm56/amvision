<template>
  <select :value="modelValue" @change="emit('update:modelValue',($event.target as HTMLSelectElement).value)">
    <option v-for="option in options" :key="option.value" :disabled="option.disabled" :value="option.value">{{ option.label }}</option>
  </select>
</template>

<script setup lang="ts">
defineProps<{ modelValue: string; options: {label:string;value:string;disabled?:boolean}[] }>()
const emit = defineEmits<{ 'update:modelValue': [string] }>()
</script>
