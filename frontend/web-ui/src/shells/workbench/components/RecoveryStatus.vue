<template>
  <DefineDetails>
    <div class="recovery-details">
      <div v-if="!preparing" class="recovery-heading">
        <component v-if="inline" :is="icon" :size="16" :class="iconClass" aria-hidden="true" />
        <strong>{{ title }}</strong>
      </div>
      <p v-if="issue" class="recovery-issue">{{ issue }}</p>
      <div v-else-if="rows.length" class="recovery-rows">
        <template v-for="row in rows" :key="row.label">
          <span>{{ row.label }}</span>
          <span
            class="recovery-track"
            role="progressbar"
            :aria-label="row.label"
            :aria-valuenow="row.count"
            :aria-valuemax="row.total"
            :aria-valuetext="row.count + ' / ' + row.total"
          >
            <span :style="{ width: Math.min(100, 100 * row.count / row.total) + '%' }" />
          </span>
          <span class="recovery-count" aria-hidden="true">{{ row.count }} / {{ row.total }}</span>
        </template>
      </div>
    </div>
  </DefineDetails>

  <div v-if="preparing" class="recovery-startup">
    <Details />
  </div>
  <div v-else-if="inline" class="recovery-inline" role="status">
    <Details />
  </div>
  <TooltipProvider v-else :delay-duration="120">
    <TooltipRoot v-model:open="open" disable-closing-trigger>
      <TooltipTrigger
        class="recovery-trigger"
        :class="{ 'is-compact': compact }"
        :aria-label="issue || title"
        @click="open = isTouch ? !open : true"
      >
        <component :is="icon" :size="18" :class="iconClass" aria-hidden="true" />
        <template v-if="!compact">
          <span>{{ title }}</span>
          <ChevronRight :size="15" aria-hidden="true" />
        </template>
      </TooltipTrigger>
      <TooltipPortal>
        <TooltipContent
          side="right"
          align="end"
          :side-offset="16"
          :collision-padding="8"
          :style="{ zIndex: 'var(--am-z-popover)' }"
        >
          <div class="recovery-popover">
            <Details />
          </div>
        </TooltipContent>
      </TooltipPortal>
    </TooltipRoot>
  </TooltipProvider>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { ChevronRight, LoaderCircle, TriangleAlert } from '@lucide/vue'
import { createReusableTemplate, useMediaQuery } from '@vueuse/core'
import { TooltipContent, TooltipPortal, TooltipProvider, TooltipRoot, TooltipTrigger } from 'reka-ui'

const props = defineProps<{
  compact?: boolean
  preparing?: boolean
  rows: { label: string; count: number; total: number }[]
  issue?: string
}>()
const { t } = useI18n()
const [DefineDetails, Details] = createReusableTemplate()
const open = ref(false)
const shortScreen = useMediaQuery('(max-height: 759px)')
const isTouch = useMediaQuery('(hover: none)')
const inline = computed(() => !props.compact && !shortScreen.value)
watch(inline, () => { open.value = false })
const title = computed(() => t(props.issue ? 'startup.recoveryIssue' : 'startup.recovering'))
const icon = computed(() => props.issue ? TriangleAlert : LoaderCircle)
const iconClass = computed(() => props.issue ? 'recovery-warning' : 'recovery-spinner')
</script>

<style scoped>
.recovery-startup {
  margin-top: 20px;
  text-align: left;
}

.recovery-inline {
  margin-bottom: 6px;
  padding: 12px;
  border-top: 1px solid var(--am-border);
}

.recovery-trigger {
  display: flex;
  align-items: center;
  gap: 10px;
  height: 38px;
  margin-bottom: 6px;
  padding: 0 12px;
  border: 0;
  border-radius: var(--am-radius-sm);
  background: transparent;
  color: var(--am-sidebar-link);
  font: inherit;
  cursor: pointer;
}

.recovery-trigger.is-compact { justify-content: center; padding: 0; }
.recovery-trigger span { margin-right: auto; }
.recovery-trigger:hover,
.recovery-trigger:focus-visible { background: var(--am-hover-surface); }
.recovery-trigger:focus-visible { outline: 2px solid var(--am-focus-ring); outline-offset: -2px; }

.recovery-popover {
  width: min(252px, calc(100vw - 88px));
  padding: 16px;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-md);
  background: var(--am-surface);
  box-shadow: var(--am-shadow-floating);
}

.recovery-details { display: grid; gap: 10px; font-size: 12px; line-height: 16px; color: var(--am-text-muted); }
.recovery-heading { display: flex; align-items: center; gap: 8px; font-size: 13px; color: var(--am-text-strong); }
.recovery-warning { color: var(--am-warning-icon); }
.recovery-issue { margin: 0; line-height: 1.6; color: var(--am-warning-text); }
.recovery-spinner { color: var(--am-action-primary-strong); }
.recovery-rows {
  display: grid;
  grid-template-columns: max-content minmax(0, 1fr) max-content;
  align-items: center;
  gap: 6px 10px;
}

.recovery-track { height: 4px; overflow: hidden; border-radius: 2px; background: var(--am-progress-track); }
.recovery-track > span { display: block; height: 100%; border-radius: inherit; background: var(--am-progress-fill); }
.recovery-count { text-align: right; font-variant-numeric: tabular-nums; color: var(--am-text); }

@keyframes recovery-spin { to { transform: rotate(360deg); } }
@media (prefers-reduced-motion: no-preference) {
  .recovery-spinner { animation: recovery-spin 1.4s linear infinite; }
  .recovery-track > span { transition: width 200ms ease; }
}
</style>
