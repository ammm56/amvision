<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ChevronLeft, ChevronRight, Eye, EyeOff, Maximize, Minimize } from '@lucide/vue'
import Button from '@/shared/ui/components/Button.vue'
import PaginationControls from '@/shared/ui/components/PaginationControls.vue'
import SearchField from '@/shared/ui/components/SearchField.vue'
import Select from '@/shared/ui/components/Select.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import AnnotationImage from './AnnotationImage.vue'
import { listPublicationSamples, type AnnotationJob } from '../services/annotation.service'
import { useAnnotationText } from '../composables/useAnnotationText'

const props = defineProps<{ job: AnnotationJob; mode: string; ratios: [number, number, number] }>()
const emit = defineEmits<{ counts: [value: Record<string, number> | null] }>()
const { text } = useAnnotationText()
const query = ref('')
const split = ref('')
const offset = ref(0)
const selected = ref('')
const error = ref('')
const limit = ref(24)
const showAnnotations = ref(true)
const expanded = ref(false)
const loading = ref(false)
const gallery = ref<HTMLElement | null>(null)
const pendingPosition = ref<'first' | 'last' | null>(null)
const page = ref<Awaited<ReturnType<typeof listPublicationSamples>>>()
const active = computed(() => page.value?.items.find(item => item.id === selected.value))
const index = computed(() => page.value?.items.findIndex(item => item.id === selected.value) ?? -1)
const labels = computed(() => [
  { value: '', label: text('全部划分', 'All splits') },
  { value: 'train', label: text('训练集', 'Train') },
  { value: 'val', label: text('验证集', 'Validation') },
  { value: 'test', label: text('测试集', 'Test') },
])
watch([query, split, limit, () => props.job.id, () => props.mode], () => {
  offset.value = 0
  pendingPosition.value = null
}, { flush: 'sync' })
watch([query, split, offset, limit, () => props.job.id, () => props.job.revision, () => props.mode, () => props.ratios], (_, previous, cleanup) => {
  const controller = new AbortController()
  error.value = ''
  loading.value = true
  async function load() {
    try {
      const result = await listPublicationSamples(props.job.id, {
        mode: props.mode, train: props.ratios[0], val: props.ratios[1],
        split: split.value, q: query.value, offset: offset.value, limit: limit.value,
      }, controller.signal)
      if (controller.signal.aborted) return
      if (offset.value > 0 && offset.value >= result.total) {
        offset.value = Math.max(0, Math.floor((result.total - 1) / limit.value) * limit.value)
        return
      }
      page.value = result
      emit('counts', result.splits)
      if (pendingPosition.value || !result.items.some(item => item.id === selected.value)) {
        const next = pendingPosition.value === 'last' ? result.items.at(-1) : result.items[0]
        selected.value = next?.id ?? ''
      }
      pendingPosition.value = null
    } catch (cause) {
      if (controller.signal.aborted) return
      page.value = undefined
      emit('counts', null)
      error.value = (cause as Error).message
    } finally {
      if (!controller.signal.aborted) loading.value = false
    }
  }
  const timer = setTimeout(load, previous?.length ? 140 : 0)
  cleanup(() => { clearTimeout(timer); controller.abort() })
}, { immediate: true })

function goToOffset(next: number, position: 'first' | 'last' = 'first') {
  if (!page.value || loading.value || next < 0 || next >= page.value.total || next === offset.value) return
  pendingPosition.value = position
  offset.value = next
}
function selectAdjacent(direction: -1 | 1) {
  if (loading.value || index.value < 0) return
  const next = page.value?.items[index.value + direction]
  if (next) selected.value = next.id
  else goToOffset(offset.value + direction * limit.value, direction < 0 ? 'last' : 'first')
}
watch([gallery,selected], () => {
  const host = gallery.value
  const thumbnail = host?.querySelector<HTMLButtonElement>('[aria-pressed="true"]')
  if (!host || !thumbnail) return
  const outer = host.getBoundingClientRect(), inner = thumbnail.getBoundingClientRect()
  if (inner.top < outer.top) host.scrollTop += inner.top - outer.top
  else if (inner.bottom > outer.bottom) host.scrollTop += inner.bottom - outer.bottom
}, {flush:'post'})
</script>
<template>
  <section class="annotation-panel ann-publication-preview" :aria-label="text('图片预览','Image preview')">
    <h3>{{ text('图片预览', 'Image preview') }}</h3>
    <div class="ann-preview-tools">
      <SearchField v-model="query" :placeholder="text('搜索文件名','Search filenames')" :aria-label="text('搜索图片','Find image')" :clear-label="text('清除','Clear')" />
      <Select v-model="split" floating :options="labels" :aria-label="text('划分','Split')" />
      <Button
        icon-only
        :aria-label="text('显示标注', 'Show annotations')"
        :aria-pressed="showAnnotations"
        :title="showAnnotations ? text('隐藏标注', 'Hide annotations') : text('显示标注', 'Show annotations')"
        @click="showAnnotations = !showAnnotations"
      >
        <component :is="showAnnotations ? Eye : EyeOff" :size="16" aria-hidden="true" />
      </Button>
    </div>
    <InlineError v-if="error" :message="error"/>
    <div v-if="active && page" class="ann-preview-gallery" :class="{ 'is-expanded': expanded }" :aria-busy="loading">
      <div class="ann-preview-current">
        <div class="ann-preview-caption">
          <strong :title="active.file_name">{{ active.file_name }}</strong>
          <span v-if="mode==='preserve_source'">{{ active.inherited ? text('沿用来源','Inherited') : text('本次标注','Relabeled') }}</span>
          <div class="ann-preview-actions">
            <Button icon-only size="sm" :aria-label="text('上一张','Previous image')" :disabled="loading || offset + index <= 0" @click="selectAdjacent(-1)"><ChevronLeft :size="15"/></Button>
            <Button icon-only size="sm" :aria-label="text('下一张','Next image')" :disabled="loading || offset + index >= page.total - 1" @click="selectAdjacent(1)"><ChevronRight :size="15"/></Button>
            <Button icon-only size="sm" :aria-pressed="expanded" :aria-label="expanded ? text('还原预览','Restore preview') : text('放大预览','Enlarge preview')" @click="expanded = !expanded"><component :is="expanded ? Minimize : Maximize" :size="15"/></Button>
          </div>
        </div>
        <div class="ann-publish-image">
          <AnnotationImage :job="job.id" :sample="active.id" :alt="active.file_name" :inherited="active.inherited" :preview="showAnnotations ? active : undefined" :categories="job.rules.categories" :classification="job.task_type==='classification'" full-size />
        </div>
      </div>
      <div v-show="!expanded" ref="gallery" class="ann-publish-thumbs" :aria-label="text('图片缩略图','Sample thumbnails')">
        <button v-for="item in page.items" :key="item.id" type="button" :title="item.file_name" :aria-label="item.file_name" :aria-pressed="selected===item.id" @click="selected=item.id">
          <span class="ann-thumb-image"><AnnotationImage :job="job.id" :sample="item.id" :alt="item.file_name" :inherited="item.inherited" :preview="showAnnotations ? item : undefined" :categories="job.rules.categories" :classification="job.task_type==='classification'" /></span>
          <span class="ann-thumb-name">{{ item.file_name }}</span>
        </button>
      </div>
    </div>
    <p v-else-if="page">{{text('没有匹配的样本','No matching samples')}}</p>
    <PaginationControls
      v-if="page?.total"
      class="ann-preview-pagination"
      :aria-label="text('图片预览分页', 'Image preview pagination')"
      :offset="page.offset"
      :limit="page.limit"
      :item-count="page.items.length"
      :total-count="page.total"
      :page-sizes="[12, 24, 48]"
      :disabled="loading"
      @previous="goToOffset(offset - limit)"
      @next="goToOffset(offset + limit)"
      @go="goToOffset"
      @update:limit="limit = $event"
    />
    <p v-if="mode==='preserve_source' && page" class="annotation-muted">{{text('本次标注','Relabeled')}} {{page.annotated_count}} · {{text('沿用来源','Inherited')}} {{page.inherited_count}}</p>
  </section>
</template>
<style scoped>
.ann-publication-preview { display:flex; flex-direction:column; gap:10px; min-width:0; container-type:inline-size; }
h3, p { margin:0; }
.ann-preview-tools,.ann-preview-actions,.ann-preview-caption { display:flex; align-items:center; gap:6px; min-width:0; }
.ann-preview-tools { flex-wrap:wrap; }
.ann-preview-tools > :first-child { flex:1 1 140px; min-width:0; }
.ann-preview-pagination { flex-flow:row nowrap; align-items:center; }
.ann-preview-pagination :deep(.pagination-controls__summary) { flex:none; white-space:nowrap; }
.ann-preview-pagination :deep(.pagination-controls__actions),
.ann-preview-pagination :deep(.pagination-controls__buttons) { flex-wrap:nowrap; width:auto; white-space:nowrap; }
@container (max-width: 720px) {
  .ann-preview-pagination { gap:8px; padding:8px; }
  .ann-preview-pagination :deep(.pagination-controls__actions) { gap:6px; }
  .ann-preview-pagination :deep(.pagination-controls__buttons) { gap:4px; }
  .ann-preview-pagination :deep(.pagination-controls__buttons .ui-button) { padding-inline:6px; }
}
@container (max-width: 520px) {
  .ann-preview-pagination :deep(.pagination-controls__buttons > :not(:first-child, :last-child, [aria-current="page"])) { display:none; }
}
.ann-preview-gallery { display:grid; flex:1 0 auto; grid-template-columns:minmax(0, 1fr) minmax(82px, 28%); grid-template-rows:minmax(0,1fr); gap:10px; height:clamp(242px,36vh,420px); }
.ann-preview-gallery.is-expanded { grid-template-columns:minmax(0,1fr); height:min(62vh,650px); }
.ann-preview-current { display:grid; grid-template-rows:auto minmax(0,1fr); gap:7px; min-height:0; min-width:0; }
.ann-preview-caption { font-size:12px; }
.ann-preview-caption strong,.ann-thumb-name { overflow:hidden; white-space:nowrap; text-overflow:ellipsis; }
.ann-preview-caption > span { flex:none; color:var(--am-text-muted); }
.ann-preview-actions { flex:none; margin-left:auto; gap:3px; }
.ann-publish-image,.ann-thumb-image { display:block; min-height:0; min-width:0; background:var(--am-page); }
.ann-publish-image { border:1px solid var(--am-border); border-radius:var(--am-radius-sm); overflow:hidden; }
.ann-publish-image :deep(img),.ann-publish-image :deep(.annotation-thumbnail),.ann-thumb-image :deep(img),.ann-thumb-image :deep(.annotation-thumbnail) { display:block; width:100%; height:100%; object-fit:contain; }
.ann-publish-thumbs { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); grid-auto-rows:clamp(76px,12cqi,110px); align-content:start; gap:6px; min-height:0; overflow-y:auto; scrollbar-width:thin; }
.ann-publish-thumbs button { display:grid; grid-template-rows:minmax(0,1fr) auto; min-width:0; color:inherit; text-align:left; padding:0; overflow:hidden; cursor:pointer; border:1px solid var(--am-border); background:var(--am-surface); border-radius:4px; }
.ann-publish-thumbs button[aria-pressed=true] { border-color:var(--am-brand-primary); background:var(--am-brand-soft); }
.ann-thumb-image { height:100%; }
.ann-thumb-name { display:block; padding:3px; font:inherit; font-size:12px; }
@container (max-width: 540px) {
  .ann-preview-gallery { grid-template-columns:minmax(0,1fr) 84px; }
  .ann-publish-thumbs { grid-template-columns:minmax(0,1fr); }
}
</style>
