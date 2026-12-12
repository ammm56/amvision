/** 只解释后端声明的方法和原因，不推断精度或产品判定。 */
import {object} from './preview-data'
import type {MeasurementDisplay} from './measurement-display'
import {relationMethod} from './relation-display'
export function thicknessStatisticLabel(statistic:unknown,zh:boolean):string {
  return statistic==='raster-row-medians'
    ?(zh?'原栅格逐行中位数，再取中位数':'Median of original raster row medians')
    :(zh?'全核心点精确中位厚度':'exact median of all core points')
}
export function measurementMethod(item:MeasurementDisplay,zh:boolean):string {
  if(item.kind==='measure-thickness'){
    const p=object(item.method.parameters)
    const datum=p.kind==='bilateral-thickness'?(zh?'双侧局部切平面':'Bilateral local tangent datum'):(zh?'分窗局部基准':'Local window datums')
    return datum+' · '+thicknessStatisticLabel(p.core_statistic,zh)
  }
  if(item.kind==='measure-deviation')return zh?'完整目标到基准平面的有符号法向偏差':'Signed normal deviation of complete target from datum plane'
  if(item.kind==='height-query')return zh?'局部实测面高度':'Local measured-surface height'
  if(item.kind==='measure-edge-pair')return zh?'有限边段方向间距':'Directional distance of finite edges'
  const p=object(item.method.parameters)
  if(item.kind==='measure-relation')return relationMethod(p,zh)
  if(item.kind==='measure-arc')return object(p.mode).kind==='continuous-arc'
    ?(zh?'连续实测开弧 · 圆模型量值':'Continuous measured open arc · circle-model quantities')
    :(zh?'实测支持角区并集 · 缺口不连接':'Measured angular union · gaps remain open')
  if(item.kind==='measure-hole')return p.target_kind==='open-arc'
    ?(zh?'部分实测圆弧估计':'Measured partial-arc estimate')
    :(zh?'实测闭合孔拟合':'Measured closed-hole fit')
  if(item.kind==='measure-extents')return object(p.mode).kind==='robust-profile-spans'
    ?(zh?'可见包络 · 稳健剖面跨度':'Visible envelope · robust profile spans')
    :object(p.mode).kind==='minimum-area-rectangle'?(zh?'最小面积矩形':'Minimum-area rectangle'):(zh?'投影包络跨度':'Projected envelope spans')
  return object(p.mode).kind==='roi-statistic'?(zh?'区域统计差':'ROI statistic difference'):(zh?'两平面同线测距':'Collinear plane distance')
}
export function measurementReason(reason:string|null,zh:boolean):string {
  if(!reason)return ''
  const match=/^(reference|target)_(no_intersection|target_ambiguous)$/.exec(reason)
  if(match){
    const side=match[1]==='reference'?(zh?'参考侧':'Reference side'):(zh?'目标侧':'Target side')
    const detail=match[2]==='no_intersection'?(zh?'未取得截线':'no intersection'):(zh?'存在多条候选边':'multiple candidate edges')
    return `${side}: ${detail} (${reason})`
  }
  if(reason==='invalid_thickness_source')return zh?'厚度来源无效，不能确定半高边界 (invalid_thickness_source)':'Invalid thickness source; the half-height boundary is unavailable (invalid_thickness_source)'
  if(reason==='target_not_found')return zh?'没有符合目标条件的实测边界 (target_not_found)':'No measured boundary matches the target (target_not_found)'
  if(reason==='normal_direction_ambiguous')return zh?'基准法向正方向无法确定 (normal_direction_ambiguous)':'Datum normal direction is ambiguous (normal_direction_ambiguous)'
  if(reason==='geometry_quality_failed')return zh?'几何质量条件未通过 (geometry_quality_failed)':'Geometry quality conditions failed (geometry_quality_failed)'
  if(reason==='invalid_bilateral_reference')return zh?'双侧基准平面不可用 (invalid_bilateral_reference)':'Bilateral datum plane unavailable (invalid_bilateral_reference)'
  if(reason==='bilateral_direction_failed')return zh?'双侧基准评价方向未通过 (bilateral_direction_failed)':'Bilateral evaluation direction failed (bilateral_direction_failed)'
  const deviation:Record<string,string>={target_support_failed:'完整目标未全部满足支持条件',target_unavailable:'目标点云不可用',empty_target:'目标点云为空',reference_unavailable:'基准平面不可用',target_outside_windows:'核心点超出评价窗口',window_measurement_failed:'必需窗口测量未全部通过',reference_sides_quality_failed:'双侧基准支持质量未通过',empty_target_window:'评价窗口内没有目标点'}
  if(zh&&deviation[reason])return `${deviation[reason]} (${reason})`
  const labels:Record<string,string>={outside_support:'查询位置不在实测支持内',query_pose_unavailable:'本次基准坐标不可用',reference_extension_limit_exceeded:'基准延伸超过上限',quality_failed:'几何质量条件未通过',requires_single_open_segment:'连续开弧必须选择一条开放实测段',requires_open_sweep:'连续开弧不能覆盖整周',angular_support_gap:'实测相邻点角步超限',nonmonotonic_arc:'实测段存在角度回折或无有效转角',overlapping_arc:'实测段重复绕圈',incomplete_closed_arc:'闭合拓扑未形成完整单周',degenerate_arc_edge:'实测边存在重复端点'}
  return zh&&labels[reason]?`${labels[reason]} (${reason})`:reason
}
