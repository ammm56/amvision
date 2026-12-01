<template>
  <div v-if="enabled" class="page-loading" role="status">
    <span class="visually-hidden">{{ t('common.loadingPage') }}</span>
    <div class="page-loading__skeleton" aria-hidden="true">
      <div class="page-loading__toolbar">
        <span class="page-loading__bar page-loading__search" />
        <span class="page-loading__bar page-loading__action" />
        <span class="page-loading__bar page-loading__action" />
      </div>
      <div class="page-loading__table">
        <div v-for="row in 8" :key="row" class="page-loading__row" :class="{ 'page-loading__row--heading': row === 1 }">
          <span v-for="column in 6" :key="column" class="page-loading__bar page-loading__cell" />
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { inject } from 'vue'
import { useTranslation } from '@/platform/i18n'
import { pageSkeletonEnabledKey } from './page-loading-context'

const { t } = useTranslation()
const enabled = inject(pageSkeletonEnabledKey, true)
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

.page-loading__toolbar {
  display: flex;
  gap: var(--am-space-md);
}

.page-loading__bar {
  --skeleton-base: color-mix(in srgb, var(--am-border) 68%, var(--am-surface));
  --skeleton-highlight: color-mix(in srgb, var(--am-hover-surface) 55%, var(--am-surface));
  border-radius: var(--am-radius-sm);
  background-color: var(--skeleton-base);
  background-image: linear-gradient(100deg, transparent 35%, var(--skeleton-highlight), transparent 65%);
  background-size: 250% 100%;
  animation: skeleton-sweep 1.7s ease-in-out infinite;
}

.page-loading__search {
  inline-size: min(34%, 20rem);
  block-size: 36px;
  margin-inline-end: auto;
}

.page-loading__action {
  inline-size: clamp(3rem, 11cqi, 6rem);
  block-size: 36px;
}

.page-loading__table {
  overflow: hidden;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-md);
  background: var(--am-surface);
}

.page-loading__row {
  display: grid;
  grid-template-columns: 28fr 17fr 13fr 12fr 18fr 12fr;
  align-items: center;
  gap: var(--am-space-lg);
  min-block-size: 52px;
  padding-inline: var(--am-space-lg);
}

.page-loading__row + .page-loading__row {
  border-block-start: 1px solid var(--am-border);
}

.page-loading__row--heading {
  min-block-size: 42px;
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

.page-loading__row--heading .page-loading__cell {
  inline-size: min(55%, 4rem);
}

@keyframes skeleton-sweep {
  from { background-position: 100% 0; }
  to { background-position: 0 0; }
}

@container (max-width: 560px) {
  .page-loading__row {
    grid-template-columns: 2fr 1fr 1fr;
  }

  .page-loading__cell:nth-child(even) {
    display: none;
  }
}

@media (prefers-reduced-motion: reduce) {
  .page-loading__bar {
    background-image: none;
    animation: none;
  }
}
</style>
