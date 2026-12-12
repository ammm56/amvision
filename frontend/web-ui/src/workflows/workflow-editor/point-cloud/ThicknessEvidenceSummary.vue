<template>
  <section v-if="item?.kind==='measure-thickness'" class="thickness-evidence">
    <dl>
      <dt>{{ zh?'整体厚度统计':'Overall thickness statistic' }}</dt><dd>{{ thicknessStatisticLabel(object(item.method.parameters).core_statistic,zh) }}</dd>
      <dt>{{ zh?'完整核心 / 可计算 / 窗外点数':'Core / computable / outside points' }}</dt>
      <dd>{{ item.support[0]?.point_count??'-' }} / {{ detail.diagnostic_count }} / {{ detail.outside_count }}</dd>
      <template v-if="!item.valid"><dt>{{ zh?'诊断中位数（不是有效厚度）':'Diagnostic median (not valid thickness)' }}</dt><dd :title="raw(detail.diagnostic_median)">{{ number(detail.diagnostic_median) }} {{ unit }}</dd></template>
      <template v-if="detail.outside_source_index!==null"><dt>{{ zh?'首个窗外原始行号':'First outside source index' }}</dt><dd>{{ detail.outside_source_index }}</dd></template>
      <template v-if="bilateral"><dt>{{ zh?'厚度定义':'Thickness definition' }}</dt><dd>{{ zh?'局部切平面法向距离，非曲面最短距离':'Local tangent normal distance, not shortest surface distance' }}</dd></template>
    </dl>
    <label v-if="separated">{{ zh?'逐窗统计':'Window statistics' }}<UiSelect v-model="population" :options="[{value:'core',label:zh?'整体厚度核心':'Thickness core'},{value:'local',label:zh?'局部半高取样':'Half-height samples'}]" floating /></label>
    <dl v-if="separated&&population==='local'"><dt>{{ zh?'取样 / 可计算 / 窗外点数':'Samples / computable / outside' }}</dt><dd>{{ object((sample.support as unknown[])?.[0]).point_count??'-' }} / {{ sample.diagnostic_count }} / {{ sample.outside_count }}</dd><dt>{{ zh?'取样状态':'Sampling state' }}</dt><dd>{{ sample.valid?(zh?'有效':'Valid'):measurementReason(String(sample.reason),zh) }}</dd></dl>
    <div class="window-table"><table>
      <thead><tr><th>{{ zh?'窗口':'Window' }}</th><th>{{ zh?'目标点数':'Target count' }}</th><th>{{ zh?'局部厚度':'Local thickness' }}</th><th>{{ zh?'状态 / 原因':'State / reason' }}</th><th>{{ zh?'A / B 支持点':'A / B support' }}</th><th>{{ zh?'失败原始行号':'Failed source index' }}</th><th v-if="bilateral">{{ zh?'双侧支持检查':'Bilateral support checks' }}</th></tr></thead>
      <tbody><tr v-for="window in windows" :key="String(window.window_id)">
        <th>{{ window.window_id }}</th><td>{{ window.target_count }}</td><td :title="window.valid?raw(window.diagnostic_median):undefined">{{ window.valid?number(window.diagnostic_median):'-' }} {{ unit }}</td>
        <td>{{ separated&&population==='core'&&window.target_count===0?(zh?'不参与核心统计':'Not part of core'):window.valid?(zh?'几何有效':'Geometry valid'):measurementReason(String(window.reason),zh) }}</td>
        <td>{{ object(window.side_a).point_count??'-' }} / {{ object(window.side_b).point_count??'-' }}</td><td>{{ window.first_failed_source_index??'-' }}</td>
        <td v-if="bilateral" class="anchor-checks">
          <template v-for="side in ['a','b']" :key="side"><div>{{ side.toUpperCase() }}: {{ anchorState(window,side) }}</div><div v-if="failure(window,side)">{{ zh?'原始行号 / V':'Source index / V' }}: {{ failure(window,side)?.source_index }} / {{ number(failure(window,side)?.v) }}</div></template>
          <div>{{ zh?'横向越界点':'Outside anchor interval' }}: {{ object(window.checks).outside_count }}</div>
        </td>
      </tr></tbody>
    </table></div>
  </section>
</template>
<script setup lang="ts">
import {computed,ref,watch} from 'vue'
import UiSelect from '@/shared/ui/components/Select.vue'
import type {MeasurementDisplay} from './measurement-display'
import {measurementReason,thicknessStatisticLabel} from './measurement-labels'
import {object} from './preview-data'
import {formatDisplayField} from '../preview/value-display'
const props=defineProps<{item?:MeasurementDisplay;zh:boolean;unit:string;precision:number|'raw'}>()
const detail=computed(()=>object(props.item?.diagnostic))
const population=ref('core')
const separated=computed(()=>detail.value.local_sampling!==null&&detail.value.local_sampling!==undefined)
const sample=computed(()=>object(detail.value.local_sampling))
const displayed=computed(()=>population.value==='local'&&separated.value?sample.value:detail.value)
const windows=computed(()=>Array.isArray(displayed.value.windows)?displayed.value.windows.map(object):[])
watch(()=>props.item,()=>{population.value='core'})
const bilateral=computed(()=>props.item?object(props.item.method.parameters).kind==='bilateral-thickness':false)
function failure(window:Record<string,unknown>,side:string){const value=object(window.checks)[`failure_${side}`];return value===null||value===undefined?null:object(value)}
function anchorState(window:Record<string,unknown>,side:string){
  const q=object(window.checks),c=object(q[`side_${side}`]),keys=['covered','extended','invalid_target','invalid_reference','outside_support','support_quality_failed','extension_limit_exceeded'],total=keys.reduce((sum,key)=>sum+Number(c[key]??0),0)
  if(!total)return props.zh?'未查询':'Not queried'
  const failed=total-Number(c.covered)-Number(c.extended)
  return props.zh?`${total} 点，${failed} 失败`:`${total} points, ${failed} failed`
}
function raw(value:unknown){return typeof value==='number'&&Number.isFinite(value)?String(value):undefined}
function number(value:unknown){
  const original=raw(value)
  if(original===undefined)return '-'
  if(props.precision==='raw')return original
  const formatted=formatDisplayField({label:'',value,format:'number',precision:props.precision,states:{}})
  return value!==0&&Number(formatted)===0?original:formatted
}
</script>
<style scoped>
.thickness-evidence{min-width:0;margin:8px 0;font-size:12px}dl{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:6px}dd{margin:0;overflow-wrap:anywhere}.window-table{overflow:auto}table{border-collapse:collapse;width:100%;min-width:620px}th,td{text-align:left;vertical-align:top;border-bottom:1px solid var(--am-border);padding:6px;overflow-wrap:anywhere}td:nth-child(3),td:nth-child(5){white-space:nowrap}
</style>
