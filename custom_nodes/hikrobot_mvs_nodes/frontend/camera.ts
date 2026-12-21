/** 只读取本次挂载的节点参数及直接上游。 */
export type Params = Record<string, unknown>
export interface WorkflowGraphNode {
  node_id: string
  node_type_id: string
  parameters: Params
  enabled?: boolean
}
export type CameraGraph = {
  nodes: WorkflowGraphNode[]
  edges: { target_node_id:string; target_port:string; source_node_id:string; source_port:string }[]
  template_inputs: {target_node_id:string; target_port:string}[]
}

export const prefix = 'custom.hikrobot.mvs-'
export const anchors: Record<string, string> = {
  'preview-stream': 'serial_number',
  enumerate: 'transport', 'open-device': 'serial_number', 'capture-frame': 'device_mode',
  'inspect-features': 'groups', 'read-settings': 'groups', 'set-exposure-gain': 'exposure_mode',
  'set-trigger': 'trigger_source', 'set-image-format': 'pixel_format', 'set-roi': 'roi_mode',
  'set-white-balance':'white_balance_mode','set-image-quality':'gamma_enabled','set-strobe':'strobe_line',
}
export function cameraKey(type: string) {
  const key = type.slice(prefix.length)
  return type.startsWith(prefix) && (Object.hasOwn(anchors, key) || key === 'diagnose' || key === 'close-device') ? key : ''
}
export const groups: Record<string, string[]> = {
  exposure: ['ExposureAuto', 'ExposureTime', 'GainAuto', 'Gain','AutoExposureTimeLowerLimit','AutoExposureTimeUpperLimit','AutoGainLowerLimit','AutoGainUpperLimit'],
  white_balance: ['BalanceWhiteAuto','BalanceRatioSelector','BalanceRatio'],
  quality: ['GammaEnable','GammaSelector','Gamma','BlackLevelEnable','BlackLevel'],
  io: ['LineSelector','LineMode','LineSource','LineInverter','LineDebouncerTime','StrobeEnable','StrobeLineDuration','StrobeLineDelay','StrobeLinePreDelay'],
  roi: ['Width', 'Height', 'OffsetX', 'OffsetY', 'PayloadSize'],
  format: ['PixelFormat', 'ReverseX', 'ReverseY'],
  trigger: ['TriggerSelector', 'TriggerMode', 'TriggerSource', 'TriggerActivation','TriggerDelay', 'TriggerCacheEnable',
    'AcquisitionMode', 'AcquisitionFrameRateEnable', 'AcquisitionFrameRate'],
}
export const autoFields = ['auto_exposure_min_us','auto_exposure_max_us','auto_gain_min_db','auto_gain_max_db']
export const whiteFields = ['white_balance_mode','balance_red','balance_green','balance_blue']
export const qualityFields = ['gamma_enabled','gamma_selector','gamma','black_level_enabled','black_level']
export const timingFields = ['strobe_duration_us','strobe_delay_us','strobe_pre_delay_us']
export const lineFields = ['trigger_line','trigger_activation','line_debouncer_us']
export const strobeFields = ['strobe_enabled','strobe_line','strobe_invert',...timingFields]
export const triggerFields = ['trigger_source',...lineFields,'trigger_delay_us','frame_rate_enabled','frame_rate_fps']
export const automatic = (value:unknown) => value==='once' || value==='continuous'
export const rectangle = ['width', 'height', 'offset_x', 'offset_y']
export const deviceFields = ['serial_number', 'transport', 'expected_model']
export const deviceOwner = (key: string, p: Params) =>
  key === 'preview-stream' || key === 'open-device' || (key === 'capture-frame' && (p.device_mode ?? 'standalone') === 'standalone')
const connectionOwner = (key: string, p: Params) => key !== 'preview-stream' && deviceOwner(key, p)

export const pixelFormats = [
  'Mono8','Mono10','Mono12','Mono16','BGR8Packed','RGB8Packed','BGRA8Packed','RGBA8Packed',
  'BGR8','RGB8','BGRA8','RGBA8',
  ...[8,10,12].flatMap(bits => ['RG','GR','GB','BG'].map(pattern => `Bayer${pattern}${bits}`)),
]
export const outputFormats = [
  {value:'auto',label:'自动（按采集格式）'}, {value:'gray8',label:'灰度 8 位'},
  {value:'bgr24',label:'BGR 24 位'}, {value:'bgra32',label:'BGRA 32 位（BGR32）'},
]

/** 旧图的 overrides 仍可编辑，保存时只保留同义平铺值，不改原始对象。 */
export function editableParams(original: Params): Params {
  const p = JSON.parse(JSON.stringify(original)) as Params
  if (p.overrides && typeof p.overrides === 'object' && !Array.isArray(p.overrides)) {
    const overrides = p.overrides
    if (!Object.keys(overrides).some(key => Object.hasOwn(p, key))) {
      delete p.overrides
      Object.assign(p, overrides)
    }
  }
  return p
}

export function change(p: Params, name: string, value: unknown) {
  if (value === undefined || value === '') delete p[name]
  else p[name] = value
  if (name === 'device_mode' && value === 'session') for (const field of [...deviceFields, 'connection_scope', 'preconnect_on_start']) delete p[field]
  if (name === 'connection_scope' && value !== 'runtime') delete p.preconnect_on_start
  if (name === 'roi_mode' && value !== 'rect') for (const field of rectangle) delete p[field]
  if (name === 'frame_rate_enabled' && value !== true) delete p.frame_rate_fps
  for (const group of ['exposure','gain']) {
    if (name !== group+'_mode') continue
    if (value !== 'manual') delete p[group==='exposure'?'exposure_us':'gain_db']
    if (!automatic(value)) for (const k of autoFields.filter(k=>k.startsWith('auto_'+group))) delete p[k]
  }
  if (name === 'trigger_source' && value!=='hardware') for (const k of lineFields) delete p[k]
  if (name === 'white_balance_mode' && value!=='manual') for (const k of whiteFields.slice(1)) delete p[k]
  if (name === 'strobe_enabled' && value!==true) {
    for (const k of [...timingFields,'strobe_invert']) delete p[k]
    if (p.strobe_enabled===undefined) delete p.strobe_line
  }
  if (name==='gamma_enabled' && value===false) { delete p.gamma; delete p.gamma_selector }
  if (name==='gamma_selector' && value==='sRGB') delete p.gamma
  if (name==='black_level_enabled' && value===false) delete p.black_level
}

export function cameraLabel(key: string, p: Params) {
  const persistent = p.connection_scope === 'runtime' && connectionOwner(key, p)
  if (key === 'capture-frame') return [p.shot_key, p.trigger_source==='hardware' && p.trigger_line, p.strobe_enabled && '频闪 '+p.strobe_line, p.device_mode === 'session' ? '会话' : p.serial_number || '选相机', persistent && '常连接', p.exposure_us && p.exposure_us + ' μs'].filter(Boolean).join(' · ')
  if (key === 'open-device' || key === 'preview-stream') return [p.serial_number || '选择相机', persistent && '常连接'].filter(Boolean).join(' · ')
  if (key === 'set-roi') return p.roi_mode === 'rect' ? `${p.width ?? '–'} × ${p.height ?? '–'}` : p.roi_mode === 'full' ? '全幅' : '保持当前窗口'
  if (key === 'set-exposure-gain') return p.gain_db !== undefined ? `增益 ${p.gain_db} dB` : '曝光与增益'
  if (key === 'set-trigger') return p.trigger_source==='hardware' ? '外部触发 · '+String(p.trigger_line ?? '选择线路') : '软件触发'
  if (key === 'set-strobe') return String(p.strobe_line ?? '选择输出线')+' · '+(p.strobe_enabled ? '频闪开启':'频闪关闭')
  if (key === 'set-white-balance') return '白平衡 · '+String(p.white_balance_mode ?? 'keep')
  if (key === 'set-image-quality') return 'Gamma / 黑电平'
  if (key === 'set-image-format') return String(p.pixel_format ?? '格式与翻转')
  return key === 'enumerate' ? '枚举设备' : '选择参数'
}

export function isConnected(graph: CameraGraph, id: string, port: string) {
  return graph.edges.some(e => e.target_node_id === id && e.target_port === port &&
      graph.nodes.some(n => n.node_id === e.source_node_id && n.enabled !== false)) ||
    graph.template_inputs.some(i => i.target_node_id === id && i.target_port === port)
}

/** 只追踪唯一会话连线。取参不会自动执行路径中的采集或 PLC 节点。 */
export function cameraDevice(graph: CameraGraph, node: WorkflowGraphNode): Params | null {
  let current: WorkflowGraphNode | undefined = node
  const seen = new Set<string>()
  while (current && current.enabled !== false && !seen.has(current.node_id)) {
    const id: string = current.node_id
    seen.add(id)
    const key = cameraKey(current.node_type_id)
    if (!key) return null
    if (deviceOwner(key, current.parameters)) {
      if (current !== node && key !== 'open-device') return null
      return Object.fromEntries(Object.entries(current.parameters).filter(([name]) => deviceFields.includes(name)))
    }
    current = sessionParent(graph,id)
  }
  return null
}

function sessionParent(graph: CameraGraph, id: string) {
  const edges = graph.edges.filter(e => e.target_node_id === id && e.target_port === 'session' && e.source_port === 'session')
  if (edges.length !== 1) return
  return graph.nodes.find(n => n.node_id === edges[0]!.source_node_id && n.enabled !== false)
}

/** 只继承设置节点。上一拍的局部覆盖在该拍完成后已经恢复。 */
function wiringIssue(graph: CameraGraph, id: string, key: string, p: Params) {
  let input: Params | undefined
  let output: Params | undefined
  const seen = new Set([id])
  let current = sessionParent(graph,id)
  while (current && !seen.has(current.node_id) && (!input || !output)) {
    seen.add(current.node_id)
    const kind = cameraKey(current.node_type_id)
    if (kind === 'set-trigger') input ??= current.parameters
    if (kind === 'set-strobe') output ??= current.parameters
    current = sessionParent(graph,current.node_id)
  }
  if (key === 'capture-frame' && input?.trigger_source === 'hardware' && p.trigger_source === 'software')
    return '会话已配置硬件触发，请继承会话或先串联新的触发设置节点。'
  const line = key === 'set-trigger' || p.trigger_source === 'hardware' ? p.trigger_line : input?.trigger_line
  const active = output?.strobe_enabled ? output.strobe_line : undefined
  if (line && (line === active || line === p.strobe_line)) return '触发输入与会话频闪输出不能共用一条线。'
  if (active && p.strobe_line && p.strobe_line !== active) return '切换频闪线路前需要先关闭会话中的原输出线。'
  return ''
}

/** 同机节点需要逐个修改，草稿只提示冲突，整图检查时再拦截。 */
export function connectionConflict(graph: CameraGraph, node: WorkflowGraphNode): string {
  const p = node.parameters
  if (node.enabled === false || !connectionOwner(cameraKey(node.node_type_id), p) ||
      !p.serial_number || p.serial_number === 'SET_CAMERA_SN') return ''
  for (const other of graph.nodes) {
    const q = other.parameters
    if (other.node_id === node.node_id || other.enabled === false || q.serial_number !== p.serial_number ||
        !connectionOwner(cameraKey(other.node_type_id), q)) continue
    const device = `相机 ${p.serial_number} 与节点 ${other.node_id}`
    if ((p.connection_scope ?? 'run') !== (q.connection_scope ?? 'run')) return device + ' 的连接方式不一致，请统一选择短连接或常连接。'
    if (p.transport && q.transport && p.transport !== 'all' && q.transport !== 'all' && p.transport !== q.transport)
      return device + ' 的接口不一致。'
    if (p.expected_model && q.expected_model && p.expected_model !== q.expected_model) return device + ' 的限定型号不一致。'
  }
  return ''
}

export function cameraIssue(graph: CameraGraph, node: WorkflowGraphNode, checkLinks = true): string {
  const key = cameraKey(node.node_type_id)
  if (!key || node.enabled === false) return ''
  const id = node.node_id
  const p = editableParams(node.parameters)
  if ('overrides' in p) return '单拍覆盖与面板参数冲突，请检查 overrides。'
  const owner = deviceOwner(key, p)
  const linked = (port: string) => isConnected(graph, id, port)
  if (linked('connection_scope') || linked('connection_scope_input')) return '连接方式只能在节点中静态设置。'
  if (linked('preconnect_on_start') || linked('preconnect_on_start_input')) return '启动时预连接只能在节点中静态设置。'
  if (p.preconnect_on_start !== undefined && (!connectionOwner(key,p) ||
      p.connection_scope !== 'runtime' || typeof p.preconnect_on_start !== 'boolean'))
    return '仅常连接的打开相机和独立拍摄节点可设置启动时预连接。'
  if (p.connection_scope !== undefined) {
    if (!connectionOwner(key,p)) return '仅打开相机和独立拍摄节点可设置连接方式。会话模式继承上游设置。'
    if (p.connection_scope !== 'run' && p.connection_scope !== 'runtime') return '请重新选择短连接或常连接。'
  }
  if (owner && (typeof p.serial_number !== 'string' || !/^\S{1,128}$/.test(p.serial_number))) return '请填写相机序列号，保留前导零。'
  if (key === 'capture-frame') {
    if (checkLinks && owner && linked('session')) return '独立拍摄不能接入会话。'
    if (!owner && (p.serial_number !== undefined || p.expected_model !== undefined || (p.transport ?? 'all') !== 'all')) return '会话模式从上游取设备，请移除本节点的设备配置。'
    const required = (p.ready_mode ?? 'none') !== 'none'
    if (checkLinks && required !== linked('ready')) return required ? '请将光源反馈接入 ready。' : '已连接 ready，请选择放行条件。'
    if (p.ready_mode === 'confirmed' && !String(p.shot_key ?? '').trim()) return '强确认需要拍摄步骤和本次请求号。'
  }
  if (checkLinks && !owner && !['diagnose','enumerate'].includes(key) && !cameraDevice(graph,node)) return '请沿 session 单线连接到已启用的打开相机节点。'
  const next = graph.edges.filter(e => e.source_node_id === id && e.source_port === 'session' &&
    graph.nodes.some(n => n.node_id === e.target_node_id && n.enabled !== false))
  if (checkLinks && next.length > 1) return '同一会话只能由一个后继节点使用，请串联拍摄节点。'
  if (checkLinks && key === 'capture-frame' && owner && next.length) return '独立拍摄不会返回会话，请断开 session 输出。'
  if (p.trigger_source==='hardware' && !p.trigger_line) return '请选择外部触发输入线。'
  if (p.trigger_source!=='hardware' && lineFields.some(k=>p[k]!==undefined)) return '输入线和边沿仅适用于硬件触发。'
  if (key==='set-strobe' || strobeFields.some(k=>p[k]!==undefined)) {
    if (!p.strobe_line || typeof p.strobe_enabled!=='boolean') return '请明确指定频闪线路和开关。'
    if (p.strobe_line===p.trigger_line) return '输入与输出不能共用一条线。'
    if (p.strobe_delay_us && p.strobe_pre_delay_us) return '频闪延迟与预延迟不能同时非零。'
  }
  if (checkLinks && !owner && ['capture-frame','set-trigger','set-strobe'].includes(key)) {
    const issue = wiringIssue(graph,id,key,p)
    if (issue) return issue
  }
  for (const group of ['exposure','gain']) {
    const [min,max]=autoFields.filter(k=>k.startsWith('auto_'+group))
    if (!automatic(p[group+'_mode']) && (p[min!]!==undefined || p[max!]!==undefined)) return '自动范围只适用于自动模式。'
    if (Number(p[min!])>Number(p[max!])) return '自动控制下限不能大于上限。'
    if (automatic(p[group+'_mode']) && (group==='exposure' ? linked('exposure_input') || p.exposure_us!==undefined : p.gain_db!==undefined)) return '自动控制不能同时指定手动值或动态输入。'
  }
  if (automatic(p.white_balance_mode) && whiteFields.slice(1).some(k=>p[k]!==undefined)) return '自动白平衡不能指定通道比值。'
  if (p.gamma_enabled===false && (p.gamma!==undefined || p.gamma_selector!==undefined)) return '关闭 Gamma 时不能指定曲线或数值。'
  if (p.gamma_selector==='sRGB' && p.gamma!==undefined) return 'sRGB 曲线不能指定 Gamma 值。'
  if (p.black_level_enabled===false && p.black_level!==undefined) return '关闭黑电平时不能指定黑电平值。'
  if (p.strobe_enabled===false && [...timingFields,'strobe_invert'].some(k=>p[k]!==undefined)) return '关闭频闪时不能设置时序或极性。'
  if (p.white_balance_mode==='manual' && !whiteFields.slice(1).some(k=>p[k]!==undefined)) return '手动白平衡至少需要一个通道比值。'
  if (p.exposure_mode === 'manual' && p.exposure_us === undefined && !linked('exposure_input')) return '请设置曝光时间或连接曝光输入。'
  if (p.gain_mode === 'manual' && p.gain_db === undefined) return '请设置手动增益。'
  if (p.roi_mode === 'rect' && (p.width === undefined || p.height === undefined)) return '矩形窗口需要宽度和高度。'
  if (p.roi_mode !== 'rect' && rectangle.some(name => name in p)) return '提供尺寸或偏移时请选择矩形窗口。'
  if (p.frame_rate_enabled === false && p.frame_rate_fps !== undefined) return '关闭帧率限制时请清除帧率值。'
  for (const [field, min, max] of [['width',1],['height',1],['offset_x',0],['offset_y',0],['settle_ms',0,25000],['frame_timeout_ms',1,30000]] as const) {
    const v = p[field]
    if (v !== undefined && (typeof v !== 'number' || !Number.isInteger(v) || v < min || (max && v > max))) return `${field} 必须是范围内的整数。`
  }
  for (const field of ['exposure_us','gain_db','trigger_delay_us','frame_rate_fps']) {
    const v = p[field]
    if (v !== undefined && (typeof v !== 'number' || !Number.isFinite(v) || (field === 'trigger_delay_us' ? v < 0 : field !== 'gain_db' && v <= 0))) return `${field} 数值无效。`
  }
  if (Number(p.width) * Number(p.height) > 33554432) return '采集窗口超过单帧像素上限。'
  return ''
}

/** 仅将完整、可读的值显式带入草稿，不从回读推断其他功能开关。 */
export function readbackChoices(key: string, features: Params, dynamic: boolean) {
  const choices: { label: string; params: Params }[] = []
  function number(name: string) {
    const f = features[name] as Params | undefined
    if (f && f.access === 'rw' && typeof f.value === 'number' && Number.isFinite(f.value)) return f.value
  }
  if (key === 'capture-frame' || key === 'preview-stream' || key === 'set-roi') {
    const width = number('Width'), height = number('Height')
    const offset_x = number('OffsetX'), offset_y = number('OffsetY')
    if (width && height && offset_x !== undefined && offset_y !== undefined) {
      choices.push({ label: '填入当前 ROI', params: { roi_mode: 'rect', width, height, offset_x, offset_y } })
    }
  }
  if (key === 'capture-frame' || key === 'preview-stream' || key === 'set-exposure-gain') {
    const exposure_us = number('ExposureTime'), gain_db = number('Gain')
    if (!dynamic && exposure_us !== undefined && exposure_us > 0) {
      choices.push({ label: '填入手动曝光', params: { exposure_mode: 'manual', exposure_us } })
    }
    if (gain_db !== undefined) choices.push({ label: '填入手动增益', params: { gain_mode: 'manual', gain_db } })
  }
  const common = key === 'capture-frame' || key === 'preview-stream'
  if (common || key === 'set-image-quality') {
    const gamma = number('Gamma'), black_level = number('BlackLevel')
    if (gamma !== undefined && (features.GammaSelector as Params | undefined)?.value !== 'sRGB')
      choices.push({label:'填入自定义 Gamma', params:{gamma}})
    if (black_level !== undefined) choices.push({label:'填入黑电平',params:{black_level}})
  }
  if (common || key === 'set-white-balance') {
    const ratio = number('BalanceRatio')
    const channel = (features.BalanceRatioSelector as Params | undefined)?.value
    if (ratio !== undefined && typeof channel === 'string' && ['Red','Green','Blue'].includes(channel))
      choices.push({label:'填入白平衡 '+channel,params:{white_balance_mode:'manual',['balance_'+channel.toLowerCase()]:ratio}})
  }
  return choices
}

export function cameraGraphIssue(graph: CameraGraph) {
  for (const node of graph.nodes) {
    const message = cameraIssue(graph, node) || connectionConflict(graph, node)
    if (message) return { nodeId: node.node_id, message: `${node.node_id} · ${message}` }
  }
  return null
}
