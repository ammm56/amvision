/** 分窗厚度只编辑已确认配方；统计和几何仍由既有后端内核执行。 */
import {normalizeLimitRule,limitRuleError} from '@/workflows/workflow-editor/parameters/limit-rules'
import {newRegion,regionErrors} from './roi-region'
import {newSettings,object,vector,geometryIssues,copy,type Form} from './form'
import {evaluationIssues,newEvaluation} from './evaluation-form'

const finite=(v:unknown):v is number=>typeof v==='number'&&Number.isFinite(v)
const id=(v:unknown)=>typeof v==='string'&&/^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$/.test(v)
export function thicknessSideMetrics(unit:string){return ['a','b'].flatMap(side=>['count','rms','max_residual'].map(name=>({item_id:`${side}_${name}`,unit:name==='count'?'1':unit})))}
export function isThickness(value:unknown):boolean{return ['local-thickness','bilateral-thickness'].includes(String(object(value).kind))}
export function sameThicknessEvaluation(a:unknown,b:unknown):boolean{return ['frame_id','length_unit','origin','rotation'].every(k=>JSON.stringify(object(a)[k])===JSON.stringify(object(b)[k]))}
export function newThicknessWindow(bilateral=false,referenceRules:unknown[]=[],evaluation:unknown={}):Form{
  const support=()=>({feature_id:'',u:null,support_radius:null,reference_policy:{kind:'measured-support'},quality_policy:{policy_id:'',policy_version:null,rules:copy(referenceRules)}})
  return {window_id:'',interval:[null,null],side_a:newRegion(),side_b:newRegion(),...(bilateral?{plane_fit_a:newSettings(true),plane_fit_b:newSettings(true),datum:{kind:'bilateral-tangent',evaluation:copy(evaluation),side_a:support(),side_b:support()}}:{plane_fit:newSettings(true)})}
}
export function newThickness(referenceRules:unknown[],bilateral=false,space:Form={}):Form{
  return {kind:bilateral?'bilateral-thickness':'local-thickness',item_id:'',frame_id:space.frame_id??'',length_unit:space.length_unit??null,core:newRegion(),core_statistic:'point-median',local_sampling:{kind:'core'},windows:[newThicknessWindow(bilateral,referenceRules,newEvaluation('configured',space))],...(!bilateral?{axis_origin:[null,null,null],axis_direction:[null,null,null],support_radius:null,reference_policy:{kind:'measured-support'},quality_policy:{policy_id:'',policy_version:null,rules:referenceRules}}:{}),side_quality_policy:{policy_id:'',policy_version:null,rules:thicknessSideMetrics('').map(normalizeLimitRule)}}
}
export function thicknessIssues(value:unknown):string[]{
  const p=object(value),issues:string[]=[],bilateral=p.kind==='bilateral-thickness'
  const fields=['kind','item_id','frame_id','length_unit','core','core_statistic','local_sampling','windows','side_quality_policy',...(!bilateral?['axis_origin','axis_direction','support_radius','reference_policy','quality_policy']:[])]
  if(p.core_statistic!==undefined&&!['point-median','raster-row-medians'].includes(String(p.core_statistic)))issues.push('core_statistic')
  if(Object.keys(p).some(k=>!fields.includes(k)))issues.push('thickness / fields')
  if(!id(p.item_id)||!id(p.frame_id)||!['m','mm','um'].includes(String(p.length_unit)))issues.push('item_id / frame_id / length_unit')
  if(!bilateral&&(!vector(p.axis_origin)||!vector(p.axis_direction)||Math.abs((p.axis_direction as number[]).reduce((a,b)=>a+b*b,0)-1)>1e-8))issues.push('axis / origin / unit direction')
  issues.push(...regionErrors(p.core,p).map(i=>`core / ${i}`))
  const sampling=object(p.local_sampling)
  if(sampling.kind==='region'){
    if(Object.keys(sampling).some(k=>!['kind','region'].includes(k)))issues.push('local_sampling / fields')
    issues.push(...regionErrors(sampling.region,p).map(i=>`local_sampling / ${i}`))
  }else if(sampling.kind!=='core'||Object.keys(sampling).length!==1)issues.push('local_sampling / kind')
  const windows=Array.isArray(p.windows)?p.windows.map(object):[]
  const planeKeys=bilateral?['plane_fit_a','plane_fit_b']:['plane_fit'],planeIds=windows.flatMap(w=>planeKeys.map(k=>object(w[k]).feature_id))
  if(!windows.length||windows.length>8192||new Set(windows.map(w=>w.window_id)).size!==windows.length||new Set(planeIds).size!==planeIds.length)issues.push('windows / unique IDs')
  for(const [index,w] of windows.entries()){
    const prefix=`${index+1}`,span=w.interval
    if(!id(w.window_id)||Object.keys(w).some(k=>!['window_id','interval','side_a','side_b',...planeKeys,...(bilateral?['datum']:[])].includes(k)))issues.push(`${prefix}: window / fields`)
    if(!Array.isArray(span)||span.length!==2||!span.every(finite)||span[0]>=span[1])issues.push(`${prefix}: interval`)
    if(index&&Array.isArray(span)&&(!Array.isArray(windows[index-1]!.interval)||(windows[index-1]!.interval as unknown[])[1]!==span[0]))issues.push(`${prefix}: intervals must meet without overlap or gap`)
    for(const side of ['side_a','side_b'])issues.push(...regionErrors(w[side],p).map(i=>`${prefix}: ${side} / ${i}`))
    const a=object(w.side_a).rois,b=object(w.side_b).rois
    if(Array.isArray(a)&&Array.isArray(b)&&a.some(x=>b.some(y=>object(x).roi_id===object(y).roi_id&&JSON.stringify(x)!==JSON.stringify(y))))issues.push(`${prefix}: conflicting ROI IDs`)
    for(const key of planeKeys){
      issues.push(...geometryIssues('fit-plane',w[key]).map(i=>`${prefix}: ${key} / ${i}`))
      const rules=object(object(w[key]).quality_policy).rules
      if(Array.isArray(rules)&&rules.map(normalizeLimitRule).some(r=>['rms','max_residual'].includes(r.item_id)&&r.unit!==p.length_unit))issues.push(`${prefix}: plane / unit`)
    }
    if(bilateral){
      const d=object(w.datum),e=object(d.evaluation),a=object(d.side_a),b=object(d.side_b)
      if(d.kind!=='bilateral-tangent'||Object.keys(d).some(k=>!['kind','evaluation','side_a','side_b'].includes(k)))issues.push(`${prefix}: datum / fields`)
      issues.push(...evaluationIssues(e,[]).map(i=>`${prefix}: ${i}`))
      if(e.frame_id!==p.frame_id||e.length_unit!==p.length_unit||!sameThicknessEvaluation(e,object(windows[0]!.datum).evaluation))issues.push(`${prefix}: shared evaluation`)
      if(!finite(a.u)||!finite(b.u)||!Number.isFinite(b.u-a.u)||b.u<=a.u)issues.push(`${prefix}: anchors / order`)
      for(const side of ['a','b']){
        const anchor=object(d[`side_${side}`]),plane=object(w[`plane_fit_${side}`])
        if(Object.keys(anchor).some(k=>!['feature_id','u','support_radius','reference_policy','quality_policy'].includes(k))||anchor.feature_id!==plane.feature_id||object(plane.algorithm).kind!=='svd')issues.push(`${prefix}: ${side} / full SVD binding`)
        issues.push(...supportIssues(anchor).map(i=>`${prefix}: ${side} / ${i}`))
      }
    }
  }
  if(!bilateral)issues.push(...supportIssues(p))
  const policy=object(p.side_quality_policy),rules=Array.isArray(policy.rules)?policy.rules.map(normalizeLimitRule):[],metrics=thicknessSideMetrics(String(p.length_unit)),byId=new Map(rules.map(r=>[r.item_id,r]))
  if(!id(policy.policy_id)||!Number.isSafeInteger(policy.policy_version)||Number(policy.policy_version)<1||rules.length!==6||byId.size!==6||rules.some(r=>limitRuleError(r)))issues.push('side_quality_policy')
  for(const metric of metrics){const r=byId.get(metric.item_id);if(!r||!r.required||!r.enabled||r.unit!==metric.unit||(metric.item_id.endsWith('_count')?r.lower===null||r.lower<1:r.upper===null||r.upper<0))issues.push(`side quality / ${metric.item_id}`)}
  return issues
}
function supportIssues(p:Form):string[]{
  const issues:string[]=[],reference=object(p.reference_policy)
  if(!finite(p.support_radius)||p.support_radius<=0)issues.push('support_radius')
  if(reference.kind==='plane-extension'){
    if(!finite(reference.max_extension_distance)||reference.max_extension_distance<=0||Object.keys(reference).length!==2)issues.push('reference_policy / extension')
  }else if(reference.kind!=='measured-support'||Object.keys(reference).length!==1)issues.push('reference_policy')
  return issues
}
