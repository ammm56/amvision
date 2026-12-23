import { inject, type InjectionKey } from 'vue'
import type { Context } from '../../../../sdks/node/python/src/amvar_node_sdk/workbench'

export const contextKey: InjectionKey<Context> = Symbol('connector-context')

export function useEditorResources() {
  const context = inject(contextKey)
  if (!context) throw Error('Missing connector context')
  const { host, projectId } = context
  return {
    project: { selectedProjectId: projectId },
    listMeasurementResources: (_project: string, signal: AbortSignal) => host.listMeasurementResources(signal),
    readMeasurementResource: host.readMeasurementResource.bind(host),
    readMeasurementResourceImage: host.readMeasurementResourceImage.bind(host),
  }
}
