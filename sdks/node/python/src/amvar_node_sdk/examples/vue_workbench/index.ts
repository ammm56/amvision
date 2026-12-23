import { createApp, h, shallowRef } from 'vue'
import Gauge from './Gauge.vue'

type Snapshot = Readonly<Record<string, unknown>>

// 与 SDK 的 Context 兼容，只读取本页需要的字段。
interface PageContext {
  readonly projectId: string
  readonly signal: AbortSignal
  readonly snapshot: Snapshot
}

export const apiMajor = 1

export const views = {
  gauge(root: HTMLElement, context: PageContext) {
    context.signal.throwIfAborted()
    const snapshot = shallowRef(context.snapshot)
    const app = createApp({
      setup: () => () => h(Gauge, {
        project: String(snapshot.value.projectId ?? context.projectId),
      }),
    })
    app.mount(root)
    return {
      update(next: Snapshot) {
        if (!context.signal.aborted) snapshot.value = next
      },
      dispose() {
        app.unmount()
      },
    }
  },
}
