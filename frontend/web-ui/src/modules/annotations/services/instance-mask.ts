import type { AnnotationObject } from './annotation.service'

export type InstancePoint = [number, number]
export type InstanceVertex = { hole: boolean; ring: number; index: number }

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
