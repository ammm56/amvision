<template>
  <div class="mvs-live">
    <RoiPicker v-if="full && roiWritable" :frame="current" :src="src" live @apply="applyRect" />
    <img v-else :src="src" alt="海康连续预览" />
    <div class="mvs-readback">
      <strong>{{ frame.pixel_format }} → {{ frame.output_format }}</strong>
      <span>曝光 {{ settings.ExposureTime ?? '—' }} μs　增益 {{ settings.Gain ?? '—' }} dB</span>
      <span>X {{ settings.OffsetX ?? '—' }}　Y {{ settings.OffsetY ?? '—' }}</span>
      <span>触发 {{ settings.TriggerSource ?? '—' }} {{ settings.TriggerActivation ?? '' }} · 自动曝光 {{ settings.ExposureAuto ?? '—' }} · 自动增益 {{ settings.GainAuto ?? '—' }}</span>
      <span v-if="settings.BalanceWhiteAuto!=null">白平衡 {{ settings.BalanceWhiteAuto }} · {{ settings.BalanceRatioSelector }} {{ settings.BalanceRatio }}</span>
      <span v-if="settings.BalanceRatioRed!=null || settings.BalanceRatioGreen!=null || settings.BalanceRatioBlue!=null">红 {{ settings.BalanceRatioRed ?? '—' }} · 绿 {{ settings.BalanceRatioGreen ?? '—' }} · 蓝 {{ settings.BalanceRatioBlue ?? '—' }}</span>
      <span v-if="settings.Gamma!=null || settings.BlackLevel!=null || settings.GammaEnable!=null || settings.BlackLevelEnable!=null">
        Gamma {{ settings.GammaEnable===false ? '关闭' : settings.GammaSelector==='sRGB' ? 'sRGB' : settings.Gamma ?? '—' }}
        · 黑电平 {{ settings.BlackLevelEnable===false ? '关闭' : settings.BlackLevel ?? '—' }}
      </span>
      <span v-if="settings.StrobeEnable===true">频闪 {{ settings.LineSelector }} · {{ settings.StrobeLineDuration ?? '—' }} μs · 延迟 {{ settings.StrobeLineDelay ?? '—' }} μs · 预延迟 {{ settings.StrobeLinePreDelay ?? '—' }} μs</span>
    </div>
    <div class="mvs-tools">
      <button type="button" :disabled="!roiWritable || full" @click="requestFull">切换全幅并框选</button>
      <button type="button" v-if="canKeep" :disabled="!applied" @click="emit('keep',draft)">停止并带入草稿</button>
      <small role="status">{{ status }}</small>
    </div>
    <p v-if="error" class="mvs-warning" role="alert">{{ error }}</p>
    <div class="mvs-grid">
      <label v-for="field in manual" :key="field.key">
        {{ field.label }}
        <input type="number" :aria-label="field.label" :value="values[field.key] ?? settings[field.feature]"
          v-bind="bounds(field.key)" @input="adjust(field.key,$event)" />
        <input v-if="limit(field.key).min != null && limit(field.key).max != null" type="range"
          :aria-label="field.label+'滑块'" :value="values[field.key] ?? settings[field.feature]"
          v-bind="bounds(field.key)" @input="adjust(field.key,$event)" />
        <small>{{ limit(field.key).hint || '未提供范围' }}</small>
        <button type="button" v-if="canFixAuto(field.feature)" @click="fixAuto(field.key,field.feature)">
          切换手动并沿用回读值
        </button>
      </label>
      <label>相机采集格式
        <select class="mvs-rate" :value="values.pixel_format ?? settings.PixelFormat"
          :disabled="limit('pixel_format').disabled || !formats.length" @change="choose('pixel_format',$event)">
          <option v-for="fmt in formats" :key="fmt" :value="fmt">{{ fmt }}</option>
        </select>
      </label>
      <label>输出格式
        <select class="mvs-rate" :value="values.output_format ?? initial.output_format ?? 'auto'" @change="choose('output_format',$event)">
          <option v-for="fmt in outputFormats" :key="fmt.value" :value="fmt.value">{{ fmt.label }}</option>
        </select>
      </label>
    </div>
    <details>
      <summary>自动控制、白平衡、Gamma 和频闪</summary>
      <AdvancedSettings live :kind="kind" :p="working" :features="features" @set="updateValue" />
    </details>
    <details>
      <summary>精确设置 ROI · {{ frame.width }} × {{ frame.height }}</summary>
      <div class="mvs-grid">
        <label v-for="(label, name) in fields" :key="name">{{ label }}
          <input type="number" v-model.number="window[name]" v-bind="bounds(name)" :disabled="!roiWritable" />
          <small>{{ limit(name).hint }}</small>
        </label>
      </div>
      <button type="button" :disabled="!!windowError || !roiWritable" @click="applyRect(window)">应用窗口</button>
      <small v-if="windowError">{{ windowError }}</small>
    </details>
    <p>调节曝光或增益会关闭对应自动模式。窗口和采集格式变化时相机可能短暂停流。预览为缩放后的 JPEG。</p>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import type { Params } from './camera'
import type { Host } from 'amvar-node-sdk/workbench'
import { autoFields, whiteFields, qualityFields, timingFields, change, outputFormats, pixelFormats, rectangle } from './camera'
import AdvancedSettings from './AdvancedSettings.vue'
import { limits, limitIssue, names, type FullFrame, type WindowRect } from './limits'
import RoiPicker from './RoiPicker.vue'

const props = defineProps<{ frame: Params; src: string; host: Host; run: {runId:string; state:string}; initial: Params; kind: string; interval: number }>()
const emit = defineEmits<{keep: [Params]}>()
const current = computed(() => props.frame as unknown as FullFrame)
const settings = computed(() => current.value.settings)
const features = computed(() => current.value.features)
const manual = [
  {key:'exposure_us',feature:'ExposureTime',label:'实时曝光 (μs)'},
  {key:'gain_db',feature:'Gain',label:'实时增益 (dB)'},
]
const fields = {width:'宽度',height:'高度',offset_x:'水平偏移',offset_y:'垂直偏移'}
const values = ref<Params>({})
const window = ref<WindowRect>({width:0,height:0,offset_x:0,offset_y:0})
watch(() => [settings.value.Width,settings.value.Height,settings.value.OffsetX,settings.value.OffsetY].join(','), () => {
  const s = settings.value
  window.value = {width:Number(s.Width),height:Number(s.Height),offset_x:Number(s.OffsetX ?? 0),offset_y:Number(s.OffsetY ?? 0)}
}, {immediate:true})
const limit = (key:string) => limits(features.value, {...working.value,...window.value}, key)
function canFixAuto(name:string) {
  const auto = features.value[name === 'ExposureTime' ? 'ExposureAuto' : 'GainAuto']
  return features.value[name]?.access === 'ro' && typeof settings.value[name] === 'number' &&
    auto?.access === 'rw' && auto.value !== 'Off' && auto.options?.includes('Off')
}
const working = computed(()=>{
  const next = {...props.initial}
  for (const [name,value] of Object.entries(values.value)) change(next,name,value)
  return next
})
function updateValue(name:string,value:unknown) {
  change(values.value,name,value)
  if (name==='exposure_mode' && value==='manual') values.value.exposure_us = settings.value.ExposureTime
  if (name==='gain_mode' && value==='manual') values.value.gain_db = settings.value.Gain
  send()
}
function manualValue(key:string,value:unknown) {
  const mode=key==='exposure_us'?'exposure_mode':'gain_mode'
  if (['once','continuous','keep'].includes(String(working.value[mode]))) change(values.value,mode,'manual')
  values.value[key]=value
  send()
}
function fixAuto(key:string, name:string) {
  manualValue(key, settings.value[name])
}
function bounds(key:string) {
  const {min,max,step,disabled} = limit(key)
  return {min,max,step,disabled:disabled || !features.value[names[key]!]}
}
const formats = computed(() => pixelFormats.filter(fmt=>limit('pixel_format').options?.includes(fmt)))
const roiWritable = computed(() => rectangle.every(k => !bounds(k).disabled))
const full = computed(() => current.value.width === limit('width').max && current.value.height === limit('height').max
  && settings.value.OffsetX === limit('offset_x').min && settings.value.OffsetY === limit('offset_y').min)
const windowError = computed(() => Object.values(window.value).every(Number.isInteger)
  ? limitIssue(features.value,window.value) : '请填写完整的整数窗口。')

// 完整的临时覆盖独立于工作流草稿。版本号在编辑时递增，迟到的响应不能覆盖新状态。
const revision = ref(Number(props.frame.revision ?? 0))
const requestError = ref('')
const error = computed(() => requestError.value || (Number(props.frame.revision) === revision.value ? String(props.frame.parameter_error || '') : ''))
const applied = computed(() => !error.value && revision.value > 0 && revision.value === Number(props.frame.applied_revision))
const status = computed(() => error.value ? '未应用，请检查参数' : applied.value ? '已回读，画面已更新' :
  revision.value ? '等待新帧确认…' : '调整后实时预览')
let timer: ReturnType<typeof setTimeout> | undefined
let closed = false
onBeforeUnmount(() => { closed = true; clearTimeout(timer) })
function send() {
  clearTimeout(timer)
  const version = ++revision.value
  requestError.value = Object.values(values.value).some(v => typeof v === 'number' && !Number.isFinite(v))
    ? '请输入有效数值。' : limitIssue(features.value, working.value)
  if (values.value.white_balance_mode==='manual' && !whiteFields.slice(1).some(key=>working.value[key]!==undefined)) requestError.value='请输入至少一个通道比值。'
  if (Object.keys(values.value).length>16) requestError.value='在线快照最多 16 项，请先带入草稿再继续调节。'
  if (requestError.value) return
  const {runId} = props.run
  if (!runId) { requestError.value='预览会话已失效。'; return }
  const snapshot = {...values.value}
  timer = setTimeout(async () => {
    if (closed || props.run.state !== 'running') return
    try {
      const result = await props.host.action('preview.control',{runId,revision:version,parameters:snapshot})
      if(result.status !== 'accepted') throw new Error('未确认本次调节，请检查预览状态。')
    } catch (e) {
      if (!closed && revision.value === version && Number(props.frame.revision) < version) requestError.value=String(e)
    }
  }, 150)
}
watch(() => props.interval, ms => {
  values.value.interval_ms = ms
  send()
})
function adjust(key:string, event:Event) {
  manualValue(key,(event.target as HTMLInputElement).valueAsNumber)
}
function choose(key:string, event:Event) {
  values.value[key] = (event.target as HTMLSelectElement).value
  send()
}
function requestFull() {
  change(values.value,'roi_mode','full')
  send()
}
function applyRect(rect:WindowRect) {
  Object.assign(values.value,{roi_mode:'rect', ...rect})
  send()
}
const draft = computed(() => {
  const allowed: string[] = props.kind === 'set-roi' ? ['roi_mode', ...rectangle] :
    props.kind === 'set-exposure-gain' ? ['exposure_mode','gain_mode','exposure_us','gain_db',...autoFields] :
    props.kind === 'set-white-balance' ? whiteFields :
    props.kind === 'set-image-quality' ? qualityFields :
    props.kind === 'set-strobe' ? timingFields :
    ['capture-frame','preview-stream'].includes(props.kind) ? Object.keys(values.value) : []
  const result: Params = {}
  for (const key of allowed) {
    if (key === 'interval_ms' && props.kind !== 'preview-stream') continue
    if (values.value[key] === undefined) continue
    if (key === 'exposure_us') result.exposure_mode = 'manual'
    if (key === 'gain_db') result.gain_mode = 'manual'
    result[key] = values.value[key]
  }
  return result
})
const canKeep = computed(() => Object.keys(draft.value).length > 0)
</script>
