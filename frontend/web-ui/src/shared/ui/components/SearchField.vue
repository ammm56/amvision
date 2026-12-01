<template>
  <div class="input-with-icon ui-search-field" :class="$attrs.class" :style="$attrs.style as CSSProperties">
    <Search :size="16" aria-hidden="true" />
    <input ref="input" v-bind="inputAttrs()" v-model="query" type="search" />
    <button v-if="clearLabel && query" type="button" class="ui-search-field__clear" :aria-label="clearLabel" @click="clear">
      <X :size="14" aria-hidden="true" />
    </button>
  </div>
</template>

<script setup lang="ts">
import { Search, X } from '@lucide/vue'
import { ref, useAttrs, type CSSProperties } from 'vue'

defineOptions({ inheritAttrs: false })
defineProps<{ clearLabel?: string }>()
const query = defineModel<string>({ required: true })
const input = ref<HTMLInputElement | null>(null)
const attrs = useAttrs()

function inputAttrs() {
  const { class: _class, style: _style, ...control } = attrs
  return control
}

function clear() {
  query.value = ''
  input.value?.focus()
}
</script>

<style scoped>
.ui-search-field { min-height: 36px; }
.ui-search-field:has(> button) { grid-template-columns: auto minmax(0, 1fr) auto; }
.ui-search-field:has(> button) input::-webkit-search-cancel-button { display: none; }
.ui-search-field__clear { display: grid; place-items: center; padding: 3px; border: 0; background: transparent; color: inherit; cursor: pointer; }
.ui-search-field__clear:hover { color: var(--am-text); }
</style>
