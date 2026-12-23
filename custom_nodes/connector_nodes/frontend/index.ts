import { computed, createApp, h, ref, shallowRef, type Component } from 'vue'
import { languageKey } from './workbench/locale'
import type { EditorSnapshot, ViewFactory } from '../../../sdks/node/python/src/amvar_node_sdk/workbench'
import PinLayoutEditor from './PinLayoutEditor.vue'
import MeasurementEditor from './MeasurementEditor.vue'
import { connectorRecipeValidator } from './recipe-validation'
import { connectorNumericItems } from './numeric-items'
import { contextKey } from './workbench/resources'
import './workbench/style.css'

export const apiMajor = 1

function editor(component: Component, field: string, outputPort: string): ViewFactory {
  return (root, context) => {
    const snapshot = shallowRef(context.snapshot as EditorSnapshot)
    const locale = (state: EditorSnapshot) => String(state.locale || root.ownerDocument.documentElement.lang || 'zh-CN').startsWith('zh') ? 'zh-CN' : 'en-US'
    const error = ref(''), busy = ref(false)
    function issues(value: unknown) {
      const state = snapshot.value
      return connectorRecipeValidator({
        node_id: state.nodeId, node_type_id: state.nodeType, enabled: true, metadata: {}, ui_state: {},
        parameters: { ...state.parameters, [field]: value },
      }, state.upstream as unknown as Parameters<typeof connectorRecipeValidator>[1], locale(state) === 'zh-CN')
    }
    async function submit(value: unknown) {
      const state = snapshot.value
      if (context.signal.aborted || state.readonly || busy.value) return
      busy.value = true
      error.value = ''
      const failure = locale(state) === 'zh-CN' ? '参数未应用，请重新打开核对' : 'Changes were not applied. Reopen to review.'
      try {
        const result = await context.host.commit(state.expected, { set: { [field]: value } })
        if (result.status === 'invalid') error.value = result.message
        else if (result.status !== 'applied' && result.status !== 'unchanged') error.value = failure
      } catch {
        error.value = failure
      } finally {
        busy.value = false
      }
    }
    const app = createApp(() => {
      const state = snapshot.value
      const value = state.parameters[field] ?? state.schema?.default
      const hints = issues(value)
      const items = connectorNumericItems({
        nodeId: state.nodeId, nodeTypeId: state.nodeType, outputPort, parameters: state.parameters,
      })
      return h('div', [
        h(component, {
          key: JSON.stringify([state.expected, state.readonly]), modelValue: value, disabled: state.readonly || busy.value,
          inputSources: state.upstream, draftIssues: issues, 'onUpdate:modelValue': submit,
        }),
        hints.length ? h('p', { role: 'status' }, hints.join(' · ')) : null,
        items?.length ? h('details', [
          h('summary', (locale(state) === 'zh-CN' ? '检查项 ' : 'Checks ') + items.length),
          h('pre', items.map(item => item.item_id + ' · ' + item.unit).join('\n')),
        ]) : null,
        error.value ? h('p', { role: 'alert' }, error.value) : null,
      ])
    })
    app.provide(languageKey, computed(() => locale(snapshot.value))).provide(contextKey, context).mount(root)
    return {
      update(next) {
        if (context.signal.aborted) return
        snapshot.value = next as EditorSnapshot
      },
      dispose() { app.unmount() },
    }
  }
}

export const views = {
  PinLayoutEditor: editor(PinLayoutEditor, 'layout', 'checks'),
  MeasurementEditor: editor(MeasurementEditor, 'items', 'measurements'),
}
