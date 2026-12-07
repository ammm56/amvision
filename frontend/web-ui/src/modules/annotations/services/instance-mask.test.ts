import { expect, it } from 'vitest'
import type { AnnotationObject } from './annotation.service'
import { holesInside, instancePixels, rasterInstance, splitInstance } from './instance-mask'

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
