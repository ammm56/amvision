<script setup lang="ts">
import { ref, watch } from 'vue'
const props = defineProps<{ file: File | null }>()
const url = ref('')
watch(() => props.file, (file, _, cleanup) => {
  url.value = file ? URL.createObjectURL(file) : ''
  const current = url.value
  if (current) cleanup(() => URL.revokeObjectURL(current))
}, { immediate: true })
</script>
<template>
  <video v-if="url" :key="url" :src="url" controls playsinline preload="metadata" class="ann-video-player" />
</template>
<style scoped>
.ann-video-player { display: block; width: 100%; max-height: 40vh; background: #101214; object-fit: contain; border-radius: var(--am-radius-md); }
</style>
