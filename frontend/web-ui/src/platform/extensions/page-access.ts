import { canAccessPage } from '@/platform/auth/page-access'
import { hasScopes } from '@/platform/auth/permissions'
import type { CurrentUser } from '@/shared/contracts'
import { pageTargets, panelTargets } from './capabilities'
import { extensionPages, resolvePage } from './runtime'

export function visibleExtensionPages(user: CurrentUser | null) {
  if (!canAccessPage(user, 'custom-nodes')) return []
  return extensionPages.value.filter(page => {
    if (!hasScopes(user, page.scopes)) return false
    const declaration = resolvePage(page.packId, page.id)?.page
    if (declaration?.panel) return canAccessPage(user, panelTargets[declaration.panel])
    if (declaration?.open) return canAccessPage(user, pageTargets[declaration.open]?.[0])
    return true
  })
}

export function findExtensionPage(user: CurrentUser | null, packId: unknown, pageId: unknown) {
  return visibleExtensionPages(user).find(page => page.packId === packId && page.id === pageId)
}
