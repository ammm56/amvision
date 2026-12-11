import { mount } from '@vue/test-utils'
import { expect, it } from 'vitest'
import { i18n } from '@/platform/i18n'
import type { AnnotationObject } from '../services/annotation.service'
import AutoAnnotationResultPanel from './AutoAnnotationResultPanel.vue'

it('shows a whole-image prediction and an independent vertex list for each segmentation ring', async () => {
  const object: AnnotationObject = {
    id: 'object-1', category_id: 1, bbox: null, keypoints: [], rotation: 0, rle: null,
    polygons: [[0, 0, 10, 0, 10, 10, 0, 10]], holes: [[2, 2, 3, 4, 4, 2]],
  }
  const view = mount(AutoAnnotationResultPanel, {
    props: {
      task: 'classification', categories: [{ id: 1, name: '螺母', color: '#4682bf', enabled: true, description: '' }],
      item: { sample_id: 's1', file_name: 'part.jpg', width: 24, height: 20,
        objects: [object], scores: [0.96], elapsed_ms: 18, error: null },
    },
    global: { plugins: [i18n] },
  })
  expect(view.text()).toContain('96%')
  expect(view.find('details').exists()).toBe(false)
  await view.setProps({ task: 'segmentation' })
  expect(view.findAll('details tbody').map(body => body.findAll('tr').length)).toEqual([4, 3])
  await view.get('[data-tab-id="properties"]').trigger('click')
  expect(view.text()).toContain('part.jpg')
  expect(view.text()).toContain('24 × 20 px')
  view.unmount()
})

it('keeps a visible point at the image origin distinct from a missing point', () => {
  const view = mount(AutoAnnotationResultPanel, {
    props: {
      task: 'pose', categories: [], pointNames: ['nose', 'eye', 'ear'],
      item: {
        sample_id: 'pose-1', file_name: 'part.jpg', width: 80, height: 80, scores: [0.9], elapsed_ms: 6, error: null,
        objects: [{
          id: 'person', category_id: 1, bbox: [0, 0, 80, 80], rotation: 0, rle: null, polygons: [], holes: [],
          keypoints: [[0, 0, 2], [12.345, 45.678, 1], [0, 0, 0]],
        }],
      },
    },
    global: { plugins: [i18n] },
  })
  const cells = view.findAll('tbody tr').map(row => row.findAll('td').map(cell => cell.text()))
  expect(cells.map(row => row[0])).toEqual(['0, 0', '12.35, 45.68', '—'])
  expect(new Set(cells.map(row => row[1])).size).toBe(3)
  view.unmount()
})
