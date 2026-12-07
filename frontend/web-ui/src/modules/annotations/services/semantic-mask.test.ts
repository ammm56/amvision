import { expect, it, vi } from 'vitest'
import { BACKGROUND, IGNORE, decodeMask, encodeMaskEdit, maskEditBlob, paintMask } from './semantic-mask'
import { draftDifferences, mergeDraft } from './draft-merge'
import type { Draft } from './annotation.service'

it('applies a continuous clipped stroke and leaves locked source pixels unchanged', () => {
  const pixels = new Uint16Array(15)
  pixels[6] = 8
  pixels[8] = IGNORE
  const locked = new Set([8, IGNORE])
  expect(paintMask(pixels, 5, 3, { x: -2, y: 1 }, { x: 7, y: 1 }, 1, 4096, locked)).not.toBeNull()
  expect([...pixels]).toEqual([0, 0, 0, 0, 0, 4096, 8, 4096, IGNORE, 4096, 0, 0, 0, 0, 0])
  expect(paintMask(pixels, 5, 3, { x: 0, y: 1 }, { x: 4, y: 1 }, 1, IGNORE, locked)).toBeNull()
  paintMask(pixels, 5, 3, { x: 0, y: 1 }, { x: 4, y: 1 }, 1, BACKGROUND, locked)
  expect([...pixels]).toEqual([0, 0, 0, 0, 0, 0, 8, 0, IGNORE, 0, 0, 0, 0, 0, 0])
})

it('preserves sparse 16-bit indexes, holes and ignore through browser codec and recovery', async () => {
  class StreamingBlob extends Blob {
    constructor(private readonly chunks: (ArrayBuffer | Uint8Array<ArrayBuffer>)[], options?: BlobPropertyBag) {
      super(chunks, options)
    }
    stream(): ReadableStream<Uint8Array<ArrayBuffer>> {
      return new ReadableStream({ start: controller => {
        this.chunks.forEach(chunk => controller.enqueue(new Uint8Array(chunk)))
        controller.close()
      } })
    }
  }
  // jsdom 未提供 Blob.stream，压缩和解压仍使用真实的 Web Streams 实现。
  vi.stubGlobal('Blob', StreamingBlob)
  try {
    const pixels = Uint16Array.of(BACKGROUND, 4096, 4096, 4096, BACKGROUND, 4096, IGNORE, 8, BACKGROUND)
    const edit = await encodeMaskEdit(pixels)
    const restored = JSON.parse(JSON.stringify({ edit })) as { edit: string }
    expect(await decodeMask(maskEditBlob(restored.edit), pixels.length)).toEqual(pixels)
    await expect(decodeMask(maskEditBlob(edit), pixels.length - 1)).rejects.toThrow('dimensions')
    await expect(decodeMask(maskEditBlob(edit), pixels.length + 1)).rejects.toThrow('dimensions')
  } finally {
    vi.unstubAllGlobals()
  }
})

it('requires an explicit whole-mask choice when both side changed pixels', () => {
  const base: Draft = { objects: [], is_anomalous: null, disposition: 'normal', reason: '' }
  const local: Draft = { ...base, semantic_mask_edit: 'local-gzip' }
  const server: Draft = { ...base, semantic_mask: {
    encoding: 'uint16le-gzip-v1', sha256: 'remote-digest', width: 5, height: 3, category_ids: [7], valid_pixels: 15,
  } }
  expect(draftDifferences(base, local, server)).toMatchObject([{ id: 'mask', kind: 'mask', suggested: null }])
  expect(() => mergeDraft(base, local, server, {})).toThrow()
  expect(mergeDraft(base, local, server, { mask: 'local' })).toEqual(local)
  expect(mergeDraft(base, local, server, { mask: 'server' })).toEqual(server)
})
