import { isNavigationFailure, NavigationFailureType, type Router } from 'vue-router'
import type { Host } from './types'

export type NavigationStatus = Awaited<ReturnType<Host['openPage']>>['status']

interface PendingNavigation {
  path: string
  confirm: (project: string, id: string) => void
}

// 仅宿主页面能确认实际展示的对象。导航成功会卸载源视图，回执独立于源视图的请求信号。
const pending = new WeakMap<Router, PendingNavigation>()

export function confirmBusinessPage(router: Router, projectId: string, id: string) {
  const request = pending.get(router)
  if (request && request.path === router.currentRoute.value.fullPath) request.confirm(projectId, id)
}

export async function navigateToObject(
  router: Router, path: string, projectId: string, id: string, current: () => boolean,
): Promise<NavigationStatus> {
  if (pending.has(router)) return 'conflict'
  const source = router.currentRoute.value
  let resolve!: (status: NavigationStatus) => void
  const receipt = new Promise<NavigationStatus>(done => { resolve = done })
  let interrupt!: () => void
  const stopped = new Promise<'conflict'>(done => { interrupt = () => done('conflict') })
  pending.set(router, {
    path,
    confirm: (project, displayed) => resolve(project !== projectId ? 'conflict' : displayed === id ? 'opened' : 'missing'),
  })
  // 用户发起的新导航即使仍在加载，也应优先于宿主的旧请求。
  let started = false
  const stop = router.beforeEach(to => {
    if (started || to.fullPath !== path) interrupt()
    started = true
  })
  const preventStale = router.beforeResolve(to => to.fullPath !== path || current())
  const timer = setTimeout(() => {
    interrupt()
    // Vue Router 没有单独取消 push 的接口。重复当前地址使在途导航失效，
    // 不写入历史，也不触发新的离开确认。已切换页面后不得再回退。
    if (router.currentRoute.value === source) void router.replace(source.fullPath).catch(() => undefined)
  }, 15_000)
  try {
    // 目标可以在 afterEach 中同步确认，但须先等路由确认没有被取消。
    const failure = await Promise.race([router.push(path), stopped])
    if (failure === 'conflict') return failure
    if (isNavigationFailure(failure, NavigationFailureType.aborted)) return 'cancelled'
    if (failure || router.currentRoute.value.fullPath !== path) return 'conflict'
    return await Promise.race([receipt, stopped])
  } finally {
    clearTimeout(timer)
    pending.delete(router)
    preventStale()
    stop()
  }
}
