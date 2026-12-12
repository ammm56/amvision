/** 共用有限 ROI 的编辑形态与契约形态转换，不包含测量方法。 */
import {newRoi,object,roiIssues,type Form} from './form'
export function newRegion():Form{return {roi_id:'',rois:[newRoi()]}}
export function regionSource(value:unknown):Form{const p=object(value),rois=Array.isArray(p.rois)?p.rois.map(object):[];return {kind:'parameters',roi:rois.find(r=>r.roi_id===p.roi_id)??newRoi(),bounds:rois.filter(r=>r.roi_id!==p.roi_id)}}
export function regionValue(value:Form):Form{if(value.kind!=='parameters')throw new Error('boundary_roi_source');return {roi_id:object(value.roi).roi_id,rois:[value.roi,...(Array.isArray(value.bounds)?value.bounds:[])]}}
export function regionErrors(value:unknown,e:Form):string[]{const r=object(value),rois=Array.isArray(r.rois)?r.rois.map(object):[];return !rois.length||!rois.some(i=>i.roi_id===r.roi_id)?['ROI']: [...roiIssues(rois),...(rois.some(i=>i.frame_id!==e.frame_id||i.length_unit!==e.length_unit)?['ROI / space']:[])]}
