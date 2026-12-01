<template>
  <div class="model-list-toolbar">
    <Button class="model-list-toolbar__base-models" variant="ghost" @click="$emit('open-base-models')">
      <Database :size="17" aria-hidden="true" />{{ zh ? '基础模型' : 'Base models' }}
    </Button>
    <slot name="leading" />
    <SearchField v-if="search !== undefined" class="model-list-toolbar__search" :model-value="search"
      :aria-label="searchLabel" :placeholder="searchLabel" :clear-label="zh ? '清除搜索关键词' : 'Clear search term'"
      @update:model-value="$emit('update:search', $event)" />
    <slot />
  </div>
</template>

<script setup lang="ts">
import { Database } from '@lucide/vue'
import Button from '@/shared/ui/components/Button.vue'
import SearchField from '@/shared/ui/components/SearchField.vue'

defineProps<{ zh: boolean; search?: string; searchLabel?: string }>()
defineEmits<{ 'open-base-models': []; 'update:search': [value: string] }>()
</script>

<style scoped>
.model-list-toolbar { display:flex; align-items:center; gap:16px; flex-wrap:wrap; }
.model-list-toolbar__base-models { color:var(--am-action-primary-strong); padding-inline-start:0; }
.model-list-toolbar__search { width:clamp(220px, 26vw, 380px); max-width:100%; margin-inline-end:auto; grid-auto-flow:column; }
@media (max-width:1200px) {
  .model-list-toolbar { gap:12px; }
  .model-list-toolbar__search { width:220px; }
}
</style>
