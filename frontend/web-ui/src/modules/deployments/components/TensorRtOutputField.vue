<template>
  <div class="field">
    <span>{{ label }}</span>
    <SelectField
      :aria-label="label"
      :model-value="modelValue"
      :options="options"
      floating
      @update:model-value="emit('update:modelValue', typeof $event === 'boolean' ? $event : null)"
    />
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useTranslation } from '@/platform/i18n'
import SelectField from '@/shared/ui/components/Select.vue'

// null 表示沿用服务配置，不能按 false 处理。
defineProps<{ modelValue: boolean | null }>()
const emit = defineEmits<{ 'update:modelValue': [value: boolean | null] }>()
const { t } = useTranslation()
const label = computed(() => t('deploymentOps.runtimeConfig.tensorrtPinnedOutput'))
const options = computed(() => [
  { value: null, label: t('deploymentOps.options.serviceDefault'), description: t('deploymentOps.runtimeConfig.outputDefaultHint') },
  { value: true, label: t('deploymentOps.options.enabled'), description: t('deploymentOps.runtimeConfig.outputEnabledHint') },
  { value: false, label: t('deploymentOps.options.disabled'), description: t('deploymentOps.runtimeConfig.outputDisabledHint') },
])
</script>
