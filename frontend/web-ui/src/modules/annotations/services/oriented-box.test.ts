import { expect, it } from 'vitest'
import { boxCorners, containsPoint, fitsImage, resizeFromCorner, translateBox, type Box } from './oriented-box'

it('moves a rotated rectangle against the real image boundary', () => {
  const box: Box = [20,25,60,10]
  const angle = 90
  expect(containsPoint(box,angle,[50,8])).toBe(true)
  expect(containsPoint(box,angle,[22,30])).toBe(false)
  const moved = translateBox(box,angle,[50,30],[0,0],100,100)
  expect(fitsImage(moved,angle,100,100)).toBe(true)
  expect(Math.min(...boxCorners(moved,angle).map(([x])=>x))).toBeCloseTo(0)
})

it('keeps the opposite rotated corner fixed when resizing', () => {
  const box: Box = [20,20,40,10]
  const fixed = boxCorners(box,30)[2]!
  const resized = resizeFromCorner(box,30,0,[8,7])
  const points = boxCorners(resized,30)
  expect(points[2]![0]).toBeCloseTo(fixed[0])
  expect(points[2]![1]).toBeCloseTo(fixed[1])
  expect(points[0]![0]).toBeCloseTo(8)
  expect(points[0]![1]).toBeCloseTo(7)
})
