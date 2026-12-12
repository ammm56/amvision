<template>
  <div class="surface-result">
    <p v-if="report.reason" role="status">{{report.reason}}</p>
    <template v-else-if="report.kind==='sampled-flatness'">
      <strong>F = {{lengthText(zone.value)}} {{report.unit}}</strong>
      <span>{{label('求解误差界','Solver gap')}}: {{gapText}} {{report.unit}}</span>
      <span>{{label('入选点 / 代表格','Selected points / cells')}}: {{stats.selected}} / {{stats.cells}}</span>
    </template>
    <template v-else-if="report.kind==='terminal-coplanarity'">
      <strong>y = {{lengthText(stats.value)}} {{report.unit}}</strong>
      <span>{{label('最大间隙 / 接触位置','Maximum clearance / contact')}}: {{stats.maximum}} / {{stats.contact}}</span>
      <WorkflowPreviewTable :rows="rows" :columns="terminalColumns" :max-rows="0"/>
    </template>
    <template v-else>
      <figure v-for="band in profiles" :key="band.id">
        <figcaption>{{band.id}} · {{label('截面高差','Section range')}}: {{lengthText(band.span)}} {{report.unit}}</figcaption>
        <svg viewBox="0 0 300 65" role="img" :aria-label="band.id">
          <polyline v-for="(s,i) in band.segments" :key="i" :points="s" fill="none" stroke="currentColor" vector-effect="non-scaling-stroke"/>
          <circle v-for="(p,i) in band.single" :key="'p'+i" :cx="p[0]" :cy="p[1]" r="1.5" fill="currentColor"/>
        </svg>
      </figure>
    </template>
  </div>
</template>
<script setup lang="ts">
import {computed} from 'vue'
import {useI18n} from 'vue-i18n'
import WorkflowPreviewTable from '@/workflows/workflow-editor/components/WorkflowPreviewTable.vue'
import {formatMeasurement} from '@/shared/ui/image-viewer/result-format'
import {object} from './form'
const props=defineProps<{value:unknown}>()
const {locale}=useI18n(),label=(c:string,e:string)=>locale.value==='zh-CN'?c:e
const report=computed(()=>object(props.value)),stats=computed(()=>object(report.value.statistics)),zone=computed(()=>object(stats.value.zone))
const rows=computed(()=>Array.isArray(stats.value.rows)?stats.value.rows.map(object):[])
const lengthText=(v:unknown)=>formatMeasurement(v,report.value.unit)
const gapText=computed(()=>report.value.unit==='mm'&&typeof zone.value.gap==='number'&&zone.value.gap>0&&zone.value.gap<0.001?'< 0.001':lengthText(zone.value.gap))
const terminalColumns=computed(()=>[{key:'id',label:label('位置','Site')},{key:'clearance',label:'δ / '+String(report.value.unit),unit:String(report.value.unit)}])
const profiles=computed(()=>(Array.isArray(report.value.rows)?report.value.rows:[]).map(object).map(r=>{
  const x=Array.isArray(r.distances)?r.distances:[],z=Array.isArray(r.heights)?r.heights:[]
  let low=Infinity,high=-Infinity
  for(const v of z)if(Number.isFinite(v)){low=Math.min(low,v);high=Math.max(high,v)}
  const single:number[][]=[],segments:string[]=[],points:number[][]=[]
  function flush(){if(points.length===1)single.push(points[0]!);else if(points.length)segments.push(points.map(p=>p.join(',')).join(' '));points.length=0}
  for(let i=0;i<x.length;i++){
    if(!Number.isFinite(z[i])||!Number.isFinite(x[i])){flush();continue}
    points.push([3+294*(x[i]-x[0])/(x.at(-1)-x[0]||1),61-57*(z[i]-low)/(high-low||1)])
  }
  flush();return {id:String(r.id),span:r.span,segments,single}
}))
</script>
<style scoped>
.surface-result{display:grid;align-content:start;gap:6px;min-height:0;overflow:auto;padding:8px;font-size:13px}.surface-result figure{margin:0}.surface-result svg{width:100%;height:60px;color:var(--am-text)}
</style>
