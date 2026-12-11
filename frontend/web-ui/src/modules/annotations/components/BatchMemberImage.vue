<script setup lang="ts">
import { ref, watch } from 'vue'
import { batchImage, type FrameEdit } from '../services/annotation.service'
const props = defineProps<{ project: string; batch: string; member: number; thumbnail?: boolean; alt: string; edit?: FrameEdit }>()
const emit = defineEmits<{ dimensions: [width: number, height: number] }>()
const url = ref('')
const failed = ref(false)
function loaded(event: Event) {
  const image = event.target as HTMLImageElement
  emit('dimensions', image.naturalWidth, image.naturalHeight)
}
watch(() => [props.project, props.batch, props.member, props.thumbnail, props.edit?.crop, props.edit?.rotation], async (_, __, cleanup) => {
  const controller = new AbortController()
  let objectUrl = ''
  cleanup(() => { controller.abort(); if (objectUrl) URL.revokeObjectURL(objectUrl) })
  url.value = ''
  failed.value = false
  try {
    const blob = await batchImage(props.project, props.batch, props.member, !!props.thumbnail, controller.signal, props.edit)
    if (!controller.signal.aborted) url.value = objectUrl = URL.createObjectURL(blob)
  } catch { if (!controller.signal.aborted) failed.value = true }
}, { immediate: true })
</script>
<template><img v-if="url" :src="url" :alt="alt" @load="loaded" /><span v-else role="status">{{ failed ? '—' : '…' }}</span></template>
