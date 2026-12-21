/** 独立打包的工作台视图，仅使用公开挂载契约。 */
import { createApp, h, shallowRef } from 'vue'
import type { EditorSnapshot, Snapshot, ViewFactory } from 'amvar-node-sdk/workbench'
import CameraPanel from './CameraPanel.vue'
import { cameraKey, cameraLabel } from './camera'

export const apiMajor = 1

const inspector: ViewFactory = (root, context) => {
  context.signal.throwIfAborted()
  const snapshot = shallowRef(context.snapshot as EditorSnapshot)
  const app = createApp({
    setup: () => () => h(CameraPanel, {snapshot:snapshot.value, host:context.host}),
  })
  app.mount(root)
  return {
    update(value: Snapshot) {
      if (!context.signal.aborted) snapshot.value = value as EditorSnapshot
    },
    dispose() { app.unmount() },
  }
}

const review: ViewFactory = (root, context) => {
  context.signal.throwIfAborted()
  return {
    update(snapshot) {
      const key = cameraKey(String(snapshot.nodeType))
      const p = snapshot.parameters as Snapshot
      if (!key || !p || p.serial_number === 'SET_CAMERA_SN') throw new Error('请先配置相机序列号')
      const lines = [
        cameraLabel(key, p),
        p.serial_number ? '设备序列号 ' + p.serial_number : '设备由上游会话确定。',
        p.connection_scope === 'runtime' && '预览使用短连接，请先在正式实例释放设备。',
        key === 'capture-frame' && '本次采集将触发拍摄，请复核光源放行条件和拍摄步骤。',
        key === 'preview-stream' && (p.interactive ? '交互预览将持续取图，直到停止或超时。' : '连续取图上限为 ' + (p.frame_limit ?? 100) + ' 帧。'),
        p.trigger_source === 'hardware' && '请核对外部触发、输入线路和边沿。',
        p.strobe_enabled !== undefined && '即将调整频闪输出，请确认线路、电平、负载及联锁。',
        '局部预览可能跳过下游关灯和关闭节点，请先确认设备可以安全运行。',
      ]
      root.textContent = lines.filter(Boolean).join(' ')
    },
    dispose() { root.replaceChildren() },
  }
}
export const views = { inspector, review }
