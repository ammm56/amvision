import type { AnnotationObject } from './annotation.service'

export type InstancePoint = [number, number]
export type InstanceVertex = { hole: boolean; ring: number; index: number }

export interface InstanceMaskSummary {
  pixelCount: number
  ratio: number
  bbox: [number, number, number, number] | null
  componentCount: number
}

export function roundCoord(value: number): number {
  if (!Number.isFinite(value)) return 0
  const rounded = Math.round(value * 100) / 100
  return Object.is(rounded, -0) ? 0 : rounded
}

export function formatCoord(value: number): string {
  return roundCoord(value).toFixed(2)
}

export function polygonArea(ring: number[]): number {
  let area = 0
  for (let i = 0; i < ring.length; i += 2) area += ring[i]! * ring[(i + 3) % ring.length]! - ring[(i + 2) % ring.length]! * ring[i + 1]!
  return Math.abs(area) / 2
}

export function holesInside(obj: AnnotationObject, width: number, height: number): boolean {
  if (!obj.holes?.length) return true
  const before = instancePixels({ ...obj, holes: [] }, width, height)
  const holes = instancePixels({ ...obj, polygons: obj.holes, holes: [], rle: null }, width, height)
  return !holes.some((value, index) => value && !before[index])
}

function paintRing(pixels: Uint8Array, width: number, height: number, ring: number[], value: number) {
  const intersections = new Map<number, number[]>()
  for (let i = 0; i < ring.length; i += 2) {
    const x1 = ring[i]!, y1 = ring[i + 1]!
    const x2 = ring[(i + 2) % ring.length]!, y2 = ring[(i + 3) % ring.length]!
    const start = Math.max(0, Math.ceil(Math.min(y1, y2) - 0.5))
    const end = Math.min(height, Math.ceil(Math.max(y1, y2) - 0.5))
    for (let y = start; y < end; y++) {
      const x = x1 + (y + 0.5 - y1) * (x2 - x1) / (y2 - y1)
      const crossings = intersections.get(y) ?? []
      crossings.push(x)
      intersections.set(y, crossings)
    }
  }
  for (const [y, crossings] of intersections) {
    crossings.sort((a,b) => a - b)
    for (let i = 0; i + 1 < crossings.length; i += 2) {
      const left = Math.max(0, Math.ceil(crossings[i]! - 0.5))
      const right = Math.min(width, Math.ceil(crossings[i + 1]! - 0.5))
      pixels.fill(value, y * width + left, y * width + right)
    }
  }
}

export function instancePixels(object: AnnotationObject, width: number, height: number): Uint8Array {
  const pixels = new Uint8Array(width * height)
  if (object.rle) {
    let offset = 0, foreground = false
    for (const count of object.rle.counts) {
      if (foreground) {
        for (let i = offset; i < offset + count; i++) pixels[(i % height) * width + Math.floor(i / height)] = 1
      }
      offset += count
      foreground = !foreground
    }
  }
  object.polygons.forEach(ring => paintRing(pixels, width, height, ring, 1))
  object.holes?.forEach(ring => paintRing(pixels, width, height, ring, 0))
  return pixels
}

export function encodeInstance(pixels: Uint8Array, width: number, height: number): NonNullable<AnnotationObject['rle']> {
  const counts: number[] = []
  let count = 0, previous = 0
  for (let x = 0; x < width; x++) {
    for (let y = 0; y < height; y++) {
      const value = pixels[y * width + x]!
      if (value !== previous) { counts.push(count); count = 0; previous = value }
      count++
    }
  }
  counts.push(count)
  return { size: [height, width], counts }
}

export function rasterInstance(object: AnnotationObject, pixels: Uint8Array, width: number, height: number): AnnotationObject {
  return { ...object, bbox: null, polygons: [], holes: [], rle: encodeInstance(pixels, width, height) }
}

export function splitInstance(pixels: Uint8Array, width: number, height: number, point: InstancePoint): Uint8Array | null {
  const [x, y] = point.map(Math.floor)
  if (x! < 0 || x! >= width || y! < 0 || y! >= height) return null
  const start = y! * width + x!
  if (!pixels[start]) return null
  const region = new Uint8Array(pixels.length)
  const queue = new Uint32Array(pixels.length)
  region[start] = 1
  queue[0] = start
  let tail = 1
  function add(index: number) {
    if (!pixels[index] || region[index]) return
    region[index] = 1
    queue[tail++] = index
  }
  for (let head = 0; head < tail; head++) {
    const index = queue[head]!
    if (index % width > 0) add(index - 1)
    if (index % width < width - 1) add(index + 1)
    if (index >= width) add(index - width)
    if (index < pixels.length - width) add(index + width)
  }
  if (!pixels.some((value, index) => value && !region[index])) return null
  for (let i = 0; i < tail; i++) pixels[queue[i]!] = 0
  return region
}

export function fillPolygonMask(
  pixels: Uint8Array,
  width: number,
  height: number,
  ring: number[],
  value: 0 | 1,
): boolean {
  if (ring.length < 6) return false
  const before = pixels.slice()
  paintRing(pixels, width, height, ring, value)
  for (let i = 0; i < pixels.length; i++) {
    if (pixels[i] !== before[i]) return true
  }
  return false
}

export function splitConnectedComponents(
  pixels: Uint8Array,
  width: number,
  height: number,
): Uint8Array[] {
  const total = width * height
  const visited = new Uint8Array(total)
  const queue = new Uint32Array(total)
  const components: Uint8Array[] = []
  for (let start = 0; start < total; start++) {
    if (!pixels[start] || visited[start]) continue
    const component = new Uint8Array(total)
    visited[start] = 1
    component[start] = 1
    queue[0] = start
    let tail = 1
    for (let head = 0; head < tail; head++) {
      const idx = queue[head]!
      const x = idx % width
      if (x > 0 && pixels[idx - 1] && !visited[idx - 1]) {
        visited[idx - 1] = 1; component[idx - 1] = 1; queue[tail++] = idx - 1
      }
      if (x < width - 1 && pixels[idx + 1] && !visited[idx + 1]) {
        visited[idx + 1] = 1; component[idx + 1] = 1; queue[tail++] = idx + 1
      }
      if (idx >= width && pixels[idx - width] && !visited[idx - width]) {
        visited[idx - width] = 1; component[idx - width] = 1; queue[tail++] = idx - width
      }
      if (idx < total - width && pixels[idx + width] && !visited[idx + width]) {
        visited[idx + width] = 1; component[idx + width] = 1; queue[tail++] = idx + width
      }
    }
    components.push(component)
  }
  return components
}

export function describeInstanceMask(
  object: AnnotationObject,
  width: number,
  height: number,
): InstanceMaskSummary {
  const total = width * height
  if (total <= 0) return { pixelCount: 0, ratio: 0, bbox: null, componentCount: 0 }
  const pixels = instancePixels(object, width, height)
  let pixelCount = 0
  let minX = width
  let minY = height
  let maxX = -1
  let maxY = -1
  for (let y = 0; y < height; y++) {
    const rowOffset = y * width
    for (let x = 0; x < width; x++) {
      if (!pixels[rowOffset + x]) continue
      pixelCount++
      if (x < minX) minX = x
      if (x > maxX) maxX = x
      if (y < minY) minY = y
      if (y > maxY) maxY = y
    }
  }
  if (!pixelCount) return { pixelCount: 0, ratio: 0, bbox: null, componentCount: 0 }
  // Fast 4-connected component count without allocating per-component Uint8Arrays
  const visited = new Uint8Array(total)
  const queue = new Uint32Array(pixelCount)
  let componentCount = 0
  for (let y = minY; y <= maxY; y++) {
    const rowOffset = y * width
    for (let x = minX; x <= maxX; x++) {
      const start = rowOffset + x
      if (!pixels[start] || visited[start]) continue
      componentCount++
      visited[start] = 1
      queue[0] = start
      let tail = 1
      for (let head = 0; head < tail; head++) {
        const idx = queue[head]!
        const cx = idx % width
        if (cx > 0 && pixels[idx - 1] && !visited[idx - 1]) { visited[idx - 1] = 1; queue[tail++] = idx - 1 }
        if (cx < width - 1 && pixels[idx + 1] && !visited[idx + 1]) { visited[idx + 1] = 1; queue[tail++] = idx + 1 }
        if (idx >= width && pixels[idx - width] && !visited[idx - width]) { visited[idx - width] = 1; queue[tail++] = idx - width }
        if (idx < total - width && pixels[idx + width] && !visited[idx + width]) { visited[idx + width] = 1; queue[tail++] = idx + width }
      }
    }
  }
  return {
    pixelCount,
    ratio: pixelCount / total,
    bbox: [minX, minY, maxX - minX + 1, maxY - minY + 1],
    componentCount,
  }
}

export function shiftInstanceRle(
  object: AnnotationObject,
  width: number,
  height: number,
  dx: number,
  dy: number,
): AnnotationObject {
  const total = width * height
  if (total <= 0 || !object.rle) return { ...object }
  const pixels = instancePixels(object, width, height)
  let minX = width
  let minY = height
  let maxX = -1
  let maxY = -1
  for (let y = 0; y < height; y++) {
    const rowOffset = y * width
    for (let x = 0; x < width; x++) {
      if (!pixels[rowOffset + x]) continue
      if (x < minX) minX = x
      if (x > maxX) maxX = x
      if (y < minY) minY = y
      if (y > maxY) maxY = y
    }
  }
  if (maxX < 0) return { ...object }
  const rawDx = Math.round(dx)
  const rawDy = Math.round(dy)
  const appliedDx = maxX + rawDx < width
    ? rawDx
    : minX - rawDx >= 0
      ? -rawDx
      : Math.max(-minX, Math.min(rawDx, width - 1 - maxX))
  const appliedDy = maxY + rawDy < height
    ? rawDy
    : minY - rawDy >= 0
      ? -rawDy
      : Math.max(-minY, Math.min(rawDy, height - 1 - maxY))
  if (appliedDx === 0 && appliedDy === 0) {
    return {
      ...object,
      rle: {
        size: [object.rle.size[0], object.rle.size[1]],
        counts: [...object.rle.counts],
      },
    }
  }
  const shifted = new Uint8Array(total)
  for (let y = minY; y <= maxY; y++) {
    const srcRow = y * width
    const dstRow = (y + appliedDy) * width
    for (let x = minX; x <= maxX; x++) {
      if (!pixels[srcRow + x]) continue
      const nx = x + appliedDx
      if (nx >= 0 && nx < width && y + appliedDy >= 0 && y + appliedDy < height) {
        shifted[dstRow + nx] = 1
      }
    }
  }
  return rasterInstance(object, shifted, width, height)
}
