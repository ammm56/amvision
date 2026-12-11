import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { expect, it, vi } from 'vitest'
import { i18n } from '@/platform/i18n'
import { ApiError } from '@/shared/api/error'
import FilePicker from '@/shared/ui/components/FilePicker.vue'
import SegmentedButtonGroup from '@/shared/ui/components/SegmentedButtonGroup.vue'
import AnnotationFrameResults from './AnnotationFrameResults.vue'
import AppendSamplesDrawer from './AppendSamplesDrawer.vue'
import * as api from '../services/annotation.service'

vi.mock('../services/annotation.service', () => ({
  appendSamples: vi.fn(),
  editedFrameBatch: vi.fn(),
  getJob: vi.fn(),
  getVideoBatchOperation: vi.fn(),
  uploadVideoBatch: vi.fn(),
}))

it('keeps video edits for a second confirmation after the job revision changes', async () => {
  const job: api.AnnotationJob = {
    id: 'job', name: 'Assembly', project_id: 'project', state: 'available', revision: 2, task_type: 'detection',
    rules_revision: 1, rules: { categories: [], instructions: '', keypoint_names: [], skeleton: [] },
    source: { kind: 'image_batch' }, counts: { unannotated: 50 }, updated_at: '',
  }
  vi.mocked(api.uploadVideoBatch).mockResolvedValue({ task_id: 'extract', state: 'queued' })
  vi.mocked(api.getVideoBatchOperation).mockResolvedValue({
    task_id: 'extract', state: 'succeeded', progress: { percent: 100 }, error: null,
    result: {
      image_batch_id: 'original', extracted_frames: 12, file_name: 'assembly_frames.zip',
      skipped_duplicates: 0, scanned_frames: 12, fps: 25, size: 200, sha256: 'digest',
    },
  })
  vi.mocked(api.editedFrameBatch).mockResolvedValue('edited')
  vi.mocked(api.appendSamples)
    .mockRejectedValueOnce(new ApiError(409, { message: '作业已更新，请重新确认追加图片' }))
    .mockResolvedValueOnce({ task_id: 'append', job_id: 'job' })
  vi.mocked(api.getJob).mockResolvedValue({ ...job, revision: 3, counts: { unannotated: 56 } })
  const page = mount(AppendSamplesDrawer, {
    props: { open: true, job },
    global: {
      plugins: [createPinia(), i18n],
      stubs: {
        SideDrawer: { template: '<section><slot /><footer><slot name="footer" /></footer></section>' },
        AnnotationFrameResults: true,
        AnnotationVideoPlayer: true,
      },
    },
  })
  const click = (label: string) => page.findAll('button').find(button => button.text() === label)!.trigger('click')
  try {
    page.getComponent(SegmentedButtonGroup).vm.$emit('update:modelValue', 'video')
    await flushPromises()
    page.getComponent(FilePicker).vm.$emit('update:modelValue', new File(['video'], 'assembly.mp4'))
    await flushPromises()
    await click('开始抽取帧图片')
    await flushPromises()
    await click('下一步')
    const edits = { 1: { crop: [5, 6, 90, 80] }, 2: { excluded: true }, 3: { excluded: true } }
    page.getComponent(AnnotationFrameResults).vm.$emit('editing', true)
    await flushPromises()
    expect(page.find('.ann-append-steps').exists()).toBe(false)
    expect(page.findAll('footer button')).toHaveLength(0)
    page.getComponent(AnnotationFrameResults).vm.$emit('update:modelValue', edits)
    page.getComponent(AnnotationFrameResults).vm.$emit('editing', false)
    await flushPromises()
    expect(page.find('.ann-append-steps [aria-current="step"]').text()).toContain('抽帧与整理')
    await click('下一步')
    expect(page.text()).toContain('追加后预计 60 张')
    await click('确认追加到作业')
    await flushPromises()
    expect(page.text()).toContain('上次读取 50 张')
    expect(page.text()).not.toContain('追加后预计')
    expect(page.emitted('appended')).toBeUndefined()
    await click('刷新并重新核对')
    await flushPromises()
    expect(page.text()).toContain('追加后预计 66 张')
    expect(api.appendSamples).toHaveBeenCalledTimes(1)
    await click('确认追加到作业')
    await flushPromises()
    expect(api.editedFrameBatch).toHaveBeenLastCalledWith('project', 'original', 12, edits, expect.any(AbortSignal))
    expect(api.appendSamples).toHaveBeenLastCalledWith('job', 3, 'edited', '', expect.any(String))
    expect(page.emitted('appended')).toEqual([['append']])
  } finally {
    page.unmount()
  }
})
