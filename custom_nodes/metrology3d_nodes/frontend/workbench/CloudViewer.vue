<template><div ref="slot" class="cloud-viewer" /></template>
<script setup lang="ts">
import { inject, onBeforeUnmount, onMounted, onUpdated, ref } from 'vue'
import type { CloudPanel } from '../../../../amvar_node_sdk/workbench'
import { viewerKey } from './viewer'
defineOptions({inheritAttrs:false})
const view=inject(viewerKey)!
const slot=ref<HTMLElement>()
const props=defineProps<{payload:object;comparePayload?:object;presentation?:string;editRois?:object[];selectedRoiId?:string;allowPick?:boolean;pickActive?:boolean;candidate?:number[];editArc?:object;hiddenRoiIds?:ReadonlySet<string>;roiScope?:string}>()
const emit=defineEmits(['roi-change','candidate','feature-selection','arc-change'])
const idFor=(payload?:object)=>view.displays().find(d=>d.payload===payload)?.id
let panel:CloudPanel|undefined,id:string|undefined
function refresh(){
  const displayId=idFor(props.payload)
  if(!displayId||!slot.value||!view.host.mountCloudPreview){panel?.dispose();panel=undefined;return}
  if(!panel||id!==displayId){
    panel?.dispose()
    id=displayId
    panel=view.host.mountCloudPreview(slot.value,id,(name,data)=>{
      if(id===displayId)emit(name,data&&name!=='roi-change'?{...data,payload:props.payload}:data)
    })
  }
  const {payload,comparePayload,hiddenRoiIds,...options}=props
  panel.update({...options,hiddenRoiIds:[...hiddenRoiIds??[]],compareId:idFor(comparePayload)})
}
onMounted(refresh)
onUpdated(refresh)
onBeforeUnmount(()=>{id=undefined;panel?.dispose()})
</script>
<style scoped>.cloud-viewer{height:100%;min-width:0;min-height:0;display:grid}</style>
