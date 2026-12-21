/** 设备快照只提供当前可用动作，名称、确认说明和权限来自生效的工作台声明。 */
import { computed } from 'vue'
import { extensionCatalog } from '@/platform/extensions/runtime'

export interface DeviceActionDefinition {
  id: string
  states: readonly string[]
  resultState: string
  label: string
  hint: string
  confirmation: string
}

export interface DeviceMaintenance {
  provider: string
  states: Readonly<Record<string, { label: string; hint: string }>>
  actions: readonly DeviceActionDefinition[]
}

export interface ActiveMaintenance extends DeviceMaintenance {
  node_pack_id: string
  ui_digest: string
  activation: number
}

/** 重名提供方一律停用操作，状态仍可按通用方式查看。 */
export const maintenanceByProvider = computed(() => {
  const providers = new Map<string, ActiveMaintenance>()
  const seen = new Set<string>()
  for (const [node_pack_id, pack] of Object.entries(extensionCatalog.value?.extensions ?? {})) {
    const maintenance = pack.extension.maintenance
    if (!maintenance) continue
    const provider = maintenance.provider
    if (seen.has(provider)) providers.delete(provider)
    else providers.set(provider, {
      ...maintenance, node_pack_id, ui_digest: pack.ui_digest, activation: pack.activation,
    })
    seen.add(provider)
  }
  return providers
})
