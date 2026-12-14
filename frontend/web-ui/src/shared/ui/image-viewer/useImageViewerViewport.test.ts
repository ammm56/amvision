import { computed, defineComponent, h, nextTick, ref } from 'vue'
import { mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { calculateAnchoredOffset, useImageViewerViewport } from './useImageViewerViewport'

describe('calculateAnchoredOffset', () => {
  it('keeps the image coordinate under the mouse fixed while zooming', () => {
    const pointer = 240
    const oldOffset = -35
    const oldScale = 0.5
    const nextScale = 1.25
    const sourceDistanceFromCenter = (pointer - oldOffset) / oldScale
    const nextOffset = calculateAnchoredOffset(pointer, oldOffset, nextScale / oldScale)

    expect(nextOffset + sourceDistanceFromCenter * nextScale).toBeCloseTo(pointer)
  })
})

describe('useImageViewerViewport ResizeObserver throttling', () => {
  afterEach(() => {
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  })

  it('throttles rapid ResizeObserver notifications with requestAnimationFrame and skips sub-pixel churn', async () => {
    let observerCallback: ResizeObserverCallback | null = null
    const observeMock = vi.fn()
    const unobserveMock = vi.fn()
    const disconnectMock = vi.fn()
    vi.stubGlobal(
      'ResizeObserver',
      class {
        constructor(cb: ResizeObserverCallback) {
          observerCallback = cb
        }
        observe = observeMock
        unobserve = unobserveMock
        disconnect = disconnectMock
      },
    )

    const rafCallbacks: FrameRequestCallback[] = []
    vi.stubGlobal('requestAnimationFrame', vi.fn((cb: FrameRequestCallback) => {
      rafCallbacks.push(cb)
      return rafCallbacks.length
    }))
    vi.stubGlobal('cancelAnimationFrame', vi.fn())

    let currentWidth = 400
    let currentHeight = 300
    const viewportRef = ref<HTMLElement | null>(null)
    let result!: ReturnType<typeof useImageViewerViewport>

    const Host = defineComponent({
      setup() {
        result = useImageViewerViewport({
          viewportRef,
          imageWidth: computed(() => 800),
          imageHeight: computed(() => 600),
          keepFitOnResize: true,
        })
        return () => h('div', { ref: (node) => { viewportRef.value = node as HTMLElement | null } })
      },
    })

    const wrapper = mount(Host)
    await nextTick()

    const el = viewportRef.value!
    Object.defineProperty(el, 'getBoundingClientRect', {
      configurable: true,
      value: () => ({ width: currentWidth, height: currentHeight, top: 0, left: 0, right: currentWidth, bottom: currentHeight }),
    })

    expect(observerCallback).not.toBeNull()
    const rafSpy = vi.mocked(requestAnimationFrame)
    rafSpy.mockClear()

    // 同一帧内连续触发多次 ResizeObserver，仅应调度 1 次 rAF
    currentWidth = 480
    observerCallback!([], {} as ResizeObserver)
    observerCallback!([], {} as ResizeObserver)
    expect(rafSpy).toHaveBeenCalledTimes(1)

    rafCallbacks.shift()!(16)
    expect(result.viewportWidth.value).toBe(480)

    // 小于 0.5px 的亚像素抖动不触发宽度变化
    currentWidth = 480.2
    observerCallback!([], {} as ResizeObserver)
    rafCallbacks.shift()!(32)
    expect(result.viewportWidth.value).toBe(480)

    result.fitImage()
    expect(result.scale.value).toBeCloseTo(0.5)
    const resize = (width: number) => {
      currentWidth = width
      observerCallback!([], {} as ResizeObserver)
      rafCallbacks.shift()!(48)
    }
    resize(320)
    expect(result.scale.value).toBeCloseTo(0.4)
    result.zoomIn()
    resize(240)
    expect(result.scale.value).toBeCloseTo(0.5)
    result.fitImage()
    expect(result.scale.value).toBeCloseTo(0.3)
    result.showOriginalSize()
    resize(200)
    expect(result.scale.value).toBe(1)

    wrapper.unmount()
    expect(disconnectMock).toHaveBeenCalled()
  })
})
