<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { getImage, getSourceImage, getSemanticMask, type Draft, type AnnotationObject, type AnnotationSample, type Category } from '../services/annotation.service'
import { useAnnotationText } from '../composables/useAnnotationText'
import { decodeMask, IGNORE } from '../services/semantic-mask'
const host = ref<HTMLElement | null>(null)
const visible = ref(false)
watch(host, (element, _, cleanup) => {
  if (!element || visible.value) return
  if (typeof IntersectionObserver === "undefined") { visible.value = true; return }
  const observer = new IntersectionObserver(entries => { if (entries.some(e => e.isIntersecting)) { visible.value = true; observer.disconnect() } }, { rootMargin: "150px" })
  observer.observe(element)
  cleanup(() => observer.disconnect())
})
const props = defineProps<{
  job: string
  sample: string
  alt: string
  fullSize?: boolean
  inherited?: boolean
  preview?: Pick<AnnotationSample, 'width' | 'height'> & { draft: Pick<Draft, 'objects' | 'semantic_mask'> }
  categories?: Category[]
  classification?: boolean
  candidates?: AnnotationObject[]
}>()
const palette = computed(() => new Map(props.categories?.map(item => [item.id, item])))
const className = computed(() => {
  const object = props.preview?.draft.objects[0]
  return props.classification && object ? palette.value.get(object.category_id)?.name : ''
})
const maskCanvas = ref<HTMLCanvasElement | null>(null)
const maskError = ref(false)
const { text } = useAnnotationText()
const maskErrorLabel = computed(() => text('掩膜读取失败', 'Could not load mask'))
watch([maskCanvas, () => props.preview?.draft.semantic_mask?.sha256, palette, () => props.sample], async ([canvas, digest], _, cleanup) => {
  maskError.value = false
  if (!canvas || !digest || !props.preview) return
  const controller = new AbortController()
  cleanup(() => controller.abort())
  const { width, height } = props.preview
  try {
    const blob = await getSemanticMask(props.job, props.sample, digest, controller.signal, props.inherited)
    const indexes = await decodeMask(blob, width * height)
    if (controller.signal.aborted) return
    const ctx = canvas.getContext('2d')
    if (!ctx) return
    canvas.width = width
    canvas.height = height
    const data = ctx.createImageData(width, height)
    const colors = new Map((props.categories ?? []).map(c => [c.id + 1, parseInt(c.color.slice(1), 16)]))
    colors.set(IGNORE, 0x94a3b8)
    indexes.forEach((value, i) => {
      if (value === 0) return
      const color = colors.get(value) ?? 0xe95454
      const offset = i * 4
      data.data[offset] = (color >>> 16) & 255
      data.data[offset + 1] = (color >>> 8) & 255
      data.data[offset + 2] = color & 255
      data.data[offset + 3] = 128
    })
    ctx.putImageData(data, 0, 0)
  } catch {
    if (!controller.signal.aborted) maskError.value = true
  }
})
const url = ref(''), error = ref(false), imgLoaded = ref(false)
let controller: AbortController | undefined
watch([() => props.job, () => props.sample, visible, () => props.inherited, () => props.fullSize] as const, async ([nextJob, nextSample, inView]) => {
  if (!inView) return
  controller?.abort(); controller = new AbortController(); const current = controller
  if (url.value) URL.revokeObjectURL(url.value)
  url.value = ''; error.value = false; imgLoaded.value = false
  try { const blob = await (props.inherited ? getSourceImage : getImage)(nextJob, nextSample, current.signal, !props.fullSize); if (!current.signal.aborted) url.value = URL.createObjectURL(blob) }
  catch { if (!current.signal.aborted) error.value = true }
}, { immediate:true })
onBeforeUnmount(() => { controller?.abort(); if(url.value) URL.revokeObjectURL(url.value) })
</script>
<template>
  <div v-if="url && preview" class="annotation-thumbnail">
    <img :src="url" :alt="alt" @load="imgLoaded = true" />
    <svg v-if="!classification && imgLoaded" :viewBox="[0,0,preview.width,preview.height].join(' ')" aria-hidden="true">
      <template v-for="object in preview.draft.objects" :key="object.id">
        <path v-if="object.polygons?.length" :d="[...object.polygons, ...(object.holes || [])].map(r => 'M'+r.reduce<string[]>((all,value,index)=>{ if(index%2===0) all.push(value+','+r[index+1]); return all },[]).join(' L')+' Z').join(' ')" fill-rule="evenodd" :fill="palette.get(object.category_id)?.color" fill-opacity=".22" :stroke="palette.get(object.category_id)?.color" vector-effect="non-scaling-stroke" />
        <rect v-else-if="object.bbox" :x="object.bbox[0]" :y="object.bbox[1]" :width="object.bbox[2]" :height="object.bbox[3]"
          :transform="object.rotation ? 'rotate('+object.rotation+' '+(object.bbox[0]+object.bbox[2]/2)+' '+(object.bbox[1]+object.bbox[3]/2)+')' : undefined"
          fill="none" :stroke="palette.get(object.category_id)?.color || 'currentColor'" vector-effect="non-scaling-stroke" stroke-width="1.5" />
        <template v-for="([x,y,visibility],index) in object.keypoints" :key="index">
          <circle v-if="visibility" :cx="x" :cy="y" :r="Math.max(preview.width,preview.height)/90" :fill="visibility === 1 ? 'none' : palette.get(object.category_id)?.color" :stroke="palette.get(object.category_id)?.color" vector-effect="non-scaling-stroke" />
        </template>
      </template>
      <template v-for="candidate in candidates" :key="candidate.id">
        <rect v-if="candidate.bbox" :x="candidate.bbox[0]" :y="candidate.bbox[1]" :width="candidate.bbox[2]" :height="candidate.bbox[3]"
          fill="none" :stroke="palette.get(candidate.category_id)?.color || 'currentColor'" vector-effect="non-scaling-stroke"
          stroke-width="2" stroke-dasharray="6 4" />
      </template>
    </svg>
    <canvas v-if="fullSize && preview.draft.semantic_mask" ref="maskCanvas" class="annotation-thumbnail-mask" aria-hidden="true" />
    <span v-if="maskError" role="alert" class="annotation-thumbnail-class">{{ maskErrorLabel }}</span>
    <span v-if="className" class="annotation-thumbnail-class">{{className}}</span>
  </div>
  <img v-else-if="url" :src="url" :alt="alt" />
  <div v-else ref="host" class="annotation-empty" style="min-height:24px" role="status">{{ error ? '—' : '…' }}</div>
</template>
<style scoped>
.annotation-thumbnail { position:relative }
.annotation-thumbnail-mask { position:absolute; inset:0; width:100%; height:100%; object-fit:contain; image-rendering:pixelated; pointer-events:none; }
.annotation-thumbnail svg { position:absolute; inset:0; width:100%; height:100%; pointer-events:none }
.annotation-thumbnail-class { position:absolute; bottom:4px; left:4px; max-width:calc(100% - 8px); overflow:hidden; text-overflow:ellipsis; white-space:nowrap; color:var(--am-text); background:var(--am-surface); border:1px solid var(--am-border); border-radius:4px; padding:1px 5px }
</style>
