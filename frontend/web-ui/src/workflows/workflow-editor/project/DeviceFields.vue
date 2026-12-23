<template>
  <div class="fields">
    <label v-for="[key, property] in fields" :key="key">
      <span :title="property.title">{{ locale === 'zh-CN' ? property.title : key.replaceAll('_', ' ') }}
        {{ schema.required?.includes(key) ? '*' : '' }}</span>
      <Select v-if="property.enum || property.type === 'boolean'" floating
        :aria-label="property.title" :model-value="values[key] ?? property.default"
        :options="choices(key, property)" @update:model-value="set(key, $event)" />
      <input v-else-if="property.type === 'number' || property.type === 'integer'" type="number"
        :step="property.type === 'integer' ? 1 : 'any'" :min="property.minimum" :max="property.maximum"
        :aria-label="property.title" :value="values[key]" :placeholder="String(property.default ?? '')"
        @input="set(key, ($event.target as HTMLInputElement).valueAsNumber)" />
      <input v-else :aria-label="property.title" :value="values[key]" :placeholder="String(property.default ?? '')"
        @input="set(key, ($event.target as HTMLInputElement).value)" />
    </label>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import Select from '@/shared/ui/components/Select.vue'
import type { Property, Scalar, Schema } from './devices'
const props = defineProps<{ schema: Schema; values: Record<string, Scalar> }>()
const emit = defineEmits<{ update: [values: Record<string, Scalar>] }>()
const { locale } = useI18n()
const fields = computed(() => Object.entries(props.schema.properties))

function set(key: string, value: Scalar | null) {
  const updated = { ...props.values }
  if (value === null || value === '' || Number.isNaN(value)) delete updated[key]
  else updated[key] = value
  emit('update', updated)
}

function choices(key: string, prop: Property) {
  const values: (Scalar | null)[] = prop.enum ?? [true, false]
  const list = values.map((value, index) => ({
    value, label: locale.value === 'zh-CN' && prop.enum_titles?.[index] || String(value),
  }))
  if (!props.schema.required?.includes(key)) list.unshift({ value: null, label: '—' })
  return list
}
</script>
<style scoped>
.fields {display:grid;grid-template-columns:repeat(auto-fit,minmax(min(126px,100%),1fr));gap:10px 12px}
.fields label {min-width:0;display:grid;gap:5px}
.fields span {white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
</style>
