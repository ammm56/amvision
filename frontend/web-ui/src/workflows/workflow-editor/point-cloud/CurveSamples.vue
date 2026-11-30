<template>
  <section v-if="curve.fit_weights" class="curve-samples">
    <div class="sample-tools"><span>{{ zh?'逐点证据':'Point evidence' }} · {{ zh?'完整已选支持':'Complete selected support' }} {{ rowCount }}</span></div>
    <table class="pagination-content"><thead><tr><th>{{ zh?'支持序号 / 片段':'Support index / segment' }}</th><th>{{ zh?'角区':'Sector' }}</th><th>{{ zh?'拟合权重':'Fit weight' }}</th><th>{{ zh?'拟合几何径向残差':'Fitted-geometry radial residual' }}</th><th>{{ zh?'残差分类':'Residual class' }}</th></tr></thead><tbody><tr v-for="row in visible" :key="row.index" :class="{selected:row.index===selectedIndex}"><td><button :aria-pressed="row.index===selectedIndex" @click="emit('select-point',row.index)">{{ row.index }}</button> / {{ row.segment }}</td><td>{{ curve.angular_sectors?.[row.index] }}</td><td>{{ curve.fit_weights[row.index] }}</td><td>{{ curve.radial_residuals?.[row.index] }} {{ unit }}</td><td>{{ curve.inlier_flags?.[row.index]?(zh?'内点':'Inlier'):(zh?'外点':'Outlier') }}</td></tr></tbody></table>
    <PaginationControls v-if="rowCount > 10" :offset="page * pageSize" :limit="pageSize"
      :item-count="visible.length" :total-count="rowCount" @previous="page--" @next="page++"
      @go="page = $event / pageSize" @update:limit="pageSize = $event; page = 0" />
  </section>
</template>
<script setup lang="ts">
import {computed,ref,watch} from 'vue'
import {useI18n} from 'vue-i18n'
import PaginationControls from '@/shared/ui/components/PaginationControls.vue'
import type {CurveDisplay} from './boundary-display'
const props=defineProps<{curve:CurveDisplay;segment:string;unit:string;selectedIndex?:number|null}>()
const emit=defineEmits<{'select-point':[index:number]}>()
const {locale}=useI18n(),zh=computed(()=>locale.value==='zh-CN'),page=ref(0)
const segments=computed(()=>props.curve.topology?.segments.filter(s=>!props.segment||s.segment_id===props.segment||s.group_id===props.segment)??[])
const rowCount=computed(()=>segments.value.reduce((total,s)=>total+s.count,0))
const pageSize = ref(20)
const visible=computed(()=>{
  const rows:{index:number;segment:string}[]=[];let offset=page.value*pageSize.value
  for(const s of segments.value){if(offset>=s.count){offset-=s.count;continue}for(let i=offset;i<s.count&&rows.length<pageSize.value;i++)rows.push({index:s.start+i,segment:s.segment_id});offset=0;if(rows.length===pageSize.value)break}
  return rows
})
watch(()=>[props.curve,props.segment],()=>{page.value=0},{flush:'sync'})
watch(()=>[props.selectedIndex,props.segment],()=>{let offset=0;for(const s of segments.value){if(props.selectedIndex!=null&&props.selectedIndex>=s.start&&props.selectedIndex<s.start+s.count){page.value=Math.floor((offset+props.selectedIndex-s.start)/pageSize.value);return}offset+=s.count}},{flush:'post',immediate:true})
</script>
<style scoped>
.sample-tools{display:flex;align-items:center;gap:8px;flex-wrap:wrap}table{width:100%;border-collapse:collapse;font-size:12px}th,td{text-align:left;padding:5px;border-bottom:1px solid var(--am-border);overflow-wrap:anywhere}
</style>
<style scoped>.selected{background:var(--am-surface-soft)}td button{font:inherit;color:var(--am-text);background:var(--am-surface);border:1px solid var(--am-border);border-radius:4px;min-width:28px;min-height:28px}</style>
