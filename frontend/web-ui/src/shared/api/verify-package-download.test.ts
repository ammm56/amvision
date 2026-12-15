import { expect, it, vi } from 'vitest'
import { verifyPackageDownload } from './verify-package-download'

it('同长度文件即使只改动一个字节也不能通过下载校验', async () => {
  const { Blob } = await vi.importActual<{ Blob: typeof globalThis.Blob }>('node:buffer')
  const record = {
    total_bytes: 3,
    archive_sha256: 'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad',
  }
  await verifyPackageDownload(new Blob(['abc']), record)
  await expect(verifyPackageDownload(new Blob(['abd']), record)).rejects.toThrow()
  await expect(verifyPackageDownload(new Blob(['ab']), { total_bytes: 3 })).rejects.toThrow()
  await verifyPackageDownload(new Blob(['abc']), { total_bytes: 3 })
})
