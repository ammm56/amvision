<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import PaginationControls from '@/shared/ui/components/PaginationControls.vue'
import SearchField from '@/shared/ui/components/SearchField.vue'
import Select from '@/shared/ui/components/Select.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import AnnotationImage from './AnnotationImage.vue'
import { listPublicationSamples, type AnnotationJob } from '../services/annotation.service'
import { useAnnotationText } from '../composables/useAnnotationText'
const props = defineProps<{job:AnnotationJob; mode:string; ratios:[number,number,number]}>()
const emit = defineEmits<{ counts: [value: Record<string, number> | null] }>()
const {text}=useAnnotationText()
const query=ref(''), split=ref(''), offset=ref(0), selected=ref(''), error=ref('')
const page=ref<Awaited<ReturnType<typeof listPublicationSamples>>>()
const active=computed(()=>page.value?.items.find(s=>s.id===selected.value))
const labels=computed(()=>[{value:'',label:text('全部划分','All splits')},{value:'train',label:text('训练集','Train')},{value:'val',label:text('验证集','Validation')},{value:'test',label:text('测试集','Test')}])
watch([query, split, ()=>props.job.id, ()=>props.mode],()=>{offset.value=0}, {flush:'sync'})
watch([query,split,offset,()=>props.job.id,()=>props.job.revision,()=>props.mode,()=>props.ratios], (_, previous, cleanup)=>{
  const controller=new AbortController()
  error.value=''
  async function load() {
    try {
      const result=await listPublicationSamples(props.job.id,{mode:props.mode,train:props.ratios[0],val:props.ratios[1],split:split.value,q:query.value,offset:offset.value,limit:24},controller.signal)
      if(controller.signal.aborted)return
      if(result.total && offset.value>=result.total){offset.value=Math.floor((result.total-1)/24)*24;return}
      page.value=result
      emit('counts', result.splits)
      if(!result.items.some(s=>s.id===selected.value))selected.value=result.items[0]?.id ?? ''
    } catch(cause){if(!controller.signal.aborted){page.value=undefined;emit('counts', null);error.value=(cause as Error).message}}
  }
  const timer=setTimeout(load,previous?.length ? 140 : 0)
  cleanup(()=>{clearTimeout(timer);controller.abort()})
},{immediate:true})
</script>
<template>
  <section class="annotation-panel ann-publication-preview">
    <div class="annotation-toolbar"><SearchField v-model="query" :placeholder="text('搜索图片','Find image')" :aria-label="text('搜索图片','Find image')" :clear-label="text('清除','Clear')" /><Select v-model="split" :options="labels" :aria-label="text('划分','Split')" /></div>
    <InlineError v-if="error" :message="error"/>
    <template v-if="active">
      <div class="ann-preview-caption"><strong>{{active.file_name}}</strong><span v-if="mode==='preserve_source'">{{ active.inherited ? text('沿用来源','Inherited') : text('本次标注','Relabeled') }}</span></div>
      <AnnotationImage class="ann-publish-image" :job="job.id" :sample="active.id" :alt="active.file_name" :inherited="active.inherited" :preview="active" :categories="job.rules.categories" :classification="job.task_type==='classification'" full-size />
    </template>
    <div v-if="page?.items.length" class="ann-publish-thumbs"><button v-for="item in page.items" :key="item.id" type="button" :title="item.file_name" :aria-label="item.file_name" :aria-pressed="selected===item.id" @click="selected=item.id"><AnnotationImage :job="job.id" :sample="item.id" :alt="item.file_name" :inherited="item.inherited" /></button></div>
    <p v-else-if="page">{{text('没有匹配的样本','No matching samples')}}</p>
    <PaginationControls v-if="page && page.total>24" :limit="24" :offset="offset" :total-count="page.total" :item-count="page.items.length" :page-sizes="[]" @previous="offset-=24" @next="offset+=24" @go="offset=$event"/>
    <div v-if="mode==='preserve_source' && page" class="ann-preview-caption"><span>{{text('本次标注','Relabeled')}} {{page.annotated_count}} · {{text('沿用来源','Inherited')}} {{page.inherited_count}}</span><span v-for="item in labels.slice(1)" :key="item.value">{{item.label}} {{page.splits[item.value] || 0}}</span></div>
  </section>
</template>
<style scoped>
.ann-publication-preview { display:grid;align-content:start;gap:10px;min-width:0; }
.ann-preview-caption { display:flex;align-items:center;gap:8px;flex-wrap:wrap;font-size:12px; }
.ann-publish-image { width:100%;height:clamp(180px,30vh,360px);background:var(--am-page); }
.ann-publish-image :deep(img) { width:100%;height:100%;object-fit:contain; }
.ann-publish-thumbs { display:flex;gap:6px;overflow-x:auto; }
.ann-publish-thumbs button {flex:0 0 64px;height:46px;padding:2px;border:1px solid var(--am-border);background:var(--am-surface);border-radius:4px;}
.ann-publish-thumbs :deep(img) { width:100%;height:100%;object-fit:contain; }
.ann-publish-thumbs button[aria-pressed=true] { border-color:var(--am-brand-primary); }
</style>
