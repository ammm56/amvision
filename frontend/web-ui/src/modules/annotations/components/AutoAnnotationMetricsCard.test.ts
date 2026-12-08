import { mount } from '@vue/test-utils'
import { afterEach, describe, expect, it } from 'vitest'
import { i18n } from '@/platform/i18n'
import AutoAnnotationMetricsCard from './AutoAnnotationMetricsCard.vue'

let wrapper: ReturnType<typeof mount> | undefined

afterEach(() => {
  wrapper?.unmount()
  wrapper = undefined
})

describe('AutoAnnotationMetricsCard', () => {
  it('shows honest notice when no approved reference samples exist', () => {
    wrapper = mount(AutoAnnotationMetricsCard, {
      props: {
        iouThreshold: 0.5,
        metrics: {
          available: false,
          reason: 'no_approved_reference_samples',
          reference_sample_count: 0,
          total_run_samples: 4,
          task_type: 'detection',
          geometry_mode: 'bbox',
          iou_threshold: 0.5,
          gt_count: 0,
          pred_count: 0,
          tp: 0,
          fp: 0,
          fn: 0,
          precision: null,
          recall: null,
          f1: null,
          mean_iou: null,
          per_class: [],
        },
      },
      global: { plugins: [i18n] },
    })

    expect(wrapper.text()).toContain('暂无参考样本')
    expect(wrapper.text()).toContain('暂无已复核样本')
  })

  it('renders overall KPIs, per-class metrics table, and emits iou threshold change', async () => {
    wrapper = mount(AutoAnnotationMetricsCard, {
      props: {
        iouThreshold: 0.5,
        metrics: {
          available: true,
          reason: null,
          reference_sample_count: 2,
          total_run_samples: 4,
          task_type: 'detection',
          geometry_mode: 'bbox',
          iou_threshold: 0.5,
          gt_count: 3,
          pred_count: 4,
          tp: 3,
          fp: 1,
          fn: 0,
          precision: 0.75,
          recall: 1.0,
          f1: 0.8571,
          mean_iou: 0.88,
          per_class: [
            {
              category_id: 0,
              category_name: 'bolt',
              color: '#3385ff',
              gt_count: 3,
              pred_count: 4,
              tp: 3,
              fp: 1,
              fn: 0,
              precision: 0.75,
              recall: 1.0,
              f1: 0.8571,
              mean_iou: 0.88,
            },
          ],
        },
      },
      global: { plugins: [i18n] },
    })

    const text = wrapper.text()
    expect(text).toContain('基于 2 张已复核参考样本')
    expect(text).toContain('75.0%')
    expect(text).toContain('100.0%')
    expect(text).toContain('85.7%')
    expect(text).toContain('88.0%')
    expect(text).toContain('bolt')

    await wrapper.get('button[aria-label="评估 IoU 阈值"]').trigger('click')
    const opt75 = Array.from(document.body.querySelectorAll('[role="option"], button')).find(el =>
      el.textContent?.includes('0.75'),
    ) as HTMLElement | undefined
    expect(opt75).toBeTruthy()
    opt75!.click()
    await wrapper.vm.$nextTick()
    expect(wrapper.emitted('update:iouThreshold')).toEqual([[0.75]])
  })
})
