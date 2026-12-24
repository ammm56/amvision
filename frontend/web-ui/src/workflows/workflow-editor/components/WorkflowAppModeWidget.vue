<template>
  <div v-if="widget.extension" class="field-extension">
    <small v-if="widget.interactive && disabled && !busy" role="status">{{ disabledReason || pt('disabledAction') }}</small>
    <ExtensionOutlet :binding="widget.extension.binding" :snapshot="extensionSnapshot"
      :send-value="widget.interactive ? sendValue : undefined" />
  </div>
  <div v-else class="field-widget">
    <form v-if="widget.interactive" @submit.prevent="submit">
      <input v-if="widget.kind !== 'button'" v-model="input" :aria-label="title"
        :type="numeric ? 'number' : 'text'" :min="minimum" :max="maximum" step="any"
        :aria-invalid="String(input) !== '' && !valid" :disabled="disabled || busy" required maxlength="256" @input="edited = true" />
      <span v-if="unit">{{ unit }}</span>
      <Button variant="primary" type="submit" :disabled="disabled || busy || !valid">
        {{ widget.kind === 'button' ? params.label || pt('run') : pt('submit') }}
      </Button>
    </form>
    <strong v-else-if="widget.kind === 'indicator' && typeof latest === 'boolean'" class="state" :class="{ active: latest }">
      {{ latest ? params.on_label || pt('on') : params.off_label || pt('off') }}
    </strong>
    <template v-else-if="typeof latest === 'number'">
      <strong>{{ latest }} <small>{{ unit }}</small></strong>
      <svg v-if="widget.kind === 'trend' && samples.length > 1" viewBox="0 0 300 76" preserveAspectRatio="none" role="img" :aria-label="title">
        <polyline :points="points" fill="none" stroke="currentColor" stroke-width="2" vector-effect="non-scaling-stroke" />
      </svg>
    </template>
    <span v-else>{{ interrupted ? pt('interrupted') : t('workflowEditor.appMode.waitingOutput') }}</span>
    <small v-if="widget.interactive && disabled">{{ disabledReason || pt('disabledAction') }}</small>
    <small v-else-if="numeric && minimum > maximum" role="alert">{{ pt('badRange') }}</small>
    <small v-else-if="numeric && String(input) && !valid" role="alert">{{ minimum }} ≤ {{ title }} ≤ {{ maximum }}</small>
    <small v-else-if="sent && !edited" role="status">{{ pt('sent') }}</small>
    <small v-if="updated">{{ pt(sampled ? 'sampled' : 'latest') }} · {{ updated }}</small>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import Button from '@/shared/ui/components/Button.vue'
import ExtensionOutlet from '@/platform/extensions/ExtensionOutlet.vue'
import type { AppWidgetSnapshot } from '@/platform/extensions/types'
import type { RuntimeWidget } from '../app-mode/workflow-app-mode'
import type { PreviewNodeDisplay } from '../preview/useWorkflowPreviewDisplays'
import { presentationMessages } from '../app-mode/presentation-messages'

const props = defineProps<{
  widget: RuntimeWidget; title: string; display: PreviewNodeDisplay | null
  currentRun?: string
  disabledReason?: string
  disabled: boolean; busy: boolean; sent: boolean
}>()
const emit = defineEmits<{ send: [value: string | boolean | number] }>()
const { t } = useI18n()
const { t: pt } = useI18n({ useScope: 'local', messages: presentationMessages })
const params = computed(() => props.widget.parameters)
const numeric = computed(() => props.widget.kind === 'number')
const minimum = computed(() => Number(params.value.minimum ?? -1e9))
const maximum = computed(() => Number(params.value.maximum ?? 1e9))
const unit = computed(() => params.value.unit || '')
const input = ref<number | string>('')
const edited = ref(false)
const valid = computed(() => {
  if (props.widget.kind === 'button') return true
  if (!String(input.value).trim()) return false
  if (numeric.value) return Number(input.value) >= minimum.value && Number(input.value) <= maximum.value
  return props.widget.kind === 'text' && String(input.value).length <= 256
})
function submit() {
  if (!valid.value || props.busy || props.disabled) return
  edited.value = false
  emit('send', props.widget.kind === 'button' ? true : numeric.value ? Number(input.value) : String(input.value))
}

// 其他入口刷新时只保留最近的标量，不缓存图像或完整响应。
const latest = ref<string | number | boolean>()
const extensionSnapshot = computed<AppWidgetSnapshot>(() => ({
  projectId: props.widget.extension!.projectId, nodeId: props.widget.extension!.nodeId,
  nodeType: props.widget.extension!.binding.nodeType!, title: props.title, parameters: params.value,
  readonly: props.disabled || !props.widget.interactive, busy: props.busy, sent: props.sent,
  value: latest.value ?? null,
}))

async function sendValue(value: string | number | boolean) {
  const { kind, extension } = props.widget
  const allowed = (kind === 'button' && value === true)
    || (kind === 'number' && typeof value === 'number' && Number.isFinite(value)
      && value >= minimum.value && value <= maximum.value)
    || (kind === 'text' && typeof value === 'string' && value.trim() && value.length <= 256)
  if (!allowed || props.disabled || props.busy || !extension || !await extension.send(value)) {
    throw new Error(pt('disabledAction'))
  }
}
let sampledRun = ''
const samples = ref<number[]>([])
const updated = ref('')
const sampled = ref(false)
const interrupted = ref(false)
watch([() => props.display, () => props.currentRun], ([display, currentRun]) => {
  // 暂停界面包期间仍可能通过通用控件执行，重新挂载时沿用本入口最后的有效读数。
  if (!currentRun && !display?.stale) return
  const value = display?.payload.value
  if (!currentRun || !display || display.workflowRunId !== currentRun || display.stale
    || (typeof value === 'number' && !Number.isFinite(value))
    || (typeof value !== 'boolean' && typeof value !== 'number' && typeof value !== 'string')) {
    samples.value = []
    sampledRun = ''
    latest.value = undefined
    interrupted.value = !props.widget.interactive
    updated.value = ''
    return
  }
  latest.value = value
  interrupted.value = false
  if (props.widget.interactive) return
  if (currentRun === sampledRun) return
  sampledRun = currentRun
  const timestamp = display.payload.sampled_at
  const source = typeof timestamp === 'number' ? new Date(timestamp * 1000) : null
  sampled.value = !!source && Number.isFinite(source.getTime())
  updated.value = (sampled.value && source ? source : new Date()).toLocaleTimeString()
  if (props.widget.kind === 'trend' && typeof value === 'number') {
    samples.value = [...samples.value.slice(-59), value]
  }
}, { immediate: true })
const points = computed(() => {
  const values = samples.value
  const low = Math.min(...values)
  const range = Math.max(...values) - low
  return values.map((value, i) => `${300 * i / (values.length - 1)},${range ? 73 - 70 * (value - low) / range : 38}`).join(' ')
})
</script>

<style scoped>
.field-extension { min-height: 0; overflow: auto; padding: var(--am-space-md); align-content: safe center; }
.field-extension > small { display: block; text-align: center; color: var(--am-text-muted); margin-bottom: var(--am-space-xs); }
.field-widget { display: flex; flex-direction: column; justify-content: safe center; align-items: center; gap: 8px; min-width: 0; min-height: 0; padding: 10px 12px; overflow: auto; overflow-wrap: anywhere; container-type: inline-size; }
.field-widget form { display: flex; flex-wrap: wrap; align-items: center; justify-content: center; gap: var(--am-space-sm); max-width: 100%; }
.field-widget input {
  min-width: 0; flex: 1 1 110px; width: 100%; height: 36px; padding: 0 10px;
  border: 1px solid var(--am-border-strong); border-radius: var(--am-radius-md);
  outline: none; font: inherit; background: var(--am-input); color: var(--am-text);
}
.field-widget input:focus-visible { border-color: var(--am-input-focus-ring); }
.field-widget input[aria-invalid="true"] { border-color: var(--am-danger-border); }
.field-widget small[role="alert"] { color: var(--am-danger-text); }
.field-widget :deep(button) { max-width: 100%; white-space: normal; overflow-wrap: anywhere; }
.field-widget strong { font-size: clamp(22px, 8cqi, 36px); line-height: 1.15; overflow-wrap: anywhere; }
.field-widget strong small { font-size: .62em; }
.field-widget small, .state { color: var(--am-text-muted); }
.field-widget svg { width: 100%; height: auto; flex: 1 1 76px; min-height: 26px; max-height: 240px; }
.field-widget form > span { max-width: 100%; }
.field-widget strong, .field-widget small { max-width: 100%; }
.field-widget strong { font-variant-numeric: tabular-nums; }
.field-widget input { font-size: 16px; }
@container (width < 245px) {
  .field-widget form { gap: 5px; }
  .field-widget input { flex-basis: 70px; padding-inline: 6px; }
}
.state::before { content: ''; display: inline-block; width: .55em; height: .55em; border-radius: 50%; margin-inline-end: .4em; background: currentColor; }
.state.active, .field-widget svg { color: var(--am-action-primary); }
</style>
