<template>
  <section v-if="rows.length" class="mvs-advanced">
    <h3>{{ live ? '在线调节' : '相机控制' }} <small>{{ live ? '按新帧回读，部分参数会短暂停流' : '未指定的参数保持原值' }}</small></h3>
    <div class="mvs-grid">
      <label v-for="row in rows" :key="row.key">
        {{ row.label }}
        <select v-if="row.options" class="mvs-rate" :aria-label="row.label"
          :value="String(p[row.key] ?? row.fallback ?? '')" @change="choose(row,$event)">
          <option v-for="[value,label] in row.options" :key="value" :value="value"
            :disabled="locked(row,value)">{{ label }}</option>
        </select>
        <input v-else type="number" :aria-label="row.label" :value="p[row.key]"
          :min="limit(row.key).min ?? (row.key.startsWith('auto_gain') ? undefined : 0)"
          :max="limit(row.key).max" :step="limit(row.key).step"
          :disabled="limit(row.key).disabled && p[row.key]===undefined"
          :placeholder="String(limit(row.key).current ?? '保持原值')" @input="number(row.key,$event)" />
        <small v-if="limit(row.key).hint">{{ limit(row.key).hint }}</small>
      </label>
    </div>
    <p v-if="hardware">外部边沿布防后才可送入信号。单拍每次只送一个脉冲，未收到完整帧会超时。调试参数在帧间更新。</p>
    <p v-if="p.strobe_enabled">输出与曝光同步。时长 0 表示跟随曝光，实际语义以设备为准。请核对输出线、电平、频闪负载和独立保护。</p>
    <p v-if="once">单次自动由设备运行，可能需要多帧才能完成，采集节点不会补拍。</p>
  </section>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import type { Params } from './camera'
import { automatic } from './camera'
import { limits, type Features } from './limits'

const props = defineProps<{kind:string;p:Params;features:Features;live?:boolean}>()
const emit = defineEmits<{set:[string,unknown]}>()
type Option = [string,string]
type Row = {key:string;label:string;options?:Option[];fallback?:string;toggle?:boolean}
const toggles: Option[] = [['','保持原值'],['true','开启'],['false','关闭']]
const modes: Option[] = [['keep','保持原值'],['manual','手动'],['once','单次自动'],['continuous','连续自动']]
const lines: Option[] = Array.from({length:8},(_,i)=>['Line'+i,'Line'+i])
const limit=(key:string)=>limits(props.features,props.p,key)
const hardware=computed(()=>props.p.trigger_source==='hardware')
const once=computed(()=>[props.p.exposure_mode,props.p.gain_mode,props.p.white_balance_mode].includes('once'))
const rows=computed(()=>{
  const {kind,p,live}=props
  const shot=kind==='capture-frame'
  const common=live || shot || kind==='preview-stream'
  const rows:Row[]=[]
  const add=(key:string,label:string,options?:Option[],fallback?:string)=>rows.push({key,label,options,fallback,toggle:options===toggles})
  if(!live && (common || kind==='set-trigger')){
    const sources:Option[]=[['software','软件触发'],['hardware','外部硬件触发']]
    if(shot) sources.unshift(['inherit','继承会话（独立时软件触发）'])
    add('trigger_source','触发源',sources,shot?'inherit':'software')
    if(hardware.value){
      add('trigger_line','触发输入线',[['','选择输入线'],...lines])
      add('trigger_activation','触发边沿',[['RisingEdge','上升沿'],['FallingEdge','下降沿']],'RisingEdge')
      add('line_debouncer_us','输入去抖 (μs)')
    }
  }
  if(common || kind==='set-exposure-gain'){
    for(const [key,label,unit] of [['exposure','曝光','μs'],['gain','增益','dB']] as const){
      if(live) add(key+'_mode',label+'模式',modes,'keep')
      if(automatic(p[key+'_mode'])){
        const suffix=key==='exposure'?'_us':'_db'
        add('auto_'+key+'_min'+suffix,'自动'+label+'下限 ('+unit+')')
        add('auto_'+key+'_max'+suffix,'自动'+label+'上限 ('+unit+')')
      }
    }
  }
  if(common || kind==='set-white-balance'){
    add('white_balance_mode','白平衡模式',modes,'keep')
    if(p.white_balance_mode==='manual'){
      add('balance_red','红通道比值')
      add('balance_green','绿通道比值')
      add('balance_blue','蓝通道比值')
    }
  }
  if(common || kind==='set-image-quality'){
    add('gamma_enabled','Gamma 开关',toggles)
    if(p.gamma_enabled!==false){
      add('gamma_selector','Gamma 曲线',[['','保持原值'],['User','自定义'],['sRGB','sRGB']])
      if(p.gamma_selector!=='sRGB') add('gamma','Gamma 值')
    }
    add('black_level_enabled','黑电平开关',toggles)
    if(p.black_level_enabled!==false) add('black_level','黑电平值')
  }
  if(common || kind==='set-strobe'){
    if(!live) {
      add('strobe_line','频闪输出线',[['','选择输出线'],...lines])
      add('strobe_enabled','曝光同步频闪',toggles)
    }
    if(p.strobe_enabled){
      if(!live) add('strobe_invert','反转输出电平',toggles)
      add('strobe_duration_us','频闪时长 (μs)')
      add('strobe_delay_us','频闪延迟 (μs)')
      add('strobe_pre_delay_us','频闪预延迟 (μs)')
    }
  }
  return rows
})
function locked(row:Row,value:string) {
  if(!value || value==='keep' || value==='inherit') return false
  const f=limit(row.key)
  if(row.options===modes) {
    const name=({exposure_mode:'ExposureAuto',gain_mode:'GainAuto',white_balance_mode:'BalanceWhiteAuto'} as Record<string,string>)[row.key]!
    const mode=props.features[name]
    if(value==='manual') {
      if (row.key==='white_balance_mode') return props.features.BalanceRatio?.access==='unsupported'
      const key = row.key==='exposure_mode'?'exposure_us':'gain_db'
      return limits(props.features,{...props.p,[row.key]:'manual'},key).disabled
    }
    return !!mode && (mode.access!=='rw' || !mode.options?.includes(value==='once'?'Once':'Continuous'))
  }
  if(row.key==='trigger_source') return value==='hardware' && props.features.TriggerSource?.access==='unsupported'
  if(row.key==='trigger_line' && props.features.TriggerSource?.options?.length && !props.features.TriggerSource.options.includes(value)) return true
  if (row.key==='strobe_enabled' && !props.p.strobe_line) return false
  return f.disabled || (!!f.options?.length && !f.options.includes(value))
}
function choose(row:Row,event:Event){
  const value=(event.target as HTMLSelectElement).value
  emit('set',row.key,row.toggle && value!=='' ? value==='true' : value)
}
function number(name:string,event:Event){
  const input=event.target as HTMLInputElement
  emit('set',name,input.value==='' && !input.validity.badInput ? undefined : input.valueAsNumber)
}
</script>
