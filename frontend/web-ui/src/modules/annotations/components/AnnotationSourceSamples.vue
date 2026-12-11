<script setup lang="ts">
import { ref, watch } from 'vue'
import Button from '@/shared/ui/components/Button.vue'
import PaginationControls from '@/shared/ui/components/PaginationControls.vue'
import DatasetSampleImage from '@/modules/datasets/components/DatasetSampleImage.vue'
import { listDatasetSamples, type DatasetSample } from '@/modules/datasets/services/dataset-workspace.service'
import { useAnnotationText } from '../composables/useAnnotationText'

const props = defineProps<{ dataset: string; version: string }>()
const selected = defineModel<string[]>({ required: true })
const { text } = useAnnotationText()
const rows = ref<DatasetSample[]>([])
const offset = ref(0), total = ref(0), retry = ref(0)
const error = ref(''), loading = ref(false)
const limit = 24

watch([() => props.version, offset, retry], async (_, __, invalidate) => {
  const abort = new AbortController()
  invalidate(() => abort.abort())
  loading.value = true
  error.value = ''
  rows.value = []
  try {
    const result = await listDatasetSamples(props.dataset, props.version, {
      offset: offset.value, limit, sort: 'filename',
    }, abort.signal)
    if (!abort.signal.aborted) {
      rows.value = result.items
      total.value = result.total
    }
  } catch (cause) {
    if (!abort.signal.aborted) error.value = (cause as Error).message
  } finally {
    if (!abort.signal.aborted) loading.value = false
  }
}, { immediate: true })
</script>
<template>
  <section class="sample-picker" :aria-busy="loading">
    <strong class="sample-selection-count">{{ text('已选', 'Selected') }} {{ selected.length }} / {{ total }}</strong>
    <div v-if="error" role="alert" class="annotation-error">{{error}} <Button @click="retry++">{{text('重试','Retry')}}</Button></div>
    <div v-else-if="loading" role="status">{{text('正在读取样本…','Loading samples…')}}</div>
    <div v-else class="sample-list">
      <article v-for="row in rows" :key="row.sample_id" class="sample-choice">
        <DatasetSampleImage :dataset-id="dataset" :sample="row" :categories="[]" :show-annotations="false" />
        <label>
          <input v-model="selected" type="checkbox" :value="row.sample_id" :aria-label="row.file_name" />
          <span :title="row.file_name">{{ row.file_name }}</span><small>{{ row.split }}</small>
        </label>
      </article>
      <span v-if="!rows.length">{{text('当前版本没有样本','No samples in this version')}}</span>
    </div>
    <PaginationControls v-if="total" :offset="offset" :limit="limit" :total-count="total"
      :item-count="rows.length" :page-sizes="[]" :disabled="loading"
      @previous="offset -= limit" @next="offset += limit" @go="offset = $event" />
  </section>
</template>
<style scoped>
.sample-picker { display: grid; min-width: 0; gap: 12px; }
.sample-selection-count { font-size: 13px; }
.sample-list { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(154px, 100%), 1fr)); gap: 10px; }
.sample-choice { position: relative; min-width: 0; border: 1px solid var(--am-border); border-radius: var(--am-radius-md); overflow: hidden; }
.sample-choice:has(:checked), .sample-choice:focus-within { border-color: var(--am-brand-primary); }
.sample-choice .dataset-sample-image { aspect-ratio: 4 / 3; height: auto; }
.sample-choice label { display: flex; align-items: baseline; gap: 8px; padding: 8px; font-size: 12px; cursor: pointer; }
.sample-choice label::before { content: ''; position: absolute; inset: 0; }
.sample-choice input { position: absolute; top: 8px; left: 8px; margin: 0; }
.sample-choice span { flex: 1; min-width: 0; white-space: nowrap; text-overflow: ellipsis; overflow: hidden; }
.sample-choice small { color: var(--am-text-muted); }
.sample-choice :deep(.dataset-image-error button) { position: relative; z-index: 1; }
</style>
