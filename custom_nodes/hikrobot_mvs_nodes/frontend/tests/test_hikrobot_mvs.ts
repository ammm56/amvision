import { mount, flushPromises } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'
import { parseWorkflowAppDocumentV1, serializeWorkflowAppDocument } from '@/workflows/workflow-editor/documents/workflow-app-document'
import { applyMissingNodeParameterDefaults } from '@/workflows/workflow-editor/parameters/useWorkflowNodeParameters'
import type { NodeDefinition } from '@/workflows/workflow-editor/types'
import CameraPanel from '../CameraPanel.vue'
import { cameraGraphIssue, change, editableParams, prefix } from '../camera'
import { views, apiMajor } from '../index'
import type { EditorSnapshot, Host } from 'amvar-node-sdk/workbench'
import single from '../../../../docs/examples/workflows/hikrobot_mvs_single.workflow.json'
import dual from '../../../../docs/examples/workflows/hikrobot_mvs_dual.workflow.json'
import series from '../../../../docs/examples/workflows/hikrobot_mvs_three_exposures.workflow.json'
import lights from '../../../../docs/examples/workflows/hikrobot_mvs_three_lights.workflow.json'
import external from '../../../../docs/examples/workflows/hikrobot_mvs_external_strobe.workflow.json'
import catalog from '../../workflow/catalog.json'
import { limits, limitIssue, selectWindow } from '../limits'

function fixture(source: unknown) {
  const { template: graph } = parseWorkflowAppDocumentV1(source)
  const get = (id: string) => graph.nodes.find(n => n.node_id === id)!
  const bench = { graph, applicationId: 'workstation', projectId: 'local', busy: false }
  return { graph, get, bench }
}

describe('海康相机的工作流文档与预览范围', () => {
  it.each([single, dual, series, lights, external])('能导入、补齐默认值并重新导出 $application.application_id', source => {
    const doc = parseWorkflowAppDocumentV1(source)
    doc.template.nodes = doc.template.nodes.map(n => {
      const definition = catalog.node_definitions.find(d => d.node_type_id === n.node_type_id)
      return definition ? applyMissingNodeParameterDefaults(n, definition as unknown as NodeDefinition) : n
    })
    const { template } = parseWorkflowAppDocumentV1(JSON.parse(serializeWorkflowAppDocument(doc)))
    expect(cameraGraphIssue(template)).toBeNull()
  })

  it('拒绝会话分叉，切换模式清除冲突项且保留零值', () => {
    const { graph } = fixture(series)
    graph.edges.push({ ...graph.edges[0]!, edge_id: 'fork', target_node_id: 'close' })
    expect(cameraGraphIssue(graph)?.message).toContain('串联')
    const p = editableParams({ serial_number: '0001', transport: 'usb3', connection_scope: 'runtime', preconnect_on_start: true, overrides: { roi_mode: 'rect', width: 10, height: 4, gain_db: 0 } })
    change(p, 'device_mode', 'session')
    change(p, 'roi_mode', 'full')
    expect(p).toEqual({ device_mode: 'session', roi_mode: 'full', gain_db: 0 })
  })
})

describe('海康相机连接方式', () => {
  it('仅打开或独立拍摄节点能静态选择常连接，局部预览仍按短连接操作', () => {
    const { graph, get } = fixture(series)
    Object.assign(get('open').parameters, {serial_number:'0007', connection_scope:'runtime'})
    expect(cameraGraphIssue(graph)).toBeNull()
    const shot = get('shot_front')
    shot.parameters.connection_scope = 'run'
    expect(cameraGraphIssue(graph)?.message).toContain('继承')
    delete shot.parameters.connection_scope
    get('open').parameters.connection_scope = 'invalid'
    expect(cameraGraphIssue(graph)?.nodeId).toBe('open')
    delete get('open').parameters.connection_scope
    graph.edges.push({...graph.edges[0]!, target_node_id:'open', target_port:'connection_scope'})
    expect(cameraGraphIssue(graph)?.message).toContain('静态')
  })

  it('同一图两台设备可独立切换短连接与预连接，草稿不会交叉改写', () => {
    const {graph, get} = fixture(dual)
    const a = get('shot_a').parameters
    const b = get('shot_b').parameters
    a.serial_number = '00123'
    b.serial_number = '009'
    change(b, 'connection_scope', 'run')
    expect(b).not.toHaveProperty('preconnect_on_start')
    expect(a.preconnect_on_start).toBe(true)
    expect(cameraGraphIssue(graph)).toBeNull()
    b.preconnect_on_start = true
    expect(cameraGraphIssue(graph)?.nodeId).toBe('shot_b')
  })

  it('同一序列号的接口、限定型号及连接方式需要一致，忽略占位值、禁用节点和其他设备', () => {
    const {graph, get} = fixture(single)
    const a = get('shot_single')
    const b = {...a, node_id:'second', parameters:{...a.parameters}}
    graph.nodes.push(b)
    Object.assign(b.parameters, {transport:'gige', expected_model:'MV-A', connection_scope:'runtime'})
    expect(cameraGraphIssue(graph)).toBeNull()
    a.parameters.serial_number = '0007'
    b.parameters.serial_number = '7'
    expect(cameraGraphIssue(graph)).toBeNull()
    b.parameters.serial_number = '0007'
    expect(cameraGraphIssue(graph)?.message).toContain('second')
    b.enabled = false
    expect(cameraGraphIssue(graph)).toBeNull()
    b.enabled = true
    a.parameters.connection_scope = 'runtime'
    a.parameters.transport = 'usb3'
    expect(cameraGraphIssue(graph)?.message).toContain('接口')
    a.parameters.transport = 'all'
    a.parameters.expected_model = 'MV-B'
    expect(cameraGraphIssue(graph)?.message).toContain('型号')
    delete a.parameters.expected_model
    expect(cameraGraphIssue(graph)).toBeNull()
  })

})

const fullFeatures = {
  Width: { access:'rw', minimum:16, maximum:1280, increment:8, value:1280 },
  Height: { access:'rw', minimum:4, maximum:960, increment:4, value:960 },
  OffsetX: { access:'rw', minimum:0, maximum:0, increment:4, value:0 },
  OffsetY: { access:'rw', minimum:0, maximum:0, increment:2, value:0 },
}
const fullFrame = { features:fullFeatures, width:1280, height:960, settings:{} }
describe('全幅取景和设备约束', () => {
  it('调整曝光的上下限可以跨过旧区间', () => {
    const caps = {AutoExposureTimeLowerLimit:{access:'rw',minimum:10,value:50,maximum:1000},
      AutoExposureTimeUpperLimit:{access:'rw',minimum:50,value:1000,maximum:5000}}
    expect(limits(caps,{auto_exposure_max_us:4000},'auto_exposure_min_us').max).toBe(4000)
  })

  it('反向框选、双轴翻转和图像边缘均按传感器限制对齐', () => {
    expect(selectWindow([319,120,17,15],fullFrame).rect).toEqual({offset_x:16,offset_y:14,width:304,height:108})
    const mirrored = selectWindow([16,14,320,122],{...fullFrame,settings:{ReverseX:true,ReverseY:true}})
    expect(mirrored).toEqual({ x:16,y:14,rect:{offset_x:960,offset_y:838,width:304,height:108} })
    expect(selectWindow([1279,959,2000,1900],fullFrame).rect).toEqual({ offset_x:1264,offset_y:956,width:16,height:4 })
    expect(selectWindow([-5,0,1500,1400],fullFrame).rect).toEqual({ offset_x:0,offset_y:0,width:1280,height:960 })
  })

  it('可关闭自动曝光后再编辑手动值，不能解锁固定只读相机', () => {
    const features={ExposureTime:{access:'ro',value:1000},ExposureAuto:{access:'rw',value:'Continuous',options:['Off','Continuous']}}
    expect(limits(features,{exposure_mode:'manual'},'exposure_us').disabled).toBe(false)
    features.ExposureAuto.access='ro'
    expect(limits(features,{exposure_mode:'manual'},'exposure_us').disabled).toBe(true)
  })

  it('联动窗口边界，步进以最小值为基准，拒绝只读改写和无效格式', () => {
    const features = { ...fullFeatures, PixelFormat:{access:'rw',options:['Mono8']},
      ReverseX:{access:'ro',value:false}, ExposureTime:{access:'rw',minimum:11,maximum:5000,increment:5} }
    expect(limits(features,{width:1200},'offset_x').max).toBe(80)
    expect(limitIssue(features, {width:1200,offset_x:84})).toContain('范围')
    expect(limitIssue(features, {exposure_us:16})).toBe('')
    expect(limitIssue(features, {exposure_us:15})).toContain('步进')
    expect(limitIssue(features, {exposure_us:15}, true)).toBe('')
    expect(limitIssue(features, {reverse_x:true})).toContain('不可写')
    expect(limitIssue(features, {pixel_format:'BayerRG8'})).toContain('不支持')
  })
})

describe('海康受管工作台入口', () => {
  const snapshot = {expected:'doc1',nodeId:'shot',nodeType:prefix+'capture-frame',upstream:{},
    parameters:{serial_number:'00123',connection_scope:'runtime',preconnect_on_start:true},
    readonly:false,preview:null} as unknown as EditorSnapshot

  it('只通过宿主提交差异及删除字段，预览单独复核',async () => {
    const commit = vi.fn().mockResolvedValue({status:'applied',expected:'doc2'})
    const action = vi.fn().mockResolvedValue({status:'cancelled'})
    const wrapper = mount(CameraPanel,{props:{snapshot,host:{commit,action} as unknown as Host}})
    try {
      const mode = wrapper.findAll('select').find(s=>s.text().includes('独立拍摄'))!
      await mode.setValue('session')
      const button = (name:string) => wrapper.findAll('button').find(b=>b.text()===name)!
      await button('应用参数').trigger('click')
      await flushPromises()
      expect(commit).toHaveBeenCalledWith('doc1', {set:{device_mode:'session'},
        unset:expect.arrayContaining(['serial_number','connection_scope','preconnect_on_start'])})
      expect(action).not.toHaveBeenCalled()
      await button('复核并预览').trigger('click')
      expect(action).toHaveBeenCalledWith('preview.start',{expected:'doc2'})
    } finally {wrapper.unmount()}
  })
  it('复核明确提示硬件触发、频闪和下游关灯，拒绝占位序列号', async () => {
    expect(apiMajor).toBe(1)
    const root=document.createElement('div')
    const view=await views.review(root,{signal:new AbortController().signal} as any)
    view.update({...snapshot,parameters:{serial_number:'00123',trigger_source:'hardware',strobe_enabled:true}})
    expect(root.textContent).toContain('外部触发')
    expect(root.textContent).toContain('频闪')
    expect(root.textContent).toContain('跳过下游关灯')
    expect(()=>view.update({...snapshot,parameters:{serial_number:'SET_CAMERA_SN'}})).toThrow()
    await view.dispose()
    expect(root.textContent).toBe('')
  })
  it('只允许发起端停止自身预览，失联后不补发', async () => {
    const action=vi.fn().mockResolvedValue({status:'cancelling'})
    const wrapper=mount(CameraPanel,{props:{
      host:{action} as unknown as Host,
      snapshot:{...snapshot,nodeType:prefix+'preview-stream',parameters:{serial_number:'00123',interactive:true},
        preview:{runId:'run-1',state:'running',imageSrc:'blob:test',frame:{...fullFrame,revision:0,applied_revision:0}}}
    }})
    try {
      expect(wrapper.find('svg').exists() || wrapper.find('img').exists()).toBe(true)
      await wrapper.findAll('button').find(b=>b.text()==='停止预览')!.trigger('click')
      expect(action).toHaveBeenCalledWith('preview.cancel',{runId:'run-1'})
    } finally {wrapper.unmount()}
    expect(action).toHaveBeenCalledTimes(1)
  })
})
