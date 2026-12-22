<template>
  <select :value="modelValue?.sha256 ?? ''" :disabled="loading" @change="choose">
    <option value="">{{ locale === 'zh-CN' ? '无模板' : 'No template' }}</option>
    <option v-for="row in templates" :key="row.reference.sha256" :value="row.reference.sha256">
      {{ row.name }} · v{{ row.reference.version }} · {{ row.content.template?.reference_id }}
    </option>
  </select>
  <span v-if="error" role="alert">{{ error }}</span>
</template>
<script setup lang="ts">
import { onBeforeUnmount, onMounted, shallowRef, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import type { MeasurementResourceDocument, MeasurementResourceReference } from '../../../../amvar_node_sdk/workbench'
import { useEditorResources } from './resources'

defineProps<{ modelValue?: MeasurementResourceReference }>()
const emit = defineEmits<{ 'update:modelValue': [value?: MeasurementResourceReference] }>()
const { locale } = useI18n()
const { project, listMeasurementResources } = useEditorResources()
const templates = shallowRef<readonly MeasurementResourceDocument[]>([])
const loading = ref(true), error = ref('')
const request = new AbortController()
onMounted(async () => {
  try {
    const rows = await listMeasurementResources(project.selectedProjectId, request.signal)
    templates.value = rows.filter(row => row.reference.kind === 'localization-template' && row.content.template)
  } catch (cause) {
    if (!request.signal.aborted) error.value = String(cause)
  } finally {
    loading.value = false
  }
})
onBeforeUnmount(() => request.abort())
function choose(event: Event) {
  const sha = (event.target as HTMLSelectElement).value
  emit('update:modelValue', templates.value.find(row => row.reference.sha256 === sha)?.reference)
}
</script>
