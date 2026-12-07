<template>
  <div v-if="enabled && visible" class="page-loading" role="status">
    <span class="visually-hidden">{{ t('common.loadingPage') }}</span>
    <div class="page-loading__skeleton" aria-hidden="true">
      <div class="page-loading__table">
        <div v-for="row in 5" :key="row" class="page-loading__row">
          <span v-for="column in 4" :key="column" class="page-loading__bar page-loading__cell" />
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { inject, ref, watch } from 'vue'
import { useTranslation } from '@/platform/i18n'
import { pageSkeletonEnabledKey } from './page-loading-context'

const { t } = useTranslation()
const enabled = inject(pageSkeletonEnabledKey, true)
const visible = ref(false)
watch(() => Boolean(typeof enabled === 'boolean' ? enabled : enabled.value), (allowed, _, onCleanup) => {
  if (!allowed) {
    visible.value = false
    return
  }
  const timer = setTimeout(() => { visible.value = true }, 150)
  onCleanup(() => clearTimeout(timer))
}, { immediate: true })
</script>

<style scoped>
.page-loading {
  container-type: inline-size;
  background: var(--am-page);
  overflow: hidden;
}

.page-loading__skeleton {
  display: grid;
  gap: var(--am-space-lg);
}

.page-loading__bar {
  --skeleton-base: color-mix(in srgb, var(--am-border) 68%, var(--am-surface));
  border-radius: var(--am-radius-sm);
  background-color: var(--skeleton-base);
}

.page-loading__table {
  overflow: hidden;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-md);
  background: var(--am-surface);
  animation: skeleton-pulse 1.5s ease-in-out infinite alternate;
}

.page-loading__row {
  display: grid;
  grid-template-columns: 2fr 1fr 1fr 1fr;
  align-items: center;
  gap: var(--am-space-lg);
  min-block-size: 52px;
  padding-inline: var(--am-space-lg);
}

.page-loading__row + .page-loading__row {
  border-block-start: 1px solid var(--am-border);
}

.page-loading__cell {
  inline-size: min(68%, 6rem);
  block-size: 10px;
}

.page-loading__cell:first-child {
  inline-size: 72%;
}

.page-loading__row:nth-child(odd) .page-loading__cell:first-child {
  inline-size: 55%;
}

@keyframes skeleton-pulse {
  to { opacity: .65; }
}

@container (max-width: 560px) {
  .page-loading__row {
    grid-template-columns: 2fr 1fr;
  }

  .page-loading__cell:nth-child(even) {
    display: none;
  }
}

@media (prefers-reduced-motion: reduce) {
  .page-loading__table {
    animation: none;
  }
}
</style>
