import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { ref, nextTick } from 'vue'
import { i18n } from '@/platform/i18n'
import ResourceCleanupPanel from '@/shared/ui/components/ResourceCleanupPanel.vue'
import { deletionRevision } from '@/shared/api/resource-deletion'

const mocks = vi.hoisted(() => ({ list: vi.fn(), retry: vi.fn() }))
vi.mock('@/shared/api/resource-deletion', () => ({
  listResourceDeletions: mocks.list, retryResourceDeletion: mocks.retry, deletionRevision: ref(0),
}))
let wrapper: VueWrapper | undefined
const pending = { operation_id: 'one', resource_id: 'task', state: 'committed', error: null }
function open(projectId = 'project') {
  wrapper = mount(ResourceCleanupPanel, { props: { projectId, resourceId: 'task' }, global: { plugins: [i18n] } })
  return wrapper
}
async function visible(state: 'visible' | 'hidden') {
  vi.spyOn(document, 'visibilityState', 'get').mockReturnValue(state)
  document.dispatchEvent(new Event('visibilitychange'))
  await flushPromises()
}
beforeEach(() => {
  vi.useFakeTimers()
  vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible')
  mocks.list.mockReset().mockResolvedValue([])
  deletionRevision.value = 0
})
afterEach(() => {
  wrapper?.unmount()
  wrapper = undefined
  vi.restoreAllMocks()
  vi.useRealTimers()
})

describe('清理状态后台读取', () => {
  it('空闲一分钟仅查询三次，删除通知立即刷新并恢复快速跟踪', async () => {
    const page = open()
    await flushPromises()
    await vi.advanceTimersByTimeAsync(60_000)
    expect(mocks.list).toHaveBeenCalledTimes(3)
    mocks.list.mockResolvedValue([pending])
    deletionRevision.value++
    await nextTick()
    await flushPromises()
    expect(mocks.list).toHaveBeenCalledTimes(4)
    expect(page.emitted('status')?.at(-1)?.[0]).toEqual([pending])
    mocks.list.mockResolvedValue([])
    await vi.advanceTimersByTimeAsync(2500)
    expect(mocks.list).toHaveBeenCalledTimes(5)
    expect(page.emitted('settled')).toHaveLength(1)
  })

  it('隐藏时取消在途请求并暂停查询，恢复可见时丢弃旧结果并立即刷新', async () => {
    let resolveOld!: (value: unknown[]) => void
    mocks.list.mockImplementationOnce(() => new Promise(resolve => { resolveOld = resolve }))
    const page = open()
    const signal = mocks.list.mock.calls[0][1] as AbortSignal
    await visible('hidden')
    expect(signal.aborted).toBe(true)
    deletionRevision.value++
    await nextTick()
    await vi.advanceTimersByTimeAsync(60_000)
    expect(mocks.list).toHaveBeenCalledTimes(1)
    await visible('visible')
    expect(mocks.list).toHaveBeenCalledTimes(2)
    resolveOld([pending])
    await flushPromises()
    expect(page.emitted('status')?.at(-1)?.[0]).toEqual([])
    expect(vi.getTimerCount()).toBe(1)
    page.unmount()
    wrapper = undefined
    await visible('visible')
    expect(mocks.list).toHaveBeenCalledTimes(2)
    expect(vi.getTimerCount()).toBe(0)
  })

  it('没有项目不请求，隐藏期间切换项目后只读取新项目', async () => {
    const page = open('')
    await flushPromises()
    expect(mocks.list).not.toHaveBeenCalled()
    await visible('hidden')
    await page.setProps({ projectId: 'next' })
    expect(mocks.list).not.toHaveBeenCalled()
    await visible('visible')
    expect(mocks.list).toHaveBeenCalledTimes(1)
    expect(mocks.list.mock.calls[0][0]).toBe('next')
  })

  it('失败后有界退避且保留待清理状态，恢复成功后继续快速跟踪', async () => {
    mocks.list.mockResolvedValueOnce([pending]).mockRejectedValue(new Error('offline'))
    const page = open()
    await flushPromises()
    await vi.advanceTimersByTimeAsync(2500)
    expect(mocks.list).toHaveBeenCalledTimes(2)
    expect(page.text()).toContain('task')
    expect(page.emitted('settled')).toBeUndefined()
    await vi.advanceTimersByTimeAsync(4999)
    expect(mocks.list).toHaveBeenCalledTimes(2)
    await vi.advanceTimersByTimeAsync(1)
    expect(mocks.list).toHaveBeenCalledTimes(3)
    mocks.list.mockResolvedValue([pending])
    await vi.advanceTimersByTimeAsync(10_000)
    await vi.advanceTimersByTimeAsync(2500)
    expect(mocks.list).toHaveBeenCalledTimes(5)
    expect(page.emitted('status')?.at(-1)?.[0]).toEqual([pending])
  })
})
