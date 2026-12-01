<template>
  <details class="integration-disclosure" :name="group">
    <summary class="integration-disclosure__header">
      <span class="integration-disclosure__label">
        {{ title }}<small v-if="count !== undefined" class="integration-disclosure__count"> · {{ count }}</small>
      </span>
      <ChevronDown class="integration-disclosure__chevron" :size="16" aria-hidden="true" />
    </summary>
    <div class="integration-disclosure__body"><slot /></div>
  </details>
</template>

<script setup lang="ts">
import { ChevronDown } from '@lucide/vue'

defineProps<{ title: string; count?: number; group?: string }>()
</script>

<style scoped>
.integration-disclosure {
  min-width: 0;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-md);
  background: var(--am-surface);
}

.integration-disclosure__header {
  display: flex;
  min-height: 38px;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px 12px;
  border-radius: inherit;
  color: var(--am-text-strong);
  font-weight: 600;
  list-style: none;
  cursor: pointer;
}

.integration-disclosure__header::-webkit-details-marker { display: none; }
.integration-disclosure__header:hover { background: var(--am-hover-surface); }
.integration-disclosure__header:focus-visible { outline: 2px solid var(--am-brand-primary); outline-offset: -2px; }
.integration-disclosure[open] > .integration-disclosure__header {
  border-end-start-radius: 0;
  border-end-end-radius: 0;
  background: var(--am-surface-soft);
}

.integration-disclosure__label { min-width: 0; overflow-wrap: anywhere; }
.integration-disclosure__chevron { flex: none; color: var(--am-text-muted); }
.integration-disclosure[open] .integration-disclosure__chevron { transform: rotate(180deg); }
.integration-disclosure__count { color: var(--am-text-muted); font-size: inherit; font-weight: 400; }

.integration-disclosure__body {
  display: grid;
  min-width: 0;
  gap: 10px;
  padding: 12px;
  border-block-start: 1px solid var(--am-border);
  overflow-wrap: anywhere;
}
</style>
