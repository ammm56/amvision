import { beforeEach, vi } from 'vitest'
import { loadI18nLocale, supportedLocaleOptions } from './src/platform/i18n'
import { invalidateWorkbenchSnapshots } from './src/shared/api/workbench-snapshot'

// 组件测试可同步选择任意语言；生产启动仅预加载实际选中的语言。
await Promise.all(supportedLocaleOptions.map(option => loadI18nLocale(option.locale)))

// 每个测试使用独立的 Pinia / API 夹具，不能继承上个测试的列表或在途请求代次。
beforeEach(() => invalidateWorkbenchSnapshots())

// jsdom 没有布局观察器；需要尺寸事件的用例自行提供可控实现。
vi.stubGlobal('ResizeObserver', class {
  observe() {}
  unobserve() {}
  disconnect() {}
})

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  // resetAllMocks 后恢复默认实现，懒加载组件仍能探测指针类型。
  value: vi.fn((query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addListener: vi.fn(),
    removeListener: vi.fn(),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
  })),
})
