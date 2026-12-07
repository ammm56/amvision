import type { Component } from 'vue'
import { trustedParameterEditor } from '@/workflows/workflow-editor/parameters/trusted-editors'

/** 校验按需加载后的真实编辑器，避免将异步包装器与组件本身比较。 */
export async function resolveTrustedParameterEditor(nodeType: string, parameter: string) {
  const editor = trustedParameterEditor(nodeType, parameter)
  const loader = (editor as { __asyncLoader?: () => Promise<Component> } | undefined)?.__asyncLoader
  return loader ? await loader() : editor
}
