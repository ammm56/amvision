import { i18n } from '@/platform/i18n'

/** 分块核对导出记录，避免大模型下载后再分配整包内存。旧记录可能只有文件大小。 */
export async function verifyPackageDownload(
  blob: Blob,
  record: { total_bytes?: number; archive_sha256?: string },
): Promise<void> {
  const mismatch = () => new Error(i18n.global.locale.value === 'zh-CN'
    ? '下载文件与导出记录不一致，已停止保存。请重新下载，若仍失败请重新导出。'
    : 'Download integrity check failed. Download again or regenerate the package.')
  if (record.total_bytes != null && blob.size !== record.total_bytes) throw mismatch()
  if (!record.archive_sha256) return
  const { sha256 } = await import('@noble/hashes/sha2.js')
  const hash = sha256.create()
  const chunk = 1024 * 1024
  for (let offset = 0; offset < blob.size; offset += chunk) {
    hash.update(new Uint8Array(await blob.slice(offset, offset + chunk).arrayBuffer()))
  }
  const digest = Array.from(hash.digest(), value => value.toString(16).padStart(2, '0')).join('')
  if (digest !== record.archive_sha256.toLowerCase()) throw mismatch()
}
