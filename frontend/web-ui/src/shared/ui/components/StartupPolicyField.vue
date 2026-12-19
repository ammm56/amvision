<template>
  <div class="startup-policy" :aria-busy="busy">
    <div class="startup-policy__row">
      <strong>{{ t('startup.policy') }}</strong>
      <SelectField
        :aria-label="t('startup.policy')"
        :options="options"
        :model-value="policy"
        :disabled="busy || !policy || !editable"
        :placeholder="busy ? t('startup.loading') : '—'"
        @update:model-value="save"
      />
    </div>
    <small v-if="error" class="startup-policy__error" role="alert">{{ error }}</small>
    <small v-else-if="policy" aria-live="polite">
      {{ t(policy === 'required' ? 'startup.requiredHint' : 'startup.backgroundHint') }}
    </small>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useSessionStore } from '@/app/stores/session.store'
import { hasScope } from '@/platform/auth/permissions'
import { apiRequest } from '@/shared/api/http-client'
import SelectField from './Select.vue'

type Policy = 'required' | 'background'
const props = defineProps<{
  projectId: string
  kind: 'deployments' | 'runtimes' | 'triggers'
  resourceId: string
}>()
const { t } = useI18n()
const session = useSessionStore()
const editable = computed(() => hasScope(session.currentUser, props.kind === 'deployments' ? 'models:write' : 'workflows:write'))
const policy = ref<Policy>()
const busy = ref(false)
const error = ref('')
const options = computed(() => [
  { label: t('startup.required'), value: 'required' },
  { label: t('startup.background'), value: 'background' },
])
const path = computed(() => '/system/projects/' + encodeURIComponent(props.projectId) + '/startup-policy/' + props.kind + '/' + encodeURIComponent(props.resourceId))

let sequence = 0
async function request(next?: Policy) {
  const ticket = ++sequence
  busy.value = true
  error.value = ''
  try {
    const response = await apiRequest<{ policy: Policy }>(path.value, next
      ? { method: 'PUT', body: { policy: next } }
      : { retryTransientRead: false })
    if (ticket === sequence) policy.value = response.policy
  } catch {
    if (ticket === sequence) error.value = t(next ? 'startup.saveError' : 'startup.readError')
  } finally {
    if (ticket === sequence) busy.value = false
  }
}
watch(path, () => {
  policy.value = undefined
  void request()
}, { immediate: true })
function save(value: unknown) {
  if (!busy.value && editable.value && value !== policy.value && (value === 'background' || value === 'required')) void request(value)
}
</script>

<style scoped>
.startup-policy { display: grid; gap: 6px; min-width: 0; padding-block: 10px; }
.startup-policy__row { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px; font-size: 14px; }
.startup-policy__row :deep(.ui-select) { width: 180px; max-width: 100%; }
.startup-policy small { color: var(--am-text-secondary); line-height: 1.55; }
.startup-policy .startup-policy__error { color: var(--am-danger, #cd4343); }
</style>
