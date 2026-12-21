import type { Params } from './camera'

export type ImageBboxTuple = [number,number,number,number]

function normalizeBbox([a,b,c,d]: ImageBboxTuple, width: number, height: number): ImageBboxTuple {
  return [Math.max(0, Math.min(a,c)), Math.max(0, Math.min(b,d)),
          Math.min(width, Math.max(a,c)), Math.min(height, Math.max(b,d))]
}

export interface Feature {
  access: string
  value?: unknown
  minimum?: number | null
  maximum?: number | null
  increment?: number | null
  options?: string[]
}
export type Features = Record<string, Feature>
export const names: Record<string, string> = {
  width: 'Width', height: 'Height', offset_x: 'OffsetX', offset_y: 'OffsetY',
  exposure_us: 'ExposureTime', gain_db: 'Gain', trigger_delay_us: 'TriggerDelay',
  frame_rate_enabled: 'AcquisitionFrameRateEnable', frame_rate_fps: 'AcquisitionFrameRate',
  pixel_format: 'PixelFormat', reverse_x: 'ReverseX', reverse_y: 'ReverseY',
  trigger_activation:'TriggerActivation',trigger_line:'LineSelector',line_debouncer_us:'LineDebouncerTime',
  strobe_line:'LineSelector',strobe_enabled:'StrobeEnable',strobe_invert:'LineInverter',
  strobe_duration_us:'StrobeLineDuration',strobe_delay_us:'StrobeLineDelay',strobe_pre_delay_us:'StrobeLinePreDelay',
  gamma_enabled:'GammaEnable',gamma_selector:'GammaSelector',gamma:'Gamma',
  black_level_enabled:'BlackLevelEnable',black_level:'BlackLevel',
  auto_gain_min_db:'AutoGainLowerLimit',auto_gain_max_db:'AutoGainUpperLimit',
  auto_exposure_min_us:'AutoExposureTimeLowerLimit',auto_exposure_max_us:'AutoExposureTimeUpperLimit',
  balance_red:'BalanceRatio',balance_green:'BalanceRatio',balance_blue:'BalanceRatio',
}
export const permissions: Record<string,string> = { ro: '只读', rw: '读写', wo: '只写', unsupported: '不支持', unavailable: '不可用' }

export function limits(features: Features, params: Params, field: string) {
  const name = names[field]!
  const line = field.startsWith('strobe_') ? params.strobe_line : field==='line_debouncer_us' ? params.trigger_line : undefined
  const differentLine = name!=='LineSelector' && line && features.LineSelector?.value!==line
  const differentChannel = name==='BalanceRatio' && String(features.BalanceRatioSelector?.value).toLowerCase()!==field.slice(8)
  // 与选择器相关的范围只对当前线路或颜色通道有效。
  const f = differentLine || differentChannel ? undefined : features[name]
  const size = field === 'width' || field === 'height'
  const offset = field === 'offset_x' || field === 'offset_y'
  let min = f?.minimum ?? (size ? 1 : offset || field === 'trigger_delay_us' ? 0 : undefined)
  const step = f?.increment && f.increment > 0 ? f.increment : size || offset || field.startsWith('strobe_') || field==='line_debouncer_us' ? 1 : 'any'
  let max = f?.maximum ?? undefined
  // 自动上下限相互约束。修改另一端时允许跨越旧区间，执行端先扩大范围再收缩。
  if (field.startsWith('auto_')) {
    const lower = field.includes('_min_')
    const otherKey = lower ? field.replace('_min_', '_max_') : field.replace('_max_', '_min_')
    const other = params[otherKey]
    const bound = features[names[otherKey]!]
    if (typeof other === 'number' && bound) {
      if (lower && max === bound.value) max = Math.min(other,bound.maximum ?? other)
      if (!lower && min === bound.value) min = Math.max(other,bound.minimum ?? other)
    }
  }
  // MVS 的 WidthMax 会扣掉当前偏移，OffsetXMax 也会扣掉当前宽度。
  // 执行端设置尺寸前会归零偏移，随后按新尺寸重新读取偏移约束。
  if (max !== undefined && (size || offset)) {
    const x = field === 'width' || field === 'offset_x'
    const other = features[size ? (x ? 'OffsetX' : 'OffsetY') : (x ? 'Width' : 'Height')]
    const desired = size ? other?.minimum : params[x ? 'width' : 'height']
    if (typeof desired === 'number' && typeof other?.value === 'number') max += other.value - desired
  }
  const dependent = (field==='gamma' || field==='gamma_selector') && params.gamma_enabled===true ||
    field==='black_level' && params.black_level_enabled===true ||
    name==='BalanceRatio' && params.white_balance_mode==='manual' ||
    field==='trigger_activation' && params.trigger_source==='hardware' ||
    field.startsWith('strobe_') && params.strobe_enabled===true && field!=='strobe_enabled' ||
    field.startsWith('auto_')
  const mode = field==='exposure_us' ? 'exposure' : field==='gain_db' ? 'gain' : ''
  const auto = features[mode==='exposure'?'ExposureAuto':'GainAuto']
  const canSwitch = !!mode && params[mode+'_mode']==='manual' && auto?.access==='rw' &&
    auto.value!=='Off' && auto.options?.includes('Off') && (f?.access==='ro' || f?.access==='unavailable')
  const disabled = !!f && f.access !== 'rw' && !canSwitch && !(dependent && f.access==='unavailable')
  const hint = !f ? '' : [
    disabled ? permissions[f.access] ?? '不可写' : '',
    min != null && max != null ? `${min} – ${max}` : '',
    step === 'any' ? '' : `步进 ${step}`,
  ].filter(Boolean).join(' · ')
  return { min, max, step, disabled, hint, options: f?.options, current: f?.value }
}

export function limitIssue(features: Features, p: Params, dynamic = false) {
  for (const [field, name] of Object.entries(names)) {
    const value = p[field]
    if (!features[name] || value === undefined || (dynamic && field === 'exposure_us')) continue
    const f = limits(features, p, field)
    if (f.disabled && value !== f.current) return `${name} 当前不可写，请保持设备值或重新读参。`
    if (typeof value === 'string' && f.options && !f.options.includes(value)) return `当前设备不支持 ${value}。`
    if (typeof value !== 'number') continue
    if ((f.min != null && value < f.min) || (f.max != null && value > f.max)) return `${name} 超出可用范围。`
    if (typeof f.step === 'number') {
      const ticks = (value - (f.min ?? 0)) / f.step
      if (Math.abs(ticks - Math.round(ticks)) > 1e-7) return `${name} 需要按 ${f.step} 的步进设置。`
    }
  }
  return ''
}

export type WindowRect = { width: number; height: number; offset_x: number; offset_y: number }
export interface FullFrame {
  width: number
  height: number
  features: Features
  settings: Params
}

/** 由显示平面映射到传感器，起点向下对齐，尺寸尽量向外扩展；触边时向内修正。 */
export function selectWindow(box: ImageBboxTuple, frame: FullFrame) {
  const { width, height, features, settings } = frame
  const [x1,y1,x2,y2] = normalizeBbox(box, width, height)
  function axis(start: number, end: number, total: number, horizontal: boolean) {
    const size = horizontal ? 'width' : 'height'
    const offset = horizontal ? 'offset_x' : 'offset_y'
    const reverse = settings[horizontal ? 'ReverseX' : 'ReverseY'] === true
    const left = reverse ? total - end : start
    const right = reverse ? total - start : end
    const length = limits(features, {}, size)
    const origin = limits(features, {}, offset)
    const base = origin.min ?? 0
    const minimum = length.min ?? 1
    const jump = Number(origin.step), step = Number(length.step)
    const alignOffset = (n: number) => Math.max(0, Math.floor(n / jump) * jump)
    let position = alignOffset(Math.min(left, total - minimum))
    const maximum = Math.min(total, length.max ?? total)
    const requested = minimum + Math.max(0, Math.ceil((right - position - minimum) / step)) * step
    const span = Math.min(requested, minimum + Math.floor((maximum - minimum) / step) * step)
    const offsetMax = limits(features, { [size]: span }, offset).max
    position = alignOffset(Math.min(position, total - span, (offsetMax ?? total + base) - base))
    return { span, offset: base + position, screen: reverse ? total - position - span : position }
  }
  const x = axis(x1,x2,width,true), y = axis(y1,y2,height,false)
  const rect: WindowRect = { width:x.span, height:y.span, offset_x:x.offset, offset_y:y.offset }
  return { rect, x:x.screen, y:y.screen }
}
