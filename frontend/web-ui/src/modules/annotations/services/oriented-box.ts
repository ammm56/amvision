export type Box = [number, number, number, number]
export type Point = [number, number]

function rotate(x: number, y: number, degrees: number): Point {
  const angle = degrees * Math.PI / 180
  return [x * Math.cos(angle) - y * Math.sin(angle), x * Math.sin(angle) + y * Math.cos(angle)]
}

export function boxPoint([x,y,w,h]: Box, angle: number, dx: number, dy: number): Point {
  const [rx,ry] = rotate(dx, dy, angle)
  return [x+w/2+rx, y+h/2+ry]
}

export function boxCorners(box: Box, angle: number): Point[] {
  const w = box[2]/2, h = box[3]/2
  return [boxPoint(box,angle,-w,-h), boxPoint(box,angle,w,-h), boxPoint(box,angle,w,h), boxPoint(box,angle,-w,h)]
}

export function containsPoint([x,y,w,h]: Box, angle: number, point: Point) {
  const [dx,dy] = rotate(point[0]-x-w/2, point[1]-y-h/2, -angle)
  return Math.abs(dx)<=w/2 && Math.abs(dy)<=h/2
}

export function fitsImage(box: Box, angle: number, width: number, height: number) {
  return box[2]>0 && box[3]>0 && boxCorners(box,angle).every(([x,y]) =>
    x >= -0.001 && y >= -0.001 && x <= width+0.001 && y <= height+0.001)
}

export function resizeFromCorner(box: Box, angle: number, handle: number, point: Point): Box {
  const fixed = boxCorners(box,angle)[(handle+2)%4]!
  const [dx,dy] = rotate(point[0]-fixed[0], point[1]-fixed[1], -angle)
  const w=Math.abs(dx), h=Math.abs(dy)
  return [(fixed[0]+point[0]-w)/2,(fixed[1]+point[1]-h)/2,w,h]
}

export function translateBox(box: Box, angle: number, start: Point, point: Point, width: number, height: number): Box {
  const corners = boxCorners(box,angle)
  const xs = corners.map(([x])=>x), ys=corners.map(([,y])=>y)
  const dx = Math.max(-Math.min(...xs),Math.min(width-Math.max(...xs),point[0]-start[0]))
  const dy = Math.max(-Math.min(...ys),Math.min(height-Math.max(...ys),point[1]-start[1]))
  return [box[0]+dx,box[1]+dy,box[2],box[3]]
}
