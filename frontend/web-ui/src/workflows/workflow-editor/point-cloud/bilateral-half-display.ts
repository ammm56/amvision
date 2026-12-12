/** 双侧构造和原像素证据严格读取；不以几何平面代替插值基准。 */
import {object} from './preview-data'
import {halfHeightWindows} from './thickness-display'
const count=(v:unknown):v is number=>typeof v==='number'&&Number.isSafeInteger(v)&&v>=0
const finite=(v:unknown):v is number=>typeof v==='number'&&Number.isFinite(v)
function require(v:unknown):asserts v {if(!v)throw new Error('cloud_preview_invalid')}
const emptyReasons=new Set(['no_surface','no_intersection'])
const earlyReasons=new Set(['degenerate_surface','coplanar_region','unresolved_intersection','degenerate_intersection','invalid_bilateral_reference','bilateral_direction_failed','half_height_vertex_support_failed'])
const joinReasons=new Set(['no_intersection','no_continuous_intersection','ambiguous_window_intersection','degenerate_intersection'])

export function validateBilateralHalf(e:Record<string,unknown>,p:Record<string,unknown>,item:Record<string,unknown>):void {
  const source=object(object(item.method).parameters),scalar=object(p.scalar),windows=halfHeightWindows(item),configured=source.windows as unknown[]
  require(finite(scalar.max_half_height_residual)&&scalar.max_half_height_residual>=0)
  const limit=scalar.max_half_height_residual
  require(Array.isArray(e.planes)&&e.planes.length===0&&Array.isArray(e.bilateral)&&e.bilateral.length===windows.length)
  const evaluation=object(object(object(configured[0]).datum).evaluation),rotation=evaluation.rotation as number[][]
  require(Array.isArray(p.direction)&&p.direction.length===3&&p.direction.every((v,i)=>v===rotation[i]?.[2]))
  e.bilateral.forEach((raw,i)=>{
    const half=object(raw),w=object(windows[i]),config=object(configured[i])
    require(half.window_id===w.window_id&&half.side_a_feature_id===object(config.plane_fit_a).feature_id&&half.side_b_feature_id===object(config.plane_fit_b).feature_id)
    require(half.half_thickness===(w.valid?Number(w.diagnostic_median)/2:null))
    require(!Object.hasOwn(half,'geometry'))
  })
  if(e.intersection===undefined||e.intersection===null)return
  const intersection=object(e.intersection),total=Number(object(item.input).source_point_count)
  require(e.valid===true&&Array.isArray(intersection.windows)&&intersection.windows.length===windows.length)
  require(count(intersection.candidate_edge_count)&&count(intersection.unjoined_edge_count)&&intersection.unjoined_edge_count<=intersection.candidate_edge_count)
  function edge(value:unknown,exists:boolean){
    if(!exists){require(value===null);return}
    const v=object(value)
    require(Array.isArray(v.source_indices)&&v.source_indices.length===2&&v.source_indices.every(i=>count(i)&&i<total))
    require(Array.isArray(v.weights)&&v.weights.length===2&&v.weights.every(i=>finite(i)&&i>=0&&i<=1)&&Math.abs(Number(v.weights[0])+Number(v.weights[1])-1)<=1e-12)
  }
  let stopped:unknown=null,hasCandidate=false
  intersection.windows.forEach((raw,i)=>{
    const w=object(raw),n=w.candidate_count,c=w.checked_count,f=w.failed_support_count,r=w.reason
    require(w.window_id===object(windows[i]).window_id&&typeof w.executed==='boolean')
    require(count(n)&&count(c)&&count(f)&&Math.max(c,f)<=n)
    require(c?finite(w.max_half_height_residual)&&w.max_half_height_residual>=0:w.max_half_height_residual===null)
    edge(w.residual_edge,!!c);edge(w.failed_edge,!!f)
    require(r==='half_height_vertex_support_failed'?count(w.failed_source_index)&&w.failed_source_index<total:w.failed_source_index===null)
    if(stopped!==null)require(!w.executed)
    else require(w.executed)
    if(!w.executed){require(r===null&&n===0&&c===0&&f===0);return}
    hasCandidate ||= n>0
    if(r===null||r==='half_height_residual_exceeded'){
      require(n>0&&c===n&&f===0)
      require(r===(Number(w.max_half_height_residual)>limit?'half_height_residual_exceeded':null))
    }else if(r==='half_height_intersection_support_failed')require(f>0&&c+f>=n)
    else require((emptyReasons.has(String(r))||earlyReasons.has(String(r)))&&n===0&&c===0&&f===0)
    if(r!==null&&!emptyReasons.has(String(r)))stopped=r
  })
  require(stopped!==null?intersection.reason===stopped:intersection.reason===null||joinReasons.has(String(intersection.reason)))
  if(intersection.reason===null)require(intersection.candidate_edge_count>0&&hasCandidate)
}
