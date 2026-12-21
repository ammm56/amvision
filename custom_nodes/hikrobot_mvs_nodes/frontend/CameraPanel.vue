<template>
  <div class="mvs-panel" @mousedown.stop @click.stop>
    <div class="mvs-context">
      <div><strong>{{ title }}</strong>
        <small>{{ device?.serial_number ?? (owner ? '未选择相机' : '设备由会话确定') }} · {{ snapshot.nodeId }}</small>
      </div>
    </div>
    <form v-if="configurable" ref="form" @submit.prevent="apply">
      <fieldset :disabled="running || snapshot.readonly || busy">
          <section v-if="owner || shot || key === 'enumerate'">
            <h3>设备与连接</h3>
            <div class="mvs-grid">
              <label v-if="shot">设备模式
                <Select :model-value="session ? 'session' : 'standalone'" :options="modes" @update:model-value="set('device_mode',$event)" />
              </label>
              <label v-if="owner || key === 'enumerate'">接口
                <Select :model-value="String(p.transport ?? 'all')" :options="transports" @update:model-value="set('transport',$event)" />
              </label>
              <template v-if="owner">
                <label>相机序列号
                  <input :value="p.serial_number" required maxlength="128" pattern="\S+" placeholder="保留前导零" @input="text('serial_number',$event)" />
                </label>
                <label v-if="!stream">连接方式
                  <Select :model-value="String(p.connection_scope ?? 'run')" :options="connections" @update:model-value="set('connection_scope',$event)" />
                </label>
                <label v-if="!stream && p.connection_scope === 'runtime'">连接时机
                  <Select :model-value="p.preconnect_on_start ? 'startup' : 'lazy'" :options="connectionTiming"
                    @update:model-value="set('preconnect_on_start', $event === 'startup' ? true : undefined)" />
                </label>
                <label>限定型号（可选）
                  <input :value="p.expected_model" maxlength="128" placeholder="不限定" @input="text('expected_model',$event)" />
                </label>
              </template>
            </div>
            <p v-if="session">设备与连接方式继承自上游会话。曝光、增益和窗口只覆盖本拍，结束后恢复。</p>
            <p v-else-if="owner && !stream">
              {{ p.connection_scope === 'runtime'
                ? (p.preconnect_on_start
                  ? '正式实例启动时独占相机，同一序列号只连接一次，不触发拍摄。'
                  : '正式实例首次使用时独占相机。') + '关闭节点只归还会话。预览与调试使用短连接，请先在运行实例诊断页释放设备。'
                : '本次会话或独立拍摄结束后释放相机。' }}
            </p>
            <p v-if="device?.serial_number==='SET_CAMERA_SN'" class="mvs-warning" role="alert">请替换序列号占位值。</p>
          </section>
          <section v-if="stream">
            <label><input type="checkbox" :checked="!!p.interactive" @change="set('interactive',($event.target as HTMLInputElement).checked)" />交互预览</label>
            <h3>原图预览 <small>仅在工作台中运行</small></h3>
            <p>交互预览持续至停止、订阅断开或到达时限。取景中可切换全幅、框选窗口和调节曝光。</p>
            <div class="mvs-grid">
              <label v-if="p.trigger_source!=='hardware' || p.interactive">{{ p.trigger_source==='hardware' ? '交互显示间隔' : '取图间隔' }} (ms)<input type="number" min="100" max="1000" step="1" :value="p.interval_ms ?? 200" @input="number('interval_ms',$event)" /></label>
              <label>最多帧数<input type="number" min="1" max="200" step="1" :value="p.frame_limit ?? 100" @input="number('frame_limit',$event)" /></label>
              <label>单帧超时 (ms)<input type="number" min="1" max="30000" step="1" :value="p.frame_timeout_ms ?? 2000" @input="number('frame_timeout_ms',$event)" /></label>
            </div>
          </section>
          <section v-if="shot">
            <h3>单拍采集 <small>FrameStart · 每次一帧</small></h3>
            <div class="mvs-grid">
              <label>拍摄步骤<input :value="p.shot_key" maxlength="128" placeholder="例如 front" @input="text('shot_key',$event)" /></label>
              <label>光源放行<Select :model-value="String(p.ready_mode ?? 'none')" :options="conditions" @update:model-value="set('ready_mode',$event)" /></label>
              <label>稳定等待 (ms)<input type="number" min="0" max="25000" step="1" :value="p.settle_ms ?? 0" @input="number('settle_ms',$event)" /></label>
              <label>单帧超时 (ms)<input type="number" min="1" max="30000" step="1" :value="p.frame_timeout_ms ?? 2000" @input="number('frame_timeout_ms',$event)" /></label>
            </div>
            <p v-if="p.ready_mode==='confirmed'">ready 必须为 true，请求号和拍摄步骤必须与本拍一致。</p>
            <p v-else-if="p.ready_mode==='matched'">连接等待节点到 ready，只有 matched 为 true 时才开始采集。</p>
            <p v-if="Number(p.settle_ms ?? 0) + Number(p.frame_timeout_ms ?? 2000) > 30000" class="mvs-warning">节点总预算为 30 秒，实际等帧时间可能缩短。</p>
          </section>
          <AdvancedSettings v-if="shot || stream || key.startsWith('set-')" :kind="key" :p="p" :features="features" @set="set" />
          <section v-if="shot || stream || key==='set-exposure-gain'">
            <h3>曝光与增益</h3>
            <div class="mvs-grid">
              <template v-for="field in exposure" :key="field.name">
                <label>{{ field.title }}
                  <Select :model-value="manual(field) ? 'manual' : String(p[field.mode] ?? 'keep')" :options="manualModes(field.name)" :disabled="dynamic && field.name==='exposure_us'" @update:model-value="set(field.mode,$event)" />
                </label>
                <label>{{ field.unit }}
                  <input type="number" v-bind="bounds(field.name)" :disabled="limit(field.name).disabled || !manual(field) || dynamic && field.name==='exposure_us'"
                    :placeholder="dynamic && field.name==='exposure_us' ? '来自连线' : '保持设备值'"
                    :value="dynamic && field.name==='exposure_us' ? '' : p[field.name]" @input="number(field.name,$event)" />
                  <small v-if="limit(field.name).hint">{{ limit(field.name).hint }}</small>
                </label>
              </template>
            </div>
            <p>{{ dynamic ? '曝光时间由 exposure_input 连线提供，运行时覆盖固定值。' : '手动设置会关闭对应的自动控制。实际范围以相机回读为准。' }}</p>
          </section>
          <section v-if="shot || stream || key==='set-roi'">
            <h3>拍摄 ROI <small>传感器窗口 · px</small></h3>
            <div class="mvs-grid">
              <label>采集区域<Select :model-value="String(p.roi_mode ?? 'keep')" :options="windowModes" @update:model-value="set('roi_mode',$event)" /></label>
              <template v-if="p.roi_mode==='rect'">
                <span class="mvs-size">{{ p.width || '–' }} × {{ p.height || '–' }} px</span>
                <label v-for="(name,index) in rectangle" :key="name">{{ ['宽度','高度','水平偏移 X','垂直偏移 Y'][index] }}
                  <input type="number" v-bind="bounds(name)" :required="index<2" :value="p[name]"
                    :placeholder="index<2 ? '必填' : '设备最小值'" @input="number(name,$event)" />
                  <small v-if="limit(name).hint">{{ limit(name).hint }}</small>
                </label>
              </template>
            </div>
            <p v-if="lockedWindow">窗口尺寸或偏移当前不可写，请核对相机模式并重新读取。</p>
            <p>相机按当前像素格式和步进校验窗口。偏移留空时取设备最小值。</p>
          </section>
          <section v-if="shot || stream || key==='set-image-format'">
            <h3>图像格式</h3>
            <div class="mvs-grid">
              <label>相机采集格式<Select :model-value="String(p.pixel_format ?? '')" :options="formats" :disabled="lockedSelect('pixel_format')" @update:model-value="set('pixel_format',$event)" /><small>{{ limit('pixel_format').hint }}</small></label>
              <label v-if="shot || stream">输出格式<Select :model-value="String(p.output_format ?? 'auto')" :options="outputFormats" @update:model-value="set('output_format',$event)" /><small>灰度转彩色会复制通道。无 Alpha 时补 255，预览图不显示透明度。</small></label>
              <label v-for="(name,index) in key==='set-image-format' ? ['reverse_x','reverse_y'] : []" :key="name">{{ index?'垂直翻转':'水平翻转' }}
                <Select :model-value="String(p[name] ?? '')" :options="writableOptions(toggles,name)" :disabled="lockedSelect(name)" @update:model-value="toggle(name,$event)" />
                <small v-if="limit(name).hint">{{ limit(name).hint }}</small>
              </label>
            </div>
          </section>
          <section v-if="key==='set-trigger' || stream">
            <h3>采集时序</h3>
            <p>FrameStart 单帧触发，关闭触发缓存。{{ stream ? '外部信号决定硬触发节奏。' : '配置节点不发令。' }}</p>
            <div class="mvs-grid">
              <label>触发延迟 (μs)<input type="number" v-bind="bounds('trigger_delay_us')" :value="p.trigger_delay_us" placeholder="保持原值" @input="number('trigger_delay_us',$event)" /><small>{{ limit('trigger_delay_us').hint }}</small></label>
              <label>帧率限制<Select :model-value="String(p.frame_rate_enabled ?? (p.frame_rate_fps === undefined ? '' : true))" :options="writableOptions(toggles,'frame_rate_enabled')" :disabled="lockedSelect('frame_rate_enabled')" @update:model-value="toggle('frame_rate_enabled',$event)" /><small>{{ limit('frame_rate_enabled').hint }}</small></label>
              <label v-if="p.frame_rate_enabled || p.frame_rate_fps !== undefined">采集帧率 (fps)<input type="number" v-bind="bounds('frame_rate_fps')" :value="p.frame_rate_fps" placeholder="保持原值" @input="number('frame_rate_fps',$event)" /><small>{{ limit('frame_rate_fps').hint }}</small></label>
            </div>
          </section>
          <section v-if="query">
            <h3>查询参数 <small>不选字段时读取所选分组的全部参数</small></h3>
            <div class="mvs-choices">
              <button v-for="(name,g) in groupNames" :key="g" type="button" :aria-pressed="chosen('groups',g)" @click="selectGroup(g)">{{ name }}</button>
            </div>
            <div class="mvs-choices">
              <button v-for="name in available" :key="name" type="button" :aria-pressed="chosen('fields',name)" @click="pick('fields',name)">{{ name }}</button>
            </div>
            <button type="button" @click="set('groups',undefined); set('fields',undefined)">查询全部</button>
          </section>
        </fieldset>
        <p v-if="issue" class="mvs-warning" role="alert">{{ issue }}</p>
      </form>
    <div class="mvs-tools">
      <button v-if="configurable" type="button" :disabled="running || busy" @click="reset">还原</button>
      <button v-if="configurable" type="button" class="primary" :disabled="snapshot.readonly || running || busy || !!issue" @click="apply">应用参数</button>
      <button v-if="running" type="button" :disabled="busy" @click="stop()">停止预览</button>
      <button v-else-if="previewable" type="button" :disabled="busy || !!issue || snapshot.readonly" @click="start">复核并预览</button>
    </div>
    <p v-if="previewable">预览执行当前节点及所需上游。局部运行可能跳过下游关灯，须先核对现场联锁。</p>
    <p v-else>在工作台预览此节点可查看结果。</p>
    <p v-if="message" role="status">{{ message }}</p>
    <div v-if="stream && running && frame && src && snapshot.preview" class="mvs-shot">
      <label>显示间隔 (ms) <input type="number" min="100" max="1000" step="1" v-model.number="interval" /></label>
      <LiveControls :key="snapshot.preview.runId" :host="host" :frame="frame" :src="src" :run="snapshot.preview"
        :initial="p" :kind="key" :interval="interval" @keep="stop" />
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch, onBeforeUnmount } from 'vue'
import type { EditorSnapshot, Host } from 'amvar-node-sdk/workbench'
import type { Params, CameraGraph } from './camera'
import { anchors, cameraKey, cameraIssue, change, deviceOwner, editableParams, groups, rectangle, pixelFormats, outputFormats } from './camera'
import { limits, limitIssue, type Features } from './limits'
import AdvancedSettings from './AdvancedSettings.vue'
import LiveControls from './LiveControls.vue'
import Select from './Select.vue'
import './camera.css'

const props = defineProps<{ snapshot: EditorSnapshot; host: Host }>()
const key = cameraKey(props.snapshot.nodeType)
const configurable = !!anchors[key]
const previewable = !['diagnose', 'enumerate'].includes(key)
const form = ref<HTMLFormElement>()
const busy = ref(false)
const message = ref('')
const running = computed(() => ['accepted','running'].includes(props.snapshot.preview?.state ?? ''))
const original = ref(props.snapshot.parameters)
const expected = ref(props.snapshot.expected)
const p = ref(editableParams(original.value))
const interval = ref(Number(p.value.interval_ms ?? 200))
const node = computed(() => ({node_id:props.snapshot.nodeId,node_type_id:props.snapshot.nodeType,parameters:p.value}))
const graph = computed<CameraGraph>(() => {
  const edges = Object.entries(props.snapshot.upstream).flatMap(([port, sources]) =>
    sources.map(item => ({target_node_id:props.snapshot.nodeId, target_port:port,
      source_node_id:String(item.nodeId), source_port:String(item.outputPort)})))
  const upstream = Object.values(props.snapshot.upstream).flat().map(item => ({
    node_id:String(item.nodeId), node_type_id:String(item.nodeType), parameters:item.parameters as Params
  }))
  return {nodes:[node.value,...upstream],edges,template_inputs:[]}
})
const stream = key === 'preview-stream'
const shot = key==='capture-frame'
const query = key==='inspect-features' || key==='read-settings'
const session = computed(()=>shot && p.value.device_mode==='session')
const owner = computed(()=>deviceOwner(key,p.value))
const device = computed(()=>owner.value ? p.value : null)
const dynamic = computed(()=>!!props.snapshot.upstream.exposure_input?.length)
const frame = computed(()=>props.snapshot.preview?.frame as Params | undefined)
const src = computed(()=>String(props.snapshot.preview?.imageSrc ?? ''))
const features = computed<Features>(()=>frame.value?.features as Features ?? {})
function limit(name: string) { return limits(features.value, p.value, name) }
function bounds(name: string) {
  const { min,max,step,disabled } = limit(name)
  return { min,max,step,disabled }
}
function lockedSelect(name: string) { return limit(name).disabled && p.value[name] === undefined }
function writableOptions(items: {label:string;value:string}[], name: string) {
  return items.map(item => ({...item, disabled: limit(name).disabled && !['keep',''].includes(item.value)}))
}
const constraint = computed(() => limitIssue(features.value, p.value, dynamic.value))
const issue = computed(() => cameraIssue(graph.value,node.value,false) || constraint.value)
const label = ({'preview-stream':'实时预览','open-device':'打开相机','capture-frame':'触发并采集','set-trigger':'采集与触发','set-roi':'拍摄 ROI',
  'set-white-balance':'白平衡','set-strobe':'频闪输出','set-image-quality':'Gamma 和黑电平',
  'set-exposure-gain':'曝光与增益','set-image-format':'图像格式','read-settings':'读取参数','inspect-features':'查询能力',
  'diagnose':'环境诊断','enumerate':'枚举设备','close-device':'关闭相机'} as Record<string,string>)[key]
const title = '海康 MVS · '+label
const options = (values: Record<string,string>)=>Object.entries(values).map(([value,label])=>({value,label}))
const modes = options({standalone:'独立拍摄',session:'使用会话'})
const connections = options({run:'短连接',runtime:'常连接'})
const connectionTiming = options({lazy:'首次使用时连接',startup:'启动时预连接'})
const transports = options({all:'全部接口',gige:'GigE Vision',usb3:'USB3 Vision'})
const conditions = options({none:'无需放行',matched:'PLC 条件匹配',confirmed:'请求号与步骤确认'})
function manualModes(key:string){
  const auto=features.value[key==='exposure_us'?'ExposureAuto':'GainAuto']
  return options({keep:'保持当前值',manual:'手动设置',once:'单次自动',continuous:'连续自动'}).map(item=>({
    ...item, disabled:item.value==='keep'?false:item.value==='manual'?limits(features.value,{...p.value,[key==='exposure_us'?'exposure_mode':'gain_mode']:'manual'},key).disabled:
      !!auto && (auto.access!=='rw' || !auto.options?.includes(item.value==='once'?'Once':'Continuous'))
  }))
}
const windows = options({keep:'保持当前窗口',full:'全幅',rect:'矩形'})
const toggles = options({'':'保持当前值',true:'开启',false:'关闭'})
const pixels = [{label:'保持当前格式',value:''},...pixelFormats.map(value=>({label:value,value}))]
const lockedWindow = computed(() => rectangle.some(name => limit(name).disabled))
const windowModes = computed(() => windows.map(item => ({...item, disabled: lockedWindow.value && item.value !== 'keep'})))
const formats = computed(() => {
  const supported = limit('pixel_format').options
  return writableOptions(pixels.filter(item => !item.value || !supported || supported.includes(item.value)), 'pixel_format')
})
const exposure = [{title:'曝光控制',mode:'exposure_mode',name:'exposure_us',unit:'曝光时间 (μs)'},{title:'增益控制',mode:'gain_mode',name:'gain_db',unit:'增益 (dB)'}]
const groupNames = {exposure:'曝光与增益',roi:'窗口',format:'格式',trigger:'采集与触发',io:'数字 IO',quality:'Gamma 和黑电平',white_balance:'白平衡'}
const available = computed(()=>Object.keys(groups).filter(g=>!p.value.groups || chosen('groups',g)).flatMap(g=>groups[g]!))
function manual(field:typeof exposure[number]) { return p.value[field.mode]==='manual' || p.value[field.name]!==undefined || dynamic.value && field.name==='exposure_us' }
function set(name:string,value:unknown) { message.value='';change(p.value,name,value) }
function text(name:string,event:Event) { set(name,(event.target as HTMLInputElement).value) }
function number(name:string,event:Event) {
  const input=event.target as HTMLInputElement
  set(name,input.validity.badInput ? NaN : input.value==='' ? undefined : input.valueAsNumber)
}
function toggle(name:string,value:unknown) { set(name,value==='' ? undefined : value==='true') }
function chosen(name:string,key:string) { const a=p.value[name];return Array.isArray(a) && a.includes(key) }
function pick(name:string,key:string) {
  const values=new Set(Array.isArray(p.value[name]) ? p.value[name] as string[] : [])
  if (values.has(key)) values.delete(key)
  else values.add(key)
  set(name,values.size ? [...values] : undefined)
}
function selectGroup(g:string) {
  pick('groups',g)
  const fields=available.value.filter(k=>chosen('fields',k))
  set('fields',fields.length ? fields : undefined)
}
function reset() {
  original.value=props.snapshot.parameters
  expected.value=props.snapshot.expected
  p.value=editableParams(original.value)
  message.value=''
}
watch(() => props.snapshot.expected, () => {
  if (!patch()) reset()
  else message.value='节点已更改，点击还原可读取最新参数。'
})
function patch() {
  const set = Object.fromEntries(Object.entries(p.value).filter(([k,v]) => JSON.stringify(original.value[k]) !== JSON.stringify(v)))
  const unset = Object.keys(original.value).filter(k => !(k in p.value))
  return Object.keys(set).length || unset.length ? {set,unset} : undefined
}
async function apply() {
  if (issue.value || running.value || busy.value || !form.value?.reportValidity()) return
  const update=patch()
  if (!update) { message.value='参数未更改。'; return }
  busy.value=true
  try {
    const result=await props.host.commit(expected.value,update)
    if (result.status==='applied' || result.status==='unchanged') {
      expected.value=result.expected
      original.value=JSON.parse(JSON.stringify(p.value))
      message.value='参数已写入工作流草稿。'
    } else message.value=result.status==='invalid'?result.message:'节点已更改或只读，请还原后核对。'
  } catch { message.value='参数提交失败，请核对工作流草稿。' }
  finally { busy.value=false }
}
async function start() {
  if (busy.value || issue.value || running.value || (form.value && !form.value.reportValidity())) return
  busy.value=true
  interval.value=Number(p.value.interval_ms ?? 200)
  try {
    const result=await props.host.action('preview.start',{expected:expected.value,...patch()})
    message.value=result.status==='accepted'?'已提交预览，请查看工作台运行状态。':result.status==='unknown'?'提交状态未确认，请先核对运行状态。':'预览未启动，请核对复核结果与参数。'
  } catch { message.value='预览状态未确认，请先核对运行状态。' }
  finally { busy.value=false }
}
async function stop(values?: Params) {
  const runId = props.snapshot.preview?.runId
  if (!runId || busy.value) return
  busy.value=true
  try {
    const result=await props.host.action('preview.cancel',{runId})
    if (result.status==='cancelling' || result.status==='cancelled') {
      if (values) for (const [k,v] of Object.entries(values)) set(k,v)
      message.value='已请求停止。确认预览结束后再操作设备。'
    } else message.value='未确认停止，请核对运行状态。'
  } catch { message.value='未确认停止，请核对运行状态。' }
  finally { busy.value=false }
}
function visibility() { if (document.hidden && running.value) void stop() }
document.addEventListener('visibilitychange',visibility)
onBeforeUnmount(()=>document.removeEventListener('visibilitychange',visibility))
</script>
