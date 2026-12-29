import { mount, flushPromises, enableAutoUnmount } from '@vue/test-utils'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { i18n, setI18nLocale } from '@/platform/i18n'
import RecalibrateModel from '@/modules/models/components/RecalibrateModel.vue'
import Select from '@/shared/ui/components/Select.vue'
import { listDatasetVersionPage } from '@/modules/datasets/services/dataset-workspace.service'
import { recalibrateAnomalyVersion, resolveModelSubmission } from '@/modules/models/services/model.service'

const push = vi.hoisted(() => vi.fn())
vi.mock('vue-router', () => ({ useRouter: () => ({ push }) }))
vi.mock('@/modules/datasets/services/dataset-workspace.service', () => ({ listDatasetVersionPage: vi.fn() }))
vi.mock('@/modules/models/services/model.service', () => ({ recalibrateAnomalyVersion: vi.fn(), resolveModelSubmission: vi.fn() }))

enableAutoUnmount(afterEach)
beforeEach(async () => {
  vi.resetAllMocks()
  sessionStorage.clear()
  await setI18nLocale('zh-CN')
  const source = {
    dataset_version_id: 'val', version_number: 3, display_name: '检测', dataset_id: 'ds',
    project_id: 'p', task_type: 'anomaly', created_at: null, sample_count: 5, category_count: 2,
    object_count: 0, split_counts: { val: 5 }, metadata: {},
  }
  vi.mocked(listDatasetVersionPage).mockImplementation(async query => ({
    items: query.offset ? [source] : [{ ...source, dataset_version_id: 'only-test', split_counts: { test: 5 } }],
    total: 2, offset: Number(query.offset), limit: 1,
  }))
})

async function open(datasetId: string) {
  const wrapper = mount(RecalibrateModel, {
    props: { projectId: 'p', versionId: 'model', label: 'test', datasetId, principal: 'op' },
    global: { plugins: [i18n], stubs: { SideDrawer: { props: ['open'], template: '<div v-if="open"><slot/><slot name="footer"/></div>' } } },
  })
  await wrapper.get('button').trigger('click')
  await flushPromises()
  return wrapper
}

it('只列本项目有验证集的版本，原版本不可用时不自动改选', async () => {
  const wrapper = await open('only-test')
  const select = wrapper.getComponent(Select)
  expect(select.props('options')).toEqual([{ label: '检测 · v3 · val 5', value: 'val' }])
  expect(select.props('modelValue')).toBe('')
  expect(wrapper.findAll('button').at(-1)?.attributes('disabled')).toBeDefined()
  expect(recalibrateAnomalyVersion).not.toHaveBeenCalled()
})

it('提交响应丢失后从回执找回任务，不再提交第二次', async () => {
  vi.mocked(recalibrateAnomalyVersion).mockRejectedValueOnce(new Error('offline'))
  vi.mocked(resolveModelSubmission).mockResolvedValue({status:'accepted', task_id:'cal-task'})
  const wrapper = await open('val')
  await wrapper.findAll('button').at(-1)!.trigger('click')
  await flushPromises()
  expect(recalibrateAnomalyVersion).toHaveBeenCalledWith('p', 'model', 'val', expect.any(String))
  await wrapper.findAll('button').at(-1)!.trigger('click')
  await flushPromises()
  expect(resolveModelSubmission).toHaveBeenCalledWith('p', vi.mocked(recalibrateAnomalyVersion).mock.calls[0][3])
  expect(push).toHaveBeenCalledWith('/models/anomaly/training-tasks/cal-task')
  expect(recalibrateAnomalyVersion).toHaveBeenCalledTimes(1)
})

it('显示来源数据，改选其他标定版本时提示复核且不自动提交', async () => {
  const wrapper = await open('only-test')
  expect(wrapper.get('.calibration-source').text()).toContain('检测 · v3')
  expect(wrapper.find('.calibration-warning').exists()).toBe(false)
  wrapper.getComponent(Select).vm.$emit('update:modelValue', 'val')
  await flushPromises()
  expect(wrapper.get('.calibration-warning').text()).toContain('所选版本与来源数据不同')
  expect(recalibrateAnomalyVersion).not.toHaveBeenCalled()
})
