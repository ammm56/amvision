/** 边界保留原厚度观测；显式保存后的历史证据不冒充新的测量。 */
import {object} from './preview-data'
import {validateThickness,halfHeightWindows,halfHeightValid} from './thickness-display'
import {validateBilateralHalf} from './bilateral-half-display'
const count=(v:unknown):v is number=>typeof v==='number'&&Number.isSafeInteger(v)&&v>=0
const finite=(v:unknown):v is number=>typeof v==='number'&&Number.isFinite(v)
function require(v:unknown):asserts v {if(!v)throw new Error('cloud_preview_invalid')}
function same(a:unknown,b:unknown):boolean {
  if(a===b)return true
  if(!a||!b||typeof a!=='object'||typeof b!=='object'||Array.isArray(a)!==Array.isArray(b))return false
  const x=a as Record<string,unknown>,y=b as Record<string,unknown>,keys=Object.keys(x)
  return keys.length===Object.keys(y).length&&keys.every(k=>Object.hasOwn(y,k)&&same(x[k],y[k]))
}
export function validateThicknessContour(resolution:Record<string,unknown>,parameters:Record<string,unknown>):void {
  const method=object(parameters.method),raw=resolution.thickness
  if(method.kind!=='local-half-height'){require(raw===undefined||raw===null);return}
  const e=object(raw),p=object(e.parameters),item=object(e.thickness),q=object(object(item.quality).metrics)
  const bilateral=object(object(item.method).parameters).kind==='bilateral-thickness'
  require(bilateral||object(object(item.method).parameters).kind==='local-thickness')
  require(e.format_id==='amvision.thickness-contour.v1'&&p.thickness_item_id===item.item_id&&q.observation_id===resolution.observation_id)
  require(same(p,method.source)&&resolution.reason===e.reason)
  validateThickness(item,item.geometry===null?null:object(item.geometry),{spatial:{frame_id:p.frame_id,length_unit:p.length_unit},observation_id:resolution.observation_id})
  if(bilateral)validateBilateralHalf(e,p,item)
  else {
  require(p.scalar===undefined||p.scalar===null)
  require((e.bilateral===undefined||Array.isArray(e.bilateral)&&e.bilateral.length===0)&&(e.intersection===undefined||e.intersection===null))
  require(Array.isArray(e.planes)&&Array.isArray(item.windows)&&e.planes.length===item.windows.length)
  e.planes.forEach((raw,i)=>{const half=object(raw),w=object(halfHeightWindows(item)[i]),plane=object(object(w.reference).plane)
    require(half.window_id===w.window_id&&half.feature_id===object(object(plane.method).parameters).feature_id)
    if(w.valid){require(finite(half.height)&&half.height===Number(w.diagnostic_median)/2);const g=object(half.geometry),geometry=object(plane.geometry);require(same(g.normal,geometry.normal)&&g.offset===Number(geometry.offset)-half.height)}
    else require(half.height===null&&half.geometry===null)
  })
  }
  require(Array.isArray(item.windows))
  require(Array.isArray(e.seams)&&Array.isArray(p.seams)&&e.seams.length===p.seams.length&&e.seams.length===item.windows.length-1)
  const sourceValid=halfHeightValid(item)
  let valid=sourceValid
  e.seams.forEach((raw,i)=>{const s=object(raw),c=object((p.seams as unknown[])[i]),w=item.windows as unknown[]
    require(s.seam_id===c.seam_id&&c.left_window_id===object(w[i]).window_id&&c.right_window_id===object(w[i+1]).window_id)
    require(['support_count','left_count','right_count','comparable_count','failed_support_count'].every(k=>count(s[k])))
    const total=Number(s.support_count),comp=Number(s.comparable_count),failed=Number(s.failed_support_count)
    require(comp<=total&&failed<=total&&total<=Number(object(item.input).point_count))
    if(sourceValid)require(Number(s.left_count)+Number(s.right_count)===total&&comp+failed>=total)
    else require(Number(s.left_count)+Number(s.right_count)+comp+failed===0)
    for(const [difference,index] of [['datum_difference','datum_source_index'],['half_height_difference','half_height_source_index']])require(comp?finite(s[difference!])&&Number(s[difference!])>=0&&count(s[index!])&&Number(s[index!])<Number(object(item.input).source_point_count):s[difference!]===null&&s[index!]===null)
    require(failed?count(s.first_failed_source_index)&&s.first_failed_source_index<Number(object(item.input).source_point_count):s.first_failed_source_index===null)
    const reason=!sourceValid?'invalid_thickness_source':!total?'empty_seam_support':!s.left_count||!s.right_count?'seam_band_missing_side':failed||comp!==total?'seam_support_failed':Number(s.datum_difference)>Number(c.max_datum_difference)?'datum_seam_difference':Number(s.half_height_difference)>Number(c.max_half_height_difference)?'half_height_seam_difference':null
    require(s.reason===reason&&s.valid===(reason===null));valid&&=reason===null
  })
  require(e.valid===valid&&e.reason===(valid?null:sourceValid?'window_seam_failed':'invalid_thickness_source'))
}
