/** 厚度显示只校验完整证据结构，不在浏览器拟面或重算中位数。 */
import {object} from './preview-data'

const statusNames=['covered','extended','invalid_target','invalid_reference','outside_support','support_quality_failed','extension_limit_exceeded'] as const
const count=(value:unknown):value is number=>typeof value==='number'&&Number.isSafeInteger(value)&&value>=0
const finite=(value:unknown):value is number=>typeof value==='number'&&Number.isFinite(value)
const point=(value:unknown)=>Array.isArray(value)&&value.length===3&&value.every(finite)
const same=(a:unknown,b:unknown)=>JSON.stringify(a)===JSON.stringify(b)
function require(value:unknown):asserts value {if(!value)throw new Error('cloud_preview_invalid')}

export function validateThickness(item:Record<string,unknown>,geometry:Record<string,unknown>|null,payload:Record<string,unknown>):void {
  const p=object(object(item.method).parameters),spatial=object(payload.spatial),input=object(item.input)
  const bilateral=p.kind==='bilateral-thickness'
  require(p.core_statistic===undefined||p.core_statistic==='point-median'||p.core_statistic==='raster-row-medians')
  require((bilateral||p.kind==='local-thickness')&&p.item_id===item.item_id&&p.frame_id===spatial.frame_id&&p.length_unit===spatial.length_unit)
  if(!bilateral)require(point(p.axis_origin)&&point(p.axis_direction))
  const separated=object(p.local_sampling).kind==='region'
  require(separated||object(p.local_sampling).kind==='core')
  require(separated?item.local_sampling!==null&&typeof item.local_sampling==='object':item.local_sampling===null)
  const valid=validatePopulation(item,p,input,payload,separated)
  if(separated){
    const local=object(item.local_sampling)
    validatePopulation(local,p,input,payload,false)
    ;(item.windows as unknown[]).forEach((raw,i)=>{
      const a=object(raw),b=object((local.windows as unknown[])[i])
      for(const key of ['reference','side_a','side_b','side_quality'])require(same(a[key],b[key]))
    })
  }
  require(item.value===(valid?item.diagnostic_median:null))
  const e=bilateral?object(object(object((p.windows as unknown[])[0]).datum).evaluation):null
  const origin=e?e.origin:p.axis_origin,direction=e?(e.rotation as number[][]).map(row=>row[1]):p.axis_direction
  if(valid)require(geometry?.kind==='window-statistic'&&geometry.endpoints===null&&same(geometry.origin,origin)&&same(geometry.direction,direction))
  else require(geometry===null)
}

export function halfHeightWindows(item:Record<string,unknown>):unknown[]{return (item.local_sampling===null?item.windows:object(item.local_sampling).windows) as unknown[]}
export function halfHeightValid(item:Record<string,unknown>):boolean{return item.valid===true&&(item.local_sampling===null||object(item.local_sampling).valid===true)}

function validatePopulation(item:Record<string,unknown>,p:Record<string,unknown>,input:Record<string,unknown>,payload:Record<string,unknown>,allowEmpty:boolean):boolean {
  const bilateral=p.kind==='bilateral-thickness'
  require(Array.isArray(p.windows)&&Array.isArray(item.windows)&&item.windows.length>0&&item.windows.length<=8192&&item.windows.length===p.windows.length)
  require(Array.isArray(item.support)&&item.support.length===1)
  const core=object(item.support[0]),ready=input.point_count!==null
  require(core.role==='target'&&core.plane===null&&core.statistic===null&&core.coverage===null&&core.extension===null)
  require(ready?(count(input.point_count)&&count(input.source_point_count)&&input.point_count<=input.source_point_count&&input.reason===null&&typeof input.content_sha256==='string'&&/^[a-f0-9]{64}$/.test(input.content_sha256)):(input.source_point_count===null&&input.content_sha256===null&&typeof input.reason==='string'&&!!input.reason))
  require(core.source_point_count===input.source_point_count&&(ready?count(core.point_count)&&Number(core.point_count)<=Number(input.point_count):core.point_count===null))
  const ids=new Set<string>()
  let targets=0,computed=0,allValid=true
  item.windows.forEach((raw,index)=>{
    const w=object(raw),config=object((p.windows as unknown[])[index]),counts=object(w.counts),reference=bilateral?{}:object(w.reference),plane=bilateral?{}:object(reference.plane)
    require(typeof w.window_id==='string'&&w.window_id===config.window_id&&!ids.has(w.window_id));ids.add(w.window_id)
    require(count(w.target_count)&&statusNames.every(name=>count(counts[name]))&&counts.invalid_target===0)
    require(statusNames.reduce((sum,name)=>sum+Number(counts[name]),0)===w.target_count)
    const failed=Number(w.target_count)-Number(counts.covered)-Number(counts.extended),available=bilateral?Number(w.diagnostic_count):Number(w.target_count)-Number(counts.invalid_reference)
    const references=bilateral?[object(w.side_a),object(w.side_b)]:[reference]
    require(object(object(w.side_quality).metrics).observation_id===payload.observation_id)
    references.forEach((s,side)=>{
      const model=object(s.plane),fit=object(config[bilateral?(side===0?'plane_fit_a':'plane_fit_b'):'plane_fit'])
      require(typeof model.valid==='boolean'&&s.role==='reference'&&object(object(model.method).parameters).feature_id===fit.feature_id)
      require(object(object(model.quality).metrics).observation_id===payload.observation_id)
    })
    if(bilateral)validateBilateral(w,config,p,failed)
    else require(counts.invalid_reference===(plane.valid?0:w.target_count))
    require(available?finite(w.diagnostic_median):w.diagnostic_median===null)
    require(failed?(count(w.first_failed_source_index)&&w.first_failed_source_index<Number(input.source_point_count)):w.first_failed_source_index===null)
    for(const side of [...references,object(w.side_a),object(w.side_b)]){
      require(side.role==='reference'&&side.source_point_count===input.source_point_count&&side.coverage===null&&side.statistic===null&&side.extension===null)
      require(ready?count(side.point_count)&&Number(side.point_count)<=Number(input.source_point_count)&&side.sample_origin==='measured':side.point_count===null)
    }
    if(!bilateral)require(object(w.side_a).plane===null&&object(w.side_b).plane===null)
    const valid=!!w.target_count&&references.every(s=>object(s.plane).valid===true)&&object(w.side_quality).usable===true&&failed===0
    require(w.valid===valid&&(valid?w.reason===null:typeof w.reason==='string'&&!!w.reason))
    allValid&&=valid||(allowEmpty&&w.target_count===0);targets+=w.target_count;computed+=available
  })
  require(count(item.outside_count)&&count(item.diagnostic_count)&&item.diagnostic_count===computed&&targets+item.outside_count===Number(core.point_count??0))
  require(item.outside_count?(count(item.outside_source_index)&&item.outside_source_index<Number(input.source_point_count)):item.outside_source_index===null)
  require(computed?finite(item.diagnostic_median):item.diagnostic_median===null)
  const valid=Number(core.point_count)>0&&item.outside_count===0&&allValid
  require(item.valid===valid&&(valid?item.reason===null:typeof item.reason==='string'&&!!item.reason))
  return valid
}

function validateBilateral(w:Record<string,unknown>,config:Record<string,unknown>,p:Record<string,unknown>,failed:number){
  require(w.kind==='bilateral-tangent'&&w.reference===undefined&&count(w.diagnostic_count))
  const q=object(w.checks),c=object(w.counts),datum=object(config.datum),e=object(datum.evaluation)
  require(e.frame_id===p.frame_id&&e.length_unit===p.length_unit&&point(e.origin)&&Array.isArray(e.rotation)&&e.rotation.length===3&&e.rotation.every(point))
  const first=object(object(object((p.windows as unknown[])[0]).datum).evaluation)
  require(same(e,first)&&finite(object(datum.side_a).u)&&finite(object(datum.side_b).u)&&Number(object(datum.side_a).u)<Number(object(datum.side_b).u))
  require(count(q.outside_count)&&q.outside_count<=Number(w.target_count)&&[null,'invalid_bilateral_reference','bilateral_direction_failed'].includes(q.reference_reason as null|string))
  const available=q.reference_reason?0:Number(w.target_count)-q.outside_count
  require(w.diagnostic_count===available&&c.invalid_reference===(q.reference_reason?w.target_count:0))
  const invalid=['side_a','side_b'].some(s=>object(object(w[s]).plane).valid!==true)
  require(invalid===(q.reference_reason==='invalid_bilateral_reference'))
  const failures:number[]=[],counts:number[]=[]
  for(const side of ['a','b']){
    const support=object(w[`side_${side}`]),checks=object(q[`side_${side}`]),failure=q[`failure_${side}`],anchor=object(datum[`side_${side}`])
    require(anchor.feature_id===object(config[`plane_fit_${side}`]).feature_id)
    require(statusNames.every(n=>count(checks[n]))&&statusNames.reduce((sum,n)=>sum+Number(checks[n]),0)===available&&checks.invalid_target===0&&checks.invalid_reference===0)
    const n=available-Number(checks.covered)-Number(checks.extended);counts.push(n)
    require((n>0)===(failure!==null))
    if(failure!==null){
      const f=object(failure),s=object(f.support)
      require(count(f.source_index)&&f.source_index<Number(support.source_point_count)&&finite(f.v)&&[4,5,6].includes(Number(f.state))&&count(f.failed_checks)&&f.failed_checks<=127)
      require(s.coverage!==null&&s.statistic===null)
      for(const key of ['role','content_sha256','point_count','source_point_count','sample_origin','bounds','plane'])require(same(s[key],support[key]))
      failures.push(f.source_index)
    }
  }
  require(q.outside_count?(count(q.outside_source_index)&&q.outside_source_index<Number(object(w.side_a).source_point_count)):q.outside_source_index===null)
  if(q.outside_source_index!==null)failures.push(Number(q.outside_source_index))
  if(!q.reference_reason){
    require(failed-q.outside_count>=Math.max(...counts)&&failed-q.outside_count<=counts.reduce((a,b)=>a+b,0)&&Number(c.outside_support)>=q.outside_count)
    require(w.first_failed_source_index===(failures.length?Math.min(...failures):null))
  }
}
