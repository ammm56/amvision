import type { AnnotationObject } from './annotation.service'

/**
 * 将扁平多边形坐标 `[x0, y0, x1, y1, ...]` 格式化为 SVG `points` 属性字符串。
 */
export function polygonPoints(flat: number[]): string {
  const pts: string[] = []
  for (let i = 0; i + 1 < flat.length; i += 2) {
    pts.push(`${flat[i]},${flat[i + 1]}`)
  }
  return pts.join(' ')
}

/**
 * 根据旋转框中心生成 SVG `rotate(...)` 变换表达式；角度为 0 时返回 undefined。
 */
export function obbTransform(obj: AnnotationObject): string | undefined {
  if (!obj.bbox || !obj.rotation) return undefined
  const cx = obj.bbox[0] + obj.bbox[2] / 2
  const cy = obj.bbox[1] + obj.bbox[3] / 2
  return `rotate(${obj.rotation} ${cx} ${cy})`
}

/**
 * 计算候选角标文字的左上角锚点坐标（优先边界框，其次首条轮廓外包左上角）。
 */
export function candidateAnchor(obj: AnnotationObject): [number, number] | null {
  if (obj.bbox) return [obj.bbox[0], obj.bbox[1]]
  const ring = obj.polygons?.[0]
  if (!ring || ring.length < 2) return null
  let minX = ring[0]
  let minY = ring[1]
  for (let i = 2; i + 1 < ring.length; i += 2) {
    if (ring[i] < minX) minX = ring[i]
    if (ring[i + 1] < minY) minY = ring[i + 1]
  }
  return [minX, minY]
}
