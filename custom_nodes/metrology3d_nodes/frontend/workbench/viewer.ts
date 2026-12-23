import type { InjectionKey } from 'vue'
import type { Host,CloudDisplay } from '../../../../sdks/node/python/src/amvar_node_sdk/workbench'
export const viewerKey:InjectionKey<{host:Host;displays:()=>readonly CloudDisplay[]}>=Symbol('cloud-viewer')
