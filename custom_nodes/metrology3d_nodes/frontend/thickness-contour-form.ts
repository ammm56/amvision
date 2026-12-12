import {object,vector,type Form} from './form'
import {newRegion,regionErrors} from './roi-region'
import {isThickness,sameThicknessEvaluation} from './thickness-form'
import type {ParameterEditorSources} from '@/workflows/workflow-editor/parameters/editor-context'

const id=(v:unknown)=>typeof v==='string'&&/^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$/.test(v)
const limit=(v:unknown)=>typeof v==='number'&&Number.isFinite(v)&&v>=0
export function newThicknessContourSource(evaluation:unknown):Form {
  const e=object(evaluation)
  return {thickness_item_id:'',frame_id:e.frame_id??'',length_unit:e.length_unit??null,direction:[null,null,null],seams:[]}
}
export function newThicknessSeam():Form {
  return {seam_id:'',left_window_id:'',right_window_id:'',region:newRegion(),max_datum_difference:null,max_half_height_difference:null}
}
export function thicknessContourIssues(value:unknown,evaluation:unknown):string[]{
  const p=object(value),e=object(evaluation),issues:string[]=[]
  if(Object.keys(p).some(k=>!['thickness_item_id','frame_id','length_unit','direction','seams','scalar'].includes(k)))issues.push('half height / fields')
  if(p.scalar!==undefined&&(!limit(object(p.scalar).max_half_height_residual)||Object.keys(object(p.scalar)).length!==1))issues.push('half height / residual limit')
  if(!id(p.thickness_item_id)||p.frame_id!==e.frame_id||p.length_unit!==e.length_unit)issues.push('half height / source')
  if(!vector(p.direction)||Math.abs(p.direction.reduce((s,v)=>s+v*v,0)-1)>1e-8)issues.push('half height / direction')
  if(!Array.isArray(p.seams)||p.seams.length>8191)return [...issues,'half height / seams']
  const seams=p.seams.map(object),ids=seams.map(s=>s.seam_id)
  if(new Set(ids).size!==ids.length)issues.push('half height / duplicate seam')
  for(const s of seams){
    if(!id(s.seam_id)||!id(s.left_window_id)||!id(s.right_window_id)||s.left_window_id===s.right_window_id||!limit(s.max_datum_difference)||!limit(s.max_half_height_difference))issues.push('half height / seam')
    issues.push(...regionErrors(s.region,e))
  }
  return issues
}
export function thicknessContourSources(sources:ParameterEditorSources):Form[]{
  return (sources.evidence??[]).filter(s=>s.nodeTypeId==='custom.metrology3d.measure-step'&&isThickness(s.parameters.settings)).map(s=>({...object(s.parameters.settings),nodeId:s.nodeId}))
}
export function thicknessContourConnections(p:Form,sources:ParameterEditorSources,zh:boolean):string[]{
  const source=object(object(p.method).source),issues:string[]=[]
  if(sources.pose?.length||sources.height_map?.length||sources.evidence?.length!==1||!sources.features?.length)issues.push(zh?'局部半高需同次厚度证据和各窗基准，不接受位姿或高度图':'Local half height requires thickness and window datums, not a pose or height map')
  const known=thicknessContourSources(sources)
  if(known.length){
    const selected=known.filter(s=>s.item_id===source.thickness_item_id)
    if(selected.length!==1)issues.push(zh?'厚度来源不存在或不唯一':'Thickness source is missing or ambiguous')
    else{
      const windows=Array.isArray(selected[0]!.windows)?selected[0]!.windows.map(object):[],seams=Array.isArray(source.seams)?source.seams.map(object):[]
      const bilateral=selected[0]!.kind==='bilateral-thickness',evaluation=object(object(windows[0]?.datum).evaluation)
      if(bilateral!==(source.scalar!==undefined))issues.push(zh?'半高方法必须与所连厚度方法一致':'Half-height method must match the connected thickness method')
      if(bilateral){
        const rows=evaluation.rotation,normal=Array.isArray(rows)?rows.map(r=>Array.isArray(r)?r[2]:null):[]
        if(JSON.stringify(source.direction)!==JSON.stringify(normal)||!sameThicknessEvaluation(p.evaluation,evaluation))issues.push(zh?'双侧半高必须使用厚度评价坐标及 +N 方向':'Bilateral half height requires the thickness evaluation and +N direction')
      }
      if(seams.length!==windows.length-1||seams.some((s,i)=>s.left_window_id!==windows[i]?.window_id||s.right_window_id!==windows[i+1]?.window_id))issues.push(zh?'检查带必须按顺序覆盖全部相邻窗界':'Check bands must cover all adjacent windows in order')
      if(!(sources.features??[]).some(s=>s.nodeId===selected[0]!.nodeId))issues.push(zh?'局部基准必须来自同一个厚度节点':'Window datums must come from the same thickness node')
    }
  }else if((sources.evidence??[]).some(s=>['custom.metrology3d.measure-step','custom.metrology3d.height-query'].includes(s.nodeTypeId)))issues.push(zh?'所连证据不是局部厚度':'Connected evidence is not local thickness')
  return issues
}
