<template>
  <DropdownMenuRoot>
    <DropdownMenuTrigger as-child>
      <Button ref="trigger" size="sm" icon-only :aria-label="t('customNodes.ui.more')">
        <Ellipsis :size="16" aria-hidden="true" />
      </Button>
    </DropdownMenuTrigger>
    <DropdownMenuPortal>
      <DropdownMenuContent class="node-pack-menu" :side-offset="4" align="end" @close-auto-focus="afterClose">
        <DropdownMenuItem class="node-pack-menu__item" @select="pending = 'nodes'"><Boxes :size="15" />{{ t('customNodes.ui.viewNodes') }}</DropdownMenuItem>
        <DropdownMenuItem class="node-pack-menu__item" @select="pending = 'versions'"><History :size="15" />{{ t('customNodes.ui.versions') }}</DropdownMenuItem>
        <DropdownMenuItem v-if="canDownload" class="node-pack-menu__item node-pack-menu__item--download" :disabled="downloadBusy" @select="pending = 'download'">
          <Download :size="15" />{{ t('customNodes.ui.downloadZip') }}
        </DropdownMenuItem>
        <DropdownMenuItem class="node-pack-menu__item" :disabled="busy" @select="pending = 'validate'"><CircleCheck :size="15" />{{ t('customNodes.actions.validate') }}</DropdownMenuItem>
        <DropdownMenuSeparator v-if="canChange" class="node-pack-menu__separator" />
        <DropdownMenuItem v-if="canChange" class="node-pack-menu__item" :disabled="busy || operationPending" @select="pending = enabled ? 'disable' : 'enable'">
          <component :is="enabled ? PowerOff : Power" :size="15" />{{ t(enabled ? 'customNodes.actions.disable' : 'customNodes.actions.enable') }}
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenuPortal>
  </DropdownMenuRoot>
</template>

<script setup lang="ts">
import { Boxes, CircleCheck, Download, Ellipsis, History, Power, PowerOff } from '@lucide/vue'
import { DropdownMenuContent, DropdownMenuItem, DropdownMenuPortal, DropdownMenuRoot, DropdownMenuSeparator, DropdownMenuTrigger } from 'reka-ui'
import { ref } from 'vue'
import { useI18n } from 'vue-i18n'
import Button from '@/shared/ui/components/Button.vue'

defineProps<{ enabled: boolean; canChange: boolean; canDownload: boolean; downloadBusy: boolean; busy: boolean; operationPending: boolean }>()
type Action = 'nodes' | 'versions' | 'validate' | 'disable' | 'enable' | 'download'
const emit = defineEmits<{ action: [Action] }>()
const { t } = useI18n()
const trigger = ref<InstanceType<typeof Button> | null>(null)
let pending: Action | undefined

function afterClose(event: Event): void {
  if (!pending) return
  event.preventDefault()
  trigger.value?.$el.focus({ preventScroll: true })
  const action = pending
  pending = undefined
  emit('action', action)
}
</script>

<style>
/* Reka 将菜单放到 body，弹层样式用模块专属类名匹配。 */
.node-pack-menu { z-index: var(--am-z-modal, 90); padding: 5px; min-width: 152px; background-color: var(--am-surface-raised, #202321); border: 1px solid var(--am-border); border-radius: 8px; box-shadow: var(--am-shadow-floating); }
.node-pack-menu__item { display: flex; gap: 8px; align-items: center; padding: 8px 10px; border-radius: 5px; cursor: pointer; font-size: 13px; outline: none; }
.node-pack-menu__item[data-highlighted] { background: var(--am-hover-surface); }
.node-pack-menu__item--download[data-highlighted] { color: var(--am-brand-primary); }
.node-pack-menu__item[data-disabled] { opacity: .55; cursor: default; }
.node-pack-menu__separator { margin: 4px; border-top: 1px solid var(--am-border); }
</style>
