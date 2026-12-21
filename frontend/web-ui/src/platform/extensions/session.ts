import { watch } from 'vue'
import type { Pinia } from 'pinia'
import { useProjectStore } from '@/app/stores/project.store'
import { useSessionStore } from '@/app/stores/session.store'
import { connectExtensions } from './runtime'

/** 相同主体正常续期不重挂，登出、项目切换、页面或授权范围改变则立刻撤销。 */
export function installExtensionRuntime(pinia: Pinia) {
  const session = useSessionStore(pinia)
  const projects = useProjectStore(pinia)
  return watch(() => {
    if (!session.isAuthenticated || !session.hasScopes(['workflows:read'])) return ''
    const user = session.currentUser!
    return JSON.stringify([user.principal_id, user.project_ids, user.allowed_pages, user.scopes,
      session.accessRevision, projects.selectedProjectId])
  }, (identity, _, cleanup) => {
    if (identity) cleanup(connectExtensions())
  }, { immediate: true, flush: 'sync' })
}
