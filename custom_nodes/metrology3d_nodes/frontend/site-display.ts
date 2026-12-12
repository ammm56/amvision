import type {ResultColumn} from '@/shared/ui/image-viewer/result-format'

/** 阵列输出的显示语义由节点包提供，不按工件名、表头文字或小数位猜单位。 */
export function siteGeometry(row:Record<string,unknown>|undefined) {
  const value=row?.site_geometry
  if(!value||typeof value!=='object'||Array.isArray(value))return null
  const geometry=value as Record<string,unknown>
  return geometry.format_id==='amvision.raster-site-display.v1'?geometry:null
}

export function siteDisplayColumns(columns:ResultColumn[],rows:Record<string,unknown>[]):ResultColumn[] {
  const unit=siteGeometry(rows[0])?.unit
  if(typeof unit!=='string'||!rows.every(row=>siteGeometry(row)?.unit===unit))return columns
  return columns.map(c=>{
    if(c.key==='estimate')return {...c,unit:unit+'3'}
    if(['H','dx','dy','evidence.max_gap'].includes(c.key))return {...c,unit}
    return c
  })
}
