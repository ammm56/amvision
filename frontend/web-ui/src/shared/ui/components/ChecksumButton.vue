<template>
  <TooltipProvider v-if="value || load" :delay-duration="180">
    <TooltipRoot :open="open" disable-closing-trigger @update:open="show">
      <TooltipTrigger as-child>
        <Button variant="ghost" size="sm" icon-only :aria-label="[label, t('common.checksum.copy')].filter(Boolean).join(' · ')"
          @click.stop="copy" @keydown.esc="dismiss">
          <Check v-if="message === 'copied'" :size="15" aria-hidden="true" />
          <ShieldCheck v-else :size="15" aria-hidden="true" />
        </Button>
      </TooltipTrigger>
      <TooltipPortal>
        <TooltipContent side="top" :side-offset="6" :collision-padding="10" :style="{ zIndex: 'var(--am-z-tooltip)' }">
          <span class="checksum-tip">
            <strong>{{ label || 'SHA-256' }}</strong>
            <code v-if="digest">{{ digest }}</code>
            <span role="status">{{ t('common.checksum.' + (message || (digest ? 'copy' : 'reading'))) }}</span>
          </span>
        </TooltipContent>
      </TooltipPortal>
    </TooltipRoot>
  </TooltipProvider>
  <span v-else>—</span>
</template>

<script setup lang="ts">
import { Check, ShieldCheck } from '@lucide/vue'
import { TooltipContent, TooltipPortal, TooltipProvider, TooltipRoot, TooltipTrigger } from 'reka-ui'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useTranslation } from '@/platform/i18n'
import { copyPlainText } from '../clipboard'
import Button from './Button.vue'

const props = defineProps<{ value?: string | null; label?: string; load?: () => Promise<string | undefined> }>()
const { t } = useTranslation()
const open = ref(false)
const cached = ref('')
const digest = computed(() => props.value || cached.value)
const message = ref('')
let pending: Promise<void> | undefined
let disposed = false
onBeforeUnmount(() => { disposed = true })
watch(() => props.value, () => { message.value = ''; open.value = false })

function show(visible: boolean) {
  open.value = visible
  message.value = ''
  if (!visible || digest.value || !props.load || pending) return
  pending = props.load().then(value => {
    if (value) cached.value = value
    else message.value = 'readFailed'
  }).catch(() => { message.value = 'readFailed' }).finally(() => { pending = undefined })
}

async function copy() {
  show(true)
  if (pending) await pending
  if (!digest.value || disposed) return
  try {
    await copyPlainText(digest.value)
    message.value = 'copied'
  } catch {
    message.value = 'copyFailed'
  }
}

function dismiss(event: KeyboardEvent) {
  if (!open.value) return
  event.stopPropagation()
  event.preventDefault()
  show(false)
}
</script>

<style scoped>
.checksum-tip {
  display: grid;
  gap: 5px;
  max-width: min(360px, calc(100vw - 24px));
  padding: 10px 12px;
  border: 1px solid var(--am-border-strong);
  border-radius: 6px;
  background: var(--am-surface-raised);
  color: var(--am-text);
  box-shadow: var(--am-shadow-modal);
  font-size: 12px;
  line-height: 1.5;
  overflow-wrap: anywhere;
}
.checksum-tip code { word-break: break-all; white-space: normal; user-select: text; }
.checksum-tip [role="status"] { color: var(--am-text-muted); }
</style>
