import { expect, it } from 'vitest'
import type { AnnotationObject } from './annotation.service'
import {
  describeInstanceMask,
  fillPolygonMask,
  formatCoord,
  holesInside,
  instancePixels,
  rasterInstance,
  roundCoord,
  shiftInstanceRle,
  splitConnectedComponents,
  splitInstance,
} from './instance-mask'

const object: AnnotationObject = {
  id: 'defect', category_id: 7, bbox: null,
  polygons: [[1, 1, 8, 1, 8, 8, 1, 8], [10, 2, 13, 2, 13, 5, 10, 5]], holes: [[3, 3, 5, 3, 5, 5, 3, 5]],
  rle: null, keypoints: [], rotation: 0,
}

it('preserves separate regions and the hole through COCO column-major RLE', () => {
  const pixels = instancePixels(object, 15, 9)
  expect(pixels.reduce((sum, value) => sum + value)).toBe(54)
  expect(pixels[3*15+4]).toBe(0)
  expect(pixels[2*15+11]).toBe(1)
  expect(instancePixels(rasterInstance(object, pixels, 15, 9), 15, 9)).toEqual(pixels)
  expect(holesInside(object, 15, 9)).toBe(true)
  expect(holesInside({ ...object, holes: [[8, 3, 9, 3, 9, 5, 8, 5]] }, 15, 9)).toBe(false)
})

it('splits a disconnected region and combines both without losing pixels', () => {
  const original = instancePixels(object, 15, 9)
  const pixels = original.slice()
  const moved = splitInstance(pixels, 15, 9, [11, 2])!
  expect(moved.reduce((sum, value) => sum + value)).toBe(9)
  expect(pixels.reduce((sum, value) => sum + value)).toBe(45)
  expect(pixels.map((value, index) => value | moved[index]!)).toEqual(original)
  expect(splitInstance(pixels, 15, 9, [3, 2])).toBeNull()
})

it('rounds and formats coordinates strictly to 2 decimal places', () => {
  expect(roundCoord(87.73434448242188)).toBe(87.73)
  expect(roundCoord(138.99996948242188)).toBe(139)
  expect(roundCoord(-0)).toBe(0)
  expect(formatCoord(87.73434448242188)).toBe('87.73')
  expect(formatCoord(138.99996948242188)).toBe('139.00')
})

it('fills polygon lasso loops, splits all connected components, and describes RLE mask stats', () => {
  const pixels = new Uint8Array(20 * 20)
  expect(fillPolygonMask(pixels, 20, 20, [2, 2, 6, 2, 6, 6, 2, 6], 1)).toBe(true)
  expect(fillPolygonMask(pixels, 20, 20, [12, 12, 16, 12, 16, 16, 12, 16], 1)).toBe(true)
  const comps = splitConnectedComponents(pixels, 20, 20)
  expect(comps).toHaveLength(2)
  const rleObj = rasterInstance({ ...object, polygons: [], holes: [] }, pixels, 20, 20)
  const summary = describeInstanceMask(rleObj, 20, 20)
  expect(summary.pixelCount).toBe(32)
  expect(summary.componentCount).toBe(2)
  expect(summary.bbox).toEqual([2, 2, 14, 14])
  expect(summary.ratio).toBeCloseTo(32 / 400, 6)
})

it('shifts RLE masks cleanly within image bounds without losing pixels', () => {
  const pixels = new Uint8Array(20 * 20)
  fillPolygonMask(pixels, 20, 20, [2, 3, 6, 3, 6, 7, 2, 7], 1)
  const src = rasterInstance({ ...object, polygons: [], holes: [] }, pixels, 20, 20)
  const srcSummary = describeInstanceMask(src, 20, 20)

  const shifted = shiftInstanceRle(src, 20, 20, 5, 4)
  const shiftedSummary = describeInstanceMask(shifted, 20, 20)
  expect(shiftedSummary.pixelCount).toBe(srcSummary.pixelCount)
  expect(shiftedSummary.bbox).toEqual([7, 7, 4, 4])

  // Near right/bottom edge: should mirror shift (-dx/-dy) instead of clipping pixels
  const edgePixels = new Uint8Array(20 * 20)
  fillPolygonMask(edgePixels, 20, 20, [15, 15, 19, 15, 19, 19, 15, 19], 1)
  const edgeObj = rasterInstance({ ...object, polygons: [], holes: [] }, edgePixels, 20, 20)
  const edgeShifted = shiftInstanceRle(edgeObj, 20, 20, 6, 6)
  const edgeSummary = describeInstanceMask(edgeShifted, 20, 20)
  expect(edgeSummary.pixelCount).toBe(16)
  expect(edgeSummary.bbox).toEqual([9, 9, 4, 4])
})
