<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { getImage, type AnnotationObject, type AnnotationSample, type Category } from '../services/annotation.service'
const props = defineProps<{
  job: string
  sample: string
  alt: string
  preview?: Pick<AnnotationSample, 'width' | 'height' | 'draft'>
  categories?: Category[]
  classification?: boolean
  candidates?: AnnotationObject[]
}>()
const palette = computed(() => new Map(props.categories?.map(item => [item.id, item])))
const className = computed(() => {
  const object = props.preview?.draft.objects[0]
  return props.classification && object ? palette.value.get(object.category_id)?.name : ''
})
const url = ref(''), error = ref(false), imgLoaded = ref(false)
let controller: AbortController | undefined
watch([() => props.job, () => props.sample], async ([nextJob, nextSample], prev) => {
  if (url.value && prev && nextJob === prev[0] && nextSample === prev[1]) return
  controller?.abort(); controller = new AbortController(); const current = controller
  if (url.value) URL.revokeObjectURL(url.value)
  url.value = ''; error.value = false; imgLoaded.value = false
  try { const blob = await getImage(nextJob, nextSample, current.signal); if (!current.signal.aborted) url.value = URL.createObjectURL(blob) }
  catch { if (!current.signal.aborted) error.value = true }
}, { immediate:true })
onBeforeUnmount(() => { controller?.abort(); if(url.value) URL.revokeObjectURL(url.value) })
</script>
<template>
  <div v-if="url && preview" class="annotation-thumbnail">
    <img :src="url" :alt="alt" @load="imgLoaded = true" />
    <svg v-if="!classification && imgLoaded" :viewBox="[0,0,preview.width,preview.height].join(' ')" aria-hidden="true">
      <template v-for="object in preview.draft.objects" :key="object.id">
        <rect v-if="object.bbox" :x="object.bbox[0]" :y="object.bbox[1]" :width="object.bbox[2]" :height="object.bbox[3]"
          :transform="object.rotation ? 'rotate('+object.rotation+' '+(object.bbox[0]+object.bbox[2]/2)+' '+(object.bbox[1]+object.bbox[3]/2)+')' : undefined"
          fill="none" :stroke="palette.get(object.category_id)?.color || 'currentColor'" vector-effect="non-scaling-stroke" stroke-width="1.5" />
      </template>
      <template v-for="candidate in candidates" :key="candidate.id">
        <rect v-if="candidate.bbox" :x="candidate.bbox[0]" :y="candidate.bbox[1]" :width="candidate.bbox[2]" :height="candidate.bbox[3]"
          fill="none" :stroke="palette.get(candidate.category_id)?.color || 'currentColor'" vector-effect="non-scaling-stroke"
          stroke-width="2" stroke-dasharray="6 4" />
      </template>
    </svg>
    <span v-if="className" class="annotation-thumbnail-class">{{className}}</span>
  </div>
  <img v-else-if="url" :src="url" :alt="alt" />
  <div v-else class="annotation-empty" style="min-height:150px" role="status">{{ error ? '—' : '…' }}</div>
</template>
<style scoped>
.annotation-thumbnail { position:relative }
.annotation-thumbnail svg { position:absolute; inset:0; width:100%; height:100%; pointer-events:none }
.annotation-thumbnail-class { position:absolute; bottom:4px; left:4px; max-width:calc(100% - 8px); overflow:hidden; text-overflow:ellipsis; white-space:nowrap; color:var(--am-text); background:var(--am-surface); border:1px solid var(--am-border); border-radius:4px; padding:1px 5px }
</style>
