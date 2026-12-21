import type { ChangeIntent, NodePackAction, PackageStatus, Part } from './node-pack-status.service'

export const parts: Part[] = ['backend', 'ui']

export function operationId(): string {
  // 非 HTTPS 局域网仍可用 getRandomValues 生成操作编号。
  if (crypto.randomUUID) return crypto.randomUUID()
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  bytes[6] = (bytes[6] & 15) | 64
  bytes[8] = (bytes[8] & 63) | 128
  const hex = Array.from(bytes, value => value.toString(16).padStart(2, '0')).join('')
  return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join('-')
}

export interface Distribution {
  id: string
  publisherId: string
  releaseId: string
  backend?: { version: string }
  ui?: { version: string }
}

// 工作台只读有界的根描述符来选择部分。完整包身份、兼容性和摘要由服务端复核。
export async function inspectArchive(file: File): Promise<Distribution> {
  if (file.size > 256 * 1024 * 1024) throw new RangeError()
  const { BlobReader, ZipReader } = await import('@zip.js/zip.js')
  const reader = new ZipReader(new BlobReader(file), { useWebWorkers: false })
  try {
    let count = 0
    let descriptor: Distribution | undefined
    for await (const entry of reader.getEntriesGenerator()) {
      if (++count > 20000) throw new RangeError()
      if (entry.directory || entry.filename !== 'distribution.json') continue
      let budget = 1024 * 1024
      if (descriptor || entry.encrypted || entry.uncompressedSize > budget) throw new RangeError()
      const chunks: Uint8Array<ArrayBuffer>[] = []
      await entry.getData(new WritableStream<Uint8Array>({
        write(chunk) {
          budget -= chunk.byteLength
          if (budget < 0) throw new RangeError()
          chunks.push(new Uint8Array(chunk))
        },
      }), { checkSignature: true })
      const document = JSON.parse(await new Blob(chunks).text())
      if (document?.format_id !== 'amvision.node-pack-distribution.v1'
        || ![document.id, document.publisherId, document.releaseId].every(value => typeof value === 'string' && /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/.test(value))
        || !parts.some(part => document[part])
        || parts.some(part => document[part] && typeof document[part].version !== 'string')) throw new TypeError()
      descriptor = document
    }
    if (!descriptor) throw new TypeError()
    return descriptor
  } finally {
    await reader.close()
  }
}

export function selectable(part: Part, action: NodePackAction, pack?: PackageStatus, file?: Distribution): boolean {
  const side = pack?.[part]
  switch (action) {
    case 'install': return !!file?.[part]
    case 'upgrade': return !!side?.version && (file ? !!file[part] : Object.keys(side.versions).length > 1)
    case 'rollback': return !!side?.version && Object.keys(side.versions).length > 1
    case 'enable': return !!side?.version && !side.enabled
    case 'disable': return !!side?.enabled
    case 'uninstall': return !!side?.version
  }
}

export function labelKey(action: ChangeIntent['action']): string {
  if (action === 'upgrade') return 'customNodes.ui.upgrade'
  if (action === 'uninstall') return 'customNodes.managed.uninstall'
  return 'customNodes.actions.' + action
}
