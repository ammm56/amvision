export const BACKGROUND = 0
export const IGNORE = 65535
export type Pixel = { x: number; y: number }
export type PixelBounds = { x: number; y: number; width: number; height: number }

/** Draw a continuous brush in original image coordinates, preserving locked source pixels. */
export function paintMask(
  indexes: Uint8Array | Uint16Array, width: number, height: number, from: Pixel, to: Pixel,
  diameter: number, target: number, locked: ReadonlySet<number>,
): PixelBounds | null {
  if (locked.has(target)) return null
  const radius = Math.max(0.5, diameter / 2)
  const left = Math.max(0, Math.ceil(Math.min(from.x, to.x) - radius))
  const right = Math.min(width - 1, Math.floor(Math.max(from.x, to.x) + radius))
  const top = Math.max(0, Math.ceil(Math.min(from.y, to.y) - radius))
  const bottom = Math.min(height - 1, Math.floor(Math.max(from.y, to.y) + radius))
  const dx = to.x - from.x
  const dy = to.y - from.y
  const lengthSquared = dx * dx + dy * dy
  const radiusSquared = radius * radius
  let changed = false
  for (let y = top; y <= bottom; y++) {
    for (let x = left; x <= right; x++) {
      const offset = y * width + x
      const index = indexes[offset]!
      if (index === target || locked.has(index)) continue
      const fraction = lengthSquared ? Math.max(0, Math.min(1, ((x - from.x) * dx + (y - from.y) * dy) / lengthSquared)) : 0
      if ((x - from.x - fraction * dx) ** 2 + (y - from.y - fraction * dy) ** 2 > radiusSquared) continue
      indexes[offset] = target
      changed = true
    }
  }
  return changed ? { x: left, y: top, width: right - left + 1, height: bottom - top + 1 } : null
}

export function maskEditBlob(encoded: string): Blob {
  const bytes = Uint8Array.from(atob(encoded), char => char.charCodeAt(0))
  return new Blob([bytes], { type: 'application/gzip' })
}

export async function encodeMaskEdit(indexes: Uint16Array): Promise<string> {
  const bytes = new ArrayBuffer(indexes.length * 2)
  const view = new DataView(bytes)
  indexes.forEach((value, i) => view.setUint16(i * 2, value, true))
  const stream = new Blob([bytes]).stream().pipeThrough(new CompressionStream('gzip'))
  const compressed = new Uint8Array(await new Response(stream).arrayBuffer())
  const chunks: string[] = []
  for (let i = 0; i < compressed.length; i += 16384) {
    chunks.push(String.fromCharCode(...compressed.subarray(i, i + 16384)))
  }
  return btoa(chunks.join(''))
}

export async function decodeMask(blob: Blob, pixelCount: number): Promise<Uint16Array> {
  const stream = blob.stream().pipeThrough(new DecompressionStream('gzip'))
  const reader = stream.getReader()
  const bytes = new Uint8Array(pixelCount * 2)
  let size = 0
  try {
    for (;;) {
      const { done, value } = await reader.read()
      if (done) break
      if (size + value.length > bytes.length) {
        await reader.cancel()
        throw new Error('Invalid semantic mask dimensions')
      }
      bytes.set(value, size)
      size += value.length
    }
    if (size !== bytes.length) throw new Error('Invalid semantic mask dimensions')
  } finally {
    reader.releaseLock()
  }
  const view = new DataView(bytes.buffer)
  const pixels = new Uint16Array(pixelCount)
  for (let i = 0; i < pixelCount; i++) pixels[i] = view.getUint16(i * 2, true)
  return pixels
}
