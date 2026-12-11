<script setup lang="ts">
import { computed, ref, useId } from 'vue'
import { Info } from '@lucide/vue'
defineProps<{ label: string; content?: string }>()
const id = useId(), hovered = ref(false), focused = ref(false), pinned = ref(false), dismissed = ref(false)
const open = computed(() => !dismissed.value && (hovered.value || focused.value || pinned.value))
function close() { dismissed.value = true; pinned.value = false }
function toggle() { if (pinned.value) close(); else { pinned.value = true; dismissed.value = false } }
</script>
<template>
  <span class="annotation-help" @mouseenter="hovered = true; dismissed = false" @mouseleave="hovered = false" @keydown.esc.stop="close">
    <button type="button" :aria-label="label" :aria-describedby="open ? id : undefined" :aria-expanded="open" @focus="focused = true; dismissed = false" @blur="focused = false; pinned = false" @click="toggle"><Info :size="16" /></button>
    <span v-if="open" :id="id" role="tooltip" class="annotation-help-content"><slot>{{ content }}</slot></span>
  </span>
</template>
<style scoped>
.annotation-help{position:relative;display:inline-flex;vertical-align:middle}.annotation-help button{display:inline-flex;border:0;padding:4px;background:transparent;color:var(--am-text-muted);cursor:pointer}.annotation-help-content{position:absolute;z-index:20;top:100%;right:0;width:260px;max-width:70vw;white-space:pre-line;background:var(--am-surface);color:var(--am-text);border:1px solid var(--am-border);border-radius:6px;padding:12px;box-shadow:0 4px 16px #0002;font-size:12px;line-height:1.6}
</style>
