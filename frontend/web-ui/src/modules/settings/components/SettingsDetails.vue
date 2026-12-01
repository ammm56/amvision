<template>
  <details class="settings-details">
    <summary>
      {{ label }}
      <ChevronDown :size="16" aria-hidden="true" />
    </summary>
    <div class="settings-details__body"><slot /></div>
  </details>
</template>

<script setup lang="ts">
import { ChevronDown } from '@lucide/vue'

defineProps<{ label: string }>()
</script>
