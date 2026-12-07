<script setup lang="ts">
import { ref, watch } from 'vue'
import Button from '@/shared/ui/components/Button.vue'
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
    <div v-if="error" role="alert" class="annotation-error">{{error}} <Button @click="retry++">{{text('重试','Retry')}}</Button></div>
    <div v-else-if="loading" role="status">{{text('正在读取样本…','Loading samples…')}}</div>
    <div v-else class="sample-list">
      <label v-for="row in rows" :key="row.sample_id"><input v-model="selected" type="checkbox" :value="row.sample_id"/><span>{{row.file_name}}</span><small>{{row.split}}</small></label>
      <span v-if="!rows.length">{{text('当前版本没有样本','No samples in this version')}}</span>
    </div>
    <footer class="annotation-toolbar">
      <span class="grow">{{text('已选','Selected')}} {{selected.length}} / {{total}}</span>
      <Button :disabled="loading || offset===0" @click="offset-=limit">{{text('上一页','Previous')}}</Button>
      <Button :disabled="loading || offset+limit>=total" @click="offset+=limit">{{text('下一页','Next')}}</Button>
    </footer>
  </section>
</template>
<style scoped>
.sample-picker{display:grid;gap:12px}.sample-list{max-height:32vh;overflow:auto;border-block:1px solid var(--am-border)}
.sample-list label{display:flex;align-items:center;padding:7px;gap:8px}.sample-list span{flex:1;overflow-wrap:anywhere}.sample-list small{color:var(--am-text-muted)}
</style>
