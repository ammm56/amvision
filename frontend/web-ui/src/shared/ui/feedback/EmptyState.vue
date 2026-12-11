<template>
  <section class="empty-state" :class="{ 'empty-state--illustrated': icon }">
    <component :is="icon" v-if="icon" class="empty-state__icon" :size="32" aria-hidden="true" />
    <h2>{{ title }}</h2>
    <p v-if="description">{{ description }}</p>
    <div class="empty-state__actions">
      <slot />
    </div>
  </section>
</template>

<script setup lang="ts">
import type { Component } from 'vue'

defineProps<{
  title: string
  description?: string
  icon?: Component
}>()
</script>

<style scoped>
.empty-state__icon { color: var(--am-text-muted); }
.empty-state--illustrated h2 {
  color: var(--am-text);
  font-size: 14px;
  font-weight: 600;
}
</style>
