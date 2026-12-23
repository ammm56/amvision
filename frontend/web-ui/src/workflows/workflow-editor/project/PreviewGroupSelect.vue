<template>
  <Select v-if="groups && groups.length > 1" class="preview-group" floating size="sm"
    :aria-label="t('group')" :model-value="modelValue"
    :options="groups.map(g => ({ value: g.group_id, label: g.name || g.group_id }))"
    @update:model-value="emit('select', String($event))" />
</template>

<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import Select from '@/shared/ui/components/Select.vue'
import type { RuntimePreviewGroup } from '../services/workflow-runtime-preview.service'
import { entryMessages } from './entry-messages'

defineProps<{ groups?: RuntimePreviewGroup[]; modelValue?: string }>()
const emit = defineEmits<{ select: [id: string] }>()
const { t } = useI18n({ useScope: 'local', messages: entryMessages })
</script>

<style scoped>
.preview-group { max-width: 180px; min-width: 116px; }
</style>
