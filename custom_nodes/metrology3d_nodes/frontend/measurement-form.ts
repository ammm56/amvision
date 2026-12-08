/** M3.1 编辑校验只核对配方；完整点云计算仍由节点执行器负责。 */
import { normalizeLimitRule, limitRuleError } from '@/workflows/workflow-editor/parameters/limit-rules'
import type { RecipeValidator } from '@/workflows/workflow-editor/parameters/recipe-validation'
import type { NumericItemProvider } from '@/workflows/workflow-editor/parameters/static-numeric-items'
import { geometryIssues, newSettings, object, vector, type Form } from './form'
import {thicknessIssues,isThickness} from './thickness-form'

export const quantileMethods = ['inverted_cdf','averaged_inverted_cdf','closest_observation','interpolated_inverted_cdf','hazen','weibull','linear','median_unbiased','normal_unbiased','lower','higher','midpoint','nearest']
const finite = (v:unknown):v is number => typeof v==='number'&&Number.isFinite(v)
const id = (v:unknown) => typeof v==='string'&&/^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$/.test(v)
const unit = (v:unknown) => vector(v)&&Math.abs(v.reduce((a,b)=>a+b*b,0)-1)<=1e-8
export function measurementMetrics(statistic:boolean, lengthUnit:string) {
  return ['reference','target'].flatMap(side=>(statistic?['count','std']:['count','covered','direction_cosine','nearest_distance','triangle_edge','max_residual']).map(key=>({item_id:`${side}_${key}`,unit:['count','covered','direction_cosine'].includes(key)?'1':lengthUnit})))
}
export function newMeasurementQuery(kind='configured'):Form {
  return kind==='pose-uv'?{kind,pose_id:'',target_frame_id:'',uv:[null,null]}:{kind:'configured',query_position:[null,null,null],direction:[null,null,null]}
}
export function newMeasurementMode(statistic=false):Form {
  const quality_policy = {policy_id:'',policy_version:null,rules:measurementMetrics(statistic,'').map(normalizeLimitRule)}
  return statistic?{kind:'roi-statistic',origin:[null,null,null],direction:[null,null,null],statistic:{kind:'mean'},quality_policy}:{kind:'directional-planes',reference_feature_id:'',target_feature_id:'',query:newMeasurementQuery(),support_radius:null,reference_policy:{kind:'measured-support'},quality_policy}
}
export function newReferenceMeasurement():Form {
  const {kind:_,target_feature_id:__,query:___,...row}=newMeasurementMode()
  return {item_id:'',...row}
}
export function expandedStepMeasurements(value:unknown):Form[] {
  const p=object(value),m=object(p.mode)
  if(m.kind!=='directional-references')return [p]
  return (Array.isArray(m.items)?m.items:[]).map(value=>{
    const {item_id,...row}=object(value)
    return {item_id,frame_id:p.frame_id,length_unit:p.length_unit,mode:{...row,kind:'directional-planes',target_feature_id:m.target_feature_id,query:m.query}}
  })
}
export function newMeasurement(height:boolean):Form {
  const {kind:_,target_feature_id:__,...directional}=newMeasurementMode()
  return {item_id:'',frame_id:'',length_unit:null,...(height?{...directional,search_radius:null,search_interval:[null,null],plane_fit:newSettings(true)}:{mode:newMeasurementMode()})}
}
export function measurementIssues(height:boolean, value:unknown):string[] {
  const p=object(value),s=height?p:object(p.mode),stat=s.kind==='roi-statistic',issues:string[]=[]
  if(!height&&isThickness(p)){
    const policies=p.kind==='bilateral-thickness'?(Array.isArray(p.windows)?p.windows:[]).flatMap(w=>['side_a','side_b'].map(s=>object(object(object(w).datum)[s]).quality_policy)):[p.quality_policy]
    return [...thicknessIssues(p),...policies.flatMap(q=>measurementPolicyIssues(q,measurementMetrics(false,String(p.length_unit)).filter(m=>m.item_id.startsWith('reference_'))))]
  }
  if(!height&&s.kind==='directional-references'){
    const rows=expandedStepMeasurements(p),ids=rows.map(r=>r.item_id)
    if(!rows.length||rows.length>8192||new Set(ids).size!==ids.length)issues.push('items / unique IDs')
    if(Object.keys(p).some(k=>!['frame_id','length_unit','mode'].includes(k))||Object.keys(s).some(k=>!['kind','target_feature_id','query','items'].includes(k)))issues.push('mode / fields')
    if(Array.isArray(s.items)&&s.items.some(row=>Object.keys(object(row)).some(k=>!['item_id','reference_feature_id','support_radius','reference_policy','quality_policy'].includes(k))))issues.push('items / fields')
    for(const [index,row] of rows.entries())issues.push(...measurementIssues(false,row).map(issue=>`${index+1}: ${issue}`))
    return issues
  }
  if(!id(p.item_id)||!id(p.frame_id)||!['m','mm','um'].includes(String(p.length_unit)))issues.push('item_id / frame_id / length_unit')
  if(!height&&!['directional-planes','roi-statistic'].includes(String(s.kind)))issues.push('mode')
  if(stat){
    if(!unit(s.direction))issues.push('direction')
    if('query' in s)issues.push('query')
    if('reference_policy' in s)issues.push('reference_policy')
    const method=object(s.statistic)
    if(!vector(s.origin))issues.push('origin')
    if(method.kind==='quantile'){
      if(!finite(method.probability)||method.probability<0||method.probability>1||!quantileMethods.includes(String(method.method)))issues.push('quantile')
    }else if(!['mean','median'].includes(String(method.kind)))issues.push('statistic')
  }else{
    const policy=object(s.reference_policy)
    if(policy.kind==='plane-extension'){
      if(!finite(policy.max_extension_distance)||policy.max_extension_distance<=0)issues.push('reference_policy / max_extension_distance')
    }else if(policy.kind!=='measured-support'||Object.keys(policy).length!==1)issues.push('reference_policy')
    const query=object(s.query)
    if('direction' in s||'query_position' in s)issues.push('query / obsolete fields')
    if(query.kind==='configured'){
      if(!vector(query.query_position)||!unit(query.direction)||Object.keys(query).length!==3)issues.push('query / position / direction')
    }else if(query.kind==='pose-uv'){
      if(!id(query.pose_id)||!id(query.target_frame_id)||query.target_frame_id===p.frame_id||!Array.isArray(query.uv)||query.uv.length!==2||!query.uv.every(finite)||Object.keys(query).length!==4)issues.push('query / pose / U/V')
    }else issues.push('query / source')
    if(!finite(s.support_radius)||s.support_radius<=0)issues.push('support_radius')
    if(!id(s.reference_feature_id)||!height&&(!id(s.target_feature_id)||s.reference_feature_id===s.target_feature_id))issues.push('feature IDs')
  }
  if(height){
    if(!finite(p.search_radius)||p.search_radius<=0||!Array.isArray(p.search_interval)||p.search_interval.length!==2||!p.search_interval.every(finite)||p.search_interval[0]>=p.search_interval[1])issues.push('search_radius / search_interval')
    issues.push(...geometryIssues('fit-plane',p.plane_fit).map(i=>`plane_fit / ${i}`))
    if(object(p.plane_fit).feature_id===p.reference_feature_id)issues.push('plane_fit / feature_id')
    const rules=object(object(p.plane_fit).quality_policy).rules
    if(Array.isArray(rules)&&rules.map(normalizeLimitRule).some(r=>['rms','max_residual'].includes(r.item_id)&&r.unit!==p.length_unit))issues.push('plane_fit / unit')
  }
  issues.push(...measurementPolicyIssues(s.quality_policy,measurementMetrics(stat,String(p.length_unit)),stat))
  return issues
}
export function measurementPolicyIssues(value:unknown,metrics:{item_id:string;unit:string}[],stat=false):string[]{
  const issues:string[]=[],q=object(value),rules=Array.isArray(q.rules)?q.rules.map(normalizeLimitRule):[],byId=new Map(rules.map(r=>[r.item_id,r]))
  if(!id(q.policy_id)||!Number.isSafeInteger(q.policy_version)||Number(q.policy_version)<1)issues.push('quality_policy / identity')
  if(rules.length!==metrics.length||byId.size!==rules.length||rules.some(r=>limitRuleError(r)))issues.push('quality_policy / rules')
  for(const m of metrics){const r=byId.get(m.item_id)
    if(!r||!r.enabled||!r.required||r.unit!==m.unit){issues.push(`quality / ${m.item_id}`);continue}
    if(m.item_id.endsWith('_count')?(r.lower===null||r.lower<(stat?1:3)):m.item_id.endsWith('_covered')?(r.lower!==1||!r.include_lower):m.item_id.endsWith('_cosine')?(r.lower===null||r.lower<=0||r.lower>1):(r.upper===null||r.upper<0))issues.push(`quality / ${m.item_id} / bound`)
  }
  return issues
}
export const measurementNumericItems:NumericItemProvider=source=>{
  const p=object(source.parameters.settings)
  if(object(p.mode).kind==='directional-references'){
    const rows=expandedStepMeasurements(p)
    return rows.length&&new Set(rows.map(r=>r.item_id)).size===rows.length&&rows.every(r=>id(r.item_id))&&['m','mm','um'].includes(String(p.length_unit))?rows.map(r=>({item_id:String(r.item_id),unit:String(p.length_unit)})):null
  }
  return id(p.item_id)&&['m','mm','um'].includes(String(p.length_unit))?[{item_id:String(p.item_id),unit:String(p.length_unit)}]:null
}
export const measurementRecipeValidator:RecipeValidator=(node,sources,zh)=>{
  const height=node.node_type_id.endsWith('height-query'),p=object(node.parameters.settings),s=height?p:object(p.mode),stat=s.kind==='roi-statistic'
  if(!height&&isThickness(p))return [...measurementIssues(false,p),...((sources.target??[]).length!==1||['features','reference','pose'].some(k=>sources[k]?.length)?[zh?'局部厚度仅连接 target 完整实测点云':'Local thickness requires only one target cloud input']:[])]
  if(!height&&s.kind==='directional-references')return [...new Set([...measurementIssues(false,p),...expandedStepMeasurements(p).flatMap(settings=>measurementRecipeValidator({...node,parameters:{...node.parameters,settings}},sources,zh))])]
  const issues=measurementIssues(height,p)
  const query=object(s.query),poses=sources.pose??[]
  if(stat||query.kind==='configured'){
    if(poses.length)issues.push(zh?'当前测量来源不能连接位姿端口':'This measurement source cannot connect a pose')
  }else if(query.kind==='pose-uv'){
    if(poses.length!==1)issues.push(zh?'基准坐标查询需要连接一个本次位姿':'Datum queries require one current pose input')
    else if(['custom.metrology3d.build-frame','custom.metrology3d.register-cloud'].includes(poses[0]!.nodeTypeId)){
      const source=object(poses[0]!.parameters.settings)
      if(query.pose_id!==source.pose_id||query.target_frame_id!==source.target_frame_id)issues.push(zh?'位姿 ID 或基准坐标与连接不一致':'Pose ID or datum frame differs from the connected input')
    }else if(['custom.metrology3d.invert-pose','custom.metrology3d.compose-pose'].includes(poses[0]!.nodeTypeId)){
      if(query.pose_id!==object(poses[0]!.parameters.settings).pose_id)issues.push(zh?'位姿 ID 与连接不一致':'Pose ID differs from the connected input')
    }
  }
  if(stat&&(sources.features?.length||!sources.reference?.length||!sources.target?.length)||!stat&&(sources.reference?.length||sources.target?.length||!sources.features?.length))issues.push(zh?'测量模式与输入连接不一致':'Measurement mode and input connections do not match')
  const features=sources.features??[]
  if(!stat&&features.length&&features.every(f=>['custom.metrology3d.fit-plane','custom.metrology3d.height-query'].includes(f.nodeTypeId))){
    const ids=features.map(f=>object(f.nodeTypeId.endsWith('height-query')?object(f.parameters.settings).plane_fit:f.parameters.settings).feature_id)
    const selected=height?[s.reference_feature_id]:[s.reference_feature_id,s.target_feature_id]
    if(new Set(ids).size!==ids.length||selected.some(i=>!ids.includes(i)))issues.push(zh?'平面特征 ID 重复或缺失':'Plane feature IDs are duplicated or missing')
  }
  return issues
}
