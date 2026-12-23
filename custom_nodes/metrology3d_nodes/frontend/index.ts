import { computed, createApp, h, shallowRef, ref, type Component } from 'vue'
import type { Context, EditorSnapshot, ViewFactory } from '../../../sdks/node/python/src/amvar_node_sdk/workbench'
import {
  parameterBatchUpdateKey, parameterCloudPreviewsKey, parameterEditorSourcesKey, parameterNodeContextKey,
  parameterPreviewStateKey, type ParameterEditorSources, type ParameterCloudPreview,
} from '@/workflows/workflow-editor/parameters/editor-context'
import { language } from './workbench/locale'
import { viewerKey } from './workbench/viewer'
import registry from './editors.json'
import './workbench/style.css'

export const apiMajor = 1
const modules = import.meta.glob<Component>('./*Editor.vue', { eager:true, import:'default' })

function createEditor(editor:Component):ViewFactory {
  return (root:HTMLElement, context:Context) => {
    const snapshot = shallowRef(context.snapshot as EditorSnapshot)
    const sources = () => snapshot.value.upstream as unknown as ParameterEditorSources
    const busy = ref(false), error = ref('')
    const locale = computed(()=>String(snapshot.value.locale || root.ownerDocument.documentElement.lang || 'zh-CN'))
    function apply(set:Record<string,unknown>) {
      const state = snapshot.value
      if (context.signal.aborted || state.readonly || busy.value) return false
      busy.value = true
      error.value = ''
      const failed = () => {
        if (!context.signal.aborted) error.value = locale.value==='zh-CN'?'未能应用参数，请重新打开核对':'Changes were not applied. Reopen to review.'
      }
      context.host.commit(state.expected,{set}).then(result=>{
        if (result.status !== 'applied' && result.status !== 'unchanged') failed()
      }).catch(failed).finally(()=>{busy.value=false})
      return true
    }
    const app = createApp({
      setup(){
        return ()=>{
          const state=snapshot.value
          const field=state.parameter??'settings'
          return h('div',{},[
            h(editor, {
              nodeType:state.nodeType,parameters:state.parameters,parameterName:field,
              disabled:busy.value||state.readonly,modelValue:state.parameters[field]??state.schema?.default,
              inputSources:sources(), 'onUpdate:modelValue':(value:unknown)=>apply({[field]:value}),
            }),
            error.value?h('p',{role:'alert'},error.value):null,
          ])
        }
      },
    })
    app.provide(language,locale)
    app.provide(viewerKey,{host:context.host,displays:()=>snapshot.value.cloudDisplays??[]})
    app.provide(parameterEditorSourcesKey,id=>id===snapshot.value.nodeId?sources():{})
    app.provide(parameterNodeContextKey,()=>({nodeId:snapshot.value.nodeId,cloudPorts:[...snapshot.value.cloudInputs??[]],sources:sources()}))
    app.provide(parameterCloudPreviewsKey,()=>[...snapshot.value.cloudDisplays??[]] as ParameterCloudPreview[])
    app.provide(parameterPreviewStateKey,()=>({runId:snapshot.value.cloudRunId??'',succeeded:!!snapshot.value.cloudRunId}))
    if(context.kind==='inspector')app.provide(parameterBatchUpdateKey,(nodeId,expected,changes)=>
      nodeId===snapshot.value.nodeId&&JSON.stringify(expected)===JSON.stringify(snapshot.value.parameters)&&apply(changes))
    app.mount(root)
    return {
      update(next){if(!context.signal.aborted)snapshot.value=next as EditorSnapshot},
      dispose(){app.unmount()},
    }
  }
}
export const views=Object.fromEntries(Object.keys(registry).map(key=>{
  const editor=modules['./'+key+'.vue']
  if(!editor)throw Error(key)
  return [key,createEditor(editor)]
}))
