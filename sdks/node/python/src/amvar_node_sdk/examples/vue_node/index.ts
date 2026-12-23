import { createApp, h, shallowRef } from 'vue'
import type { AppWidgetSnapshot, ExtensionModule, Snapshot } from '../../workbench'
import Meter from './Meter.vue'

export const apiMajor = 1
export const views: ExtensionModule['views'] = {
  meter(root, context) {
    const state = shallowRef(context.snapshot)
    const field = context.kind === 'appWidget'
    const app = createApp({
      setup: () => () => {
        const snapshot = state.value as AppWidgetSnapshot
        const result = field ? snapshot.value : (snapshot.payload as Snapshot)?.value
        return h(Meter, {
          result: typeof result === 'number' ? result : null,
          field,
          disabled: !field || snapshot.readonly || snapshot.busy || !context.host.sendValue,
          send: context.host.sendValue,
        })
      },
    })
    context.signal.throwIfAborted()
    app.mount(root)
    return {
      update(next) { if (!context.signal.aborted) state.value = next },
      dispose() { app.unmount() },
    }
  },
}
