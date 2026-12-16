import type { WorkflowJsonObject } from './types'

export type ImagePathKind = 'local-path' | 'storage'

export interface InvokeInput {
  bindingId: string
  displayName: string
  payloadTypeId: string
  required: boolean
}

const imageTypes: Record<string, string> = {
  jpg: 'jpeg', jpeg: 'jpeg', jfif: 'jpeg', png: 'png', bmp: 'bmp', webp: 'webp',
  tif: 'tiff', tiff: 'tiff', gif: 'gif', avif: 'avif', jp2: 'jp2',
}

export function isObject(value: unknown): value is WorkflowJsonObject {
  return !!value && typeof value === 'object' && !Array.isArray(value)
}

export function readInvokeJson(source: string, inputs: InvokeInput[]): WorkflowJsonObject {
  let parsed: unknown
  try {
    parsed = JSON.parse(source.trim() || '{}')
  } catch {
    throw new Error('输入 JSON 格式有误，请检查引号、逗号和路径中的反斜杠。')
  }
  if (!isObject(parsed)) throw new Error('输入绑定必须为 JSON 对象。')
  const keys = new Set(inputs.map(input => input.bindingId))
  const values = !keys.has('input_bindings') && isObject(parsed.input_bindings) ? parsed.input_bindings : parsed
  const unknown = Object.keys(values).filter(key => !keys.has(key))
  if (unknown.length) throw new Error('当前版本没有这些输入项：' + unknown.join('、'))
  return values
}

/** 对齐服务端 ObjectStore 接受的当前项目路径，允许直接填写项目内相对路径。 */
function projectKey(path: string, projectId: string): string {
  const key = path.replaceAll('\\', '/')
  if (!projectId || /[:\0]/.test(key) || key.split('/').some(part => !part || part === '..' || part === '.')) {
    throw new Error('请填写当前项目的资源路径，磁盘绝对路径请切换到“磁盘路径”。')
  }
  const root = ['projects/', 'workflows/projects/', 'workflows/runtime-inputs/'].find(prefix => key.startsWith(prefix))
  if (!root) return 'projects/' + projectId + '/' + key
  const prefix = root + projectId + '/'
  if (!key.startsWith(prefix) || key.length === prefix.length) throw new Error('资源路径必须指向当前项目中的文件。')
  return key
}

function checkAbsolutePath(path: string) {
  if (!/^(?:[A-Za-z]:[\\/]|\/|\\\\[^\\/]+[\\/][^\\/]+[\\/])/.test(path) || /[\\/]$|\0/.test(path)) {
    throw new Error('请填写运行实例所在电脑的磁盘绝对路径。')
  }
}

export function imagePathPayload(kind: ImagePathKind, source: string, projectId: string): WorkflowJsonObject {
  const path = source.trim()
  if (kind === 'local-path') checkAbsolutePath(path)
  const location = kind === 'storage' ? { object_key: projectKey(path, projectId) } : { local_path: path }
  const extension = path.split('.').pop()?.toLowerCase() ?? ''
  if (!Object.hasOwn(imageTypes, extension)) throw new Error('无法识别图片扩展名，请在 JSON 中指定 media_type。')
  return { transport_kind: kind, ...location, media_type: 'image/' + imageTypes[extension] }
}

export function validateInvokeInputs(inputs: InvokeInput[], bindings: WorkflowJsonObject, uploads: { bindingId: string }[], projectId: string) {
  const files = new Set(uploads.map(upload => upload.bindingId))
  for (const input of inputs) {
    const { bindingId, displayName, payloadTypeId } = input
    if (files.has(bindingId)) continue
    if (!Object.hasOwn(bindings, bindingId)) {
      if (input.required) throw new Error('请填写必填项“' + displayName + '”。')
      continue
    }
    const value = bindings[bindingId]
    if (payloadTypeId === 'image-ref.v1' && isObject(value)) {
      if (value.transport_kind === 'storage') {
        if (typeof value.object_key !== 'string' || !value.object_key.trim() || 'local_path' in value) {
          throw new Error(displayName + ' 需要项目资源路径 object_key。')
        }
        bindings[bindingId] = { ...value, object_key: projectKey(value.object_key.trim(), projectId) }
      } else if (value.transport_kind === 'local-path') {
        if (typeof value.local_path !== 'string' || !value.local_path.trim() || 'object_key' in value) {
          throw new Error(displayName + ' 需要磁盘绝对路径 local_path。')
        }
        checkAbsolutePath(value.local_path.trim())
        bindings[bindingId] = { ...value, local_path: value.local_path.trim() }
      }
    }
  }
}
