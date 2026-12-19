<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { Brush, Eye, EyeOff, Lock, Merge, Pentagon, Settings2, Split, Trash2, Unlock } from '@lucide/vue'
import Button from '@/shared/ui/components/Button.vue'
import Select from '@/shared/ui/components/Select.vue'
import TabList from '@/shared/ui/navigation/TabList.vue'
import PosePointList from './PosePointList.vue'
import * as api from '../services/annotation.service'
import { describeInstanceMask, formatCoord, roundCoord, type InstanceVertex } from '../services/instance-mask'
import { useAnnotationText } from '../composables/useAnnotationText'

const props = defineProps<{
  job: api.AnnotationJob
  sample: api.AnnotationSample
  draft: api.Draft
  selectedId: string | null
  hiddenIds: string[]
  lockedIds?: string[]
  selectedIds?: string[]
  readOnly: boolean
  editorMode: 'manual' | 'interactive'
  semanticBusy: boolean
  saving: boolean
  dirty: boolean
  conflict: boolean
  pointIndex: number
  showAssistTab?: boolean
}>()

const emit = defineEmits<{
  selectObject: [id: string | null]
  toggleHidden: [id: string]
  toggleLock: [id: string]
  toggleSelectObject: [id: string]
  batchChangeClass: [categoryId: number]
  batchDelete: []
  clearMultiSelect: []
  deleteObject: [id: string]
  changeClass: [categoryId: number]
  classify: [categoryId: number]
  clearClassification: []
  changeBox: [index: number, value: number]
  changeAngle: [value: number]
  changeVertex: [vertex: InstanceVertex, axis: 0 | 1, value: number]
  splitMaskComponents: []
  mergeSameClass: []
  placePoint: [index: number]
  setVisibility: [index: number, value: number]
}>()

const router = useRouter()
const { text } = useAnnotationText()

const activeTab = ref<'objects' | 'properties' | 'assist'>('objects')
const semanticLayers = ref<HTMLElement | null>(null)
const panelBody = ref<HTMLElement | null>(null)
const assistAvailable = computed(() => props.editorMode === 'interactive' && props.showAssistTab)
function showObjects() { activeTab.value = 'objects' }
defineExpose({ semanticLayers, showObjects })
watch(
  assistAvailable,
  available => {
    if (available) {
      activeTab.value = 'assist'
    } else if (activeTab.value === 'assist') {
      activeTab.value = 'objects'
    }
  },
  { immediate: true },
)
watch(activeTab, () => { if (panelBody.value) panelBody.value.scrollTop = 0 }, { flush: 'post' })

const tabs = computed(() => [
  ...(assistAvailable.value
    ? [{ id: 'assist', label: text('交互引擎', 'Assist Engine') }]
    : []),
  { id: 'objects', label: text('对象', 'Objects'), count: props.editorMode === 'interactive' ? props.draft.objects.length : props.draft.objects.length || undefined },
  { id: 'properties', label: text('属性', 'Properties') },
])

const currentObject = computed(() =>
  props.draft.objects.find(o => o.id === props.selectedId) ?? null,
)

const vertex = defineModel<InstanceVertex | null>('vertex', { default: null })
const rings = computed(() => {
  const object = currentObject.value
  if (!object) return []
  return [...object.polygons.map((points, ring) => ({ hole:false, ring, points })),
    ...(object.holes ?? []).map((points, ring) => ({ hole:true, ring, points }))]
})
const activeRing = computed(() => rings.value.find(r => r.hole === vertex.value?.hole && r.ring === vertex.value.ring) ?? rings.value[0])
const activeRingIndex = computed(() => activeRing.value ? rings.value.indexOf(activeRing.value) : 0)
const ringOptions = computed(() => rings.value.map((r, i) => ({
  value: i,
  label: `${r.hole ? text('孔洞', 'Hole') : text('外轮廓', 'Contour')} ${r.ring + 1} · ${r.points.length / 2} ${text('点', 'points')}`,
})))
const activeVertex = computed(() => {
  const ring = activeRing.value
  const point = vertex.value
  if (ring && point && ring.hole === point.hole && ring.ring === point.ring) return point.index
})
function pickRing(value: unknown) {
  const ring = rings.value[Number(value)]
  if (ring) vertex.value = { hole: ring.hole, ring: ring.ring, index: 0 }
}

function isRleObject(obj: api.AnnotationObject): boolean {
  return Boolean(obj.rle && !obj.polygons.length)
}

const currentRleSummary = computed(() => {
  const object = currentObject.value
  if (!object || !['segmentation', 'anomaly'].includes(props.job.task_type) || !object.rle || activeRing.value) return null
  return describeInstanceMask(object, props.sample.width, props.sample.height)
})

const canMergeSameClass = computed(() => {
  const object = currentObject.value
  if (!object || props.job.task_type !== 'anomaly' || props.readOnly || currentLocked.value) return false
  const locked = new Set(props.lockedIds ?? [])
  return props.draft.objects.some(
    candidate => candidate.id !== object.id && candidate.category_id === object.category_id && !locked.has(candidate.id),
  )
})

function changeVertexCoordinate(event: Event, axis: 0 | 1) {
  const input = event.target as HTMLInputElement
  const selectedVertex = vertex.value
  if (!selectedVertex || activeVertex.value === undefined) return
  if (!Number.isFinite(input.valueAsNumber)) {
    const currentVal = activeRing.value?.points[selectedVertex.index + axis]
    input.value = typeof currentVal === 'number' ? formatCoord(currentVal) : ''
    return
  }
  emit('changeVertex', selectedVertex, axis, roundCoord(input.valueAsNumber))
  void nextTick(() => {
    const nextVal = activeRing.value?.points[selectedVertex.index + axis]
    input.value = typeof nextVal === 'number' ? formatCoord(nextVal) : ''
  })
}

const boxValues = computed(() => {
  const box = currentObject.value?.bbox
  if (!box) return []
  const [x, y, width, height] = box
  return props.job.task_type === 'obb' ? [x + width / 2, y + height / 2, width, height] : box
})

function changeBoxCoordinate(event: Event, index: number) {
  const input = event.target as HTMLInputElement
  emit('changeBox', index, input.valueAsNumber)
  void nextTick(() => { input.value = String(Number(boxValues.value[index]?.toFixed(1))) })
}

function changeAngle(event: Event) {
  const input = event.target as HTMLInputElement
  emit('changeAngle', input.valueAsNumber)
  void nextTick(() => { input.value = String(Number(currentObject.value?.rotation.toFixed(2))) })
}
const currentLocked = computed(() =>
  !!currentObject.value && (props.lockedIds ?? []).includes(currentObject.value.id),
)

const supportsMultiSelect = computed(() =>
  ['detection', 'obb'].includes(props.job.task_type),
)

const enabledCategories = computed(() =>
  props.job.rules.categories.filter(c => c.enabled),
)

const batchCategory = ref(0)
watch(
  enabledCategories,
  list => {
    if (list.length && !list.some(c => c.id === batchCategory.value)) {
      batchCategory.value = list[0]!.id
    }
  },
  { immediate: true },
)

function categoryFor(categoryId: number) {
  return props.job.rules.categories.find(c => c.id === categoryId)
}

function objectDisplayName(obj: api.AnnotationObject, index: number) {
  const cat = categoryFor(obj.category_id)
  return `${cat?.name || `#${obj.category_id}`} ${index + 1}`
}
</script>

<template>
  <aside class="ann-right-panel annotation-panel">
    <TabList
      v-model="activeTab"
      :tabs="tabs"
      :label="text('检查面板', 'Inspector panel')"
      variant="underline"
      class="ann-right-panel__tabs"
    />

    <div ref="panelBody" class="ann-right-panel__body">
      <div v-if="job.task_type === 'semantic-segmentation'" v-show="activeTab === 'objects'" class="ann-panel-block">
        <strong>{{ text('语义掩膜图层', 'Semantic mask') }}</strong>
        <div ref="semanticLayers" />
        <p class="annotation-muted">
          {{ text('锁定类别像素受画笔保护，忽略像素不参与训练与指标计算。', 'Locked classes are protected from brush strokes. Ignored pixels are excluded from training and metrics.') }}
        </p>
        <div v-if="draft.semantic_mask" class="ann-meta-compact">
          <div>
            <small>{{ text('有效像素', 'Valid pixels') }}</small>
            <strong>{{ draft.semantic_mask.valid_pixels.toLocaleString() }} / {{ (sample.width * sample.height).toLocaleString() }}</strong>
          </div>
          <div>
            <small>{{ text('覆盖类别数', 'Active classes') }}</small>
            <strong>{{ draft.semantic_mask.category_ids.length }}</strong>
          </div>
        </div>
      </div>
      <template v-if="activeTab === 'objects'">
        <template v-if="job.task_type === 'classification'">
          <div class="ann-panel-block">
            <div class="ann-panel-heading">
              <strong>{{ text('图像级类别（单标签）', 'Image class (single label)') }}</strong>
              <button
                type="button"
                class="ann-link-btn"
                @click="router.push(`/annotations/${encodeURIComponent(job.id)}`)"
              >
                <Settings2 :size="13" />
                {{ text('管理规则', 'Rules') }}
              </button>
            </div>
            <div class="ann-classify-list">
              <button
                v-for="(c, idx) in enabledCategories"
                :key="c.id"
                type="button"
                class="ann-classify-card"
                :class="{ 'is-selected': draft.objects[0]?.category_id === c.id }"
                :disabled="readOnly"
                @click="emit('classify', c.id)"
              >
                <span class="ann-classify-card__left">
                  <span class="ann-color-dot" :style="{ background: c.color }" />
                  <strong>{{ c.name }}</strong>
                </span>
                <kbd class="ann-keycap">{{ c.shortcut || (idx < 9 ? idx + 1 : '') }}</kbd>
              </button>
            </div>
            <Button
              v-if="!readOnly"
              size="sm"
              variant="secondary"
              :disabled="!draft.objects.length"
              @click="emit('clearClassification')"
            >
              {{ text('清除标签', 'Clear class') }}
            </Button>
          </div>
        </template>

        <template v-else-if="job.task_type !== 'semantic-segmentation'">
          <div class="ann-panel-block">
            <div class="ann-panel-heading">
              <strong>{{ text('类别', 'Classes') }}</strong>
              <button
                type="button"
                class="ann-link-btn"
                @click="router.push(`/annotations/${encodeURIComponent(job.id)}`)"
              >
                <Settings2 :size="13" />
                {{ text('管理规则', 'Rules') }}
              </button>
            </div>
            <div class="ann-category-badges">
              <span v-for="(c, idx) in enabledCategories" :key="c.id" class="ann-cat-pill">
                <i class="ann-color-dot" :style="{ background: c.color }" />
                <span>{{ c.name }}</span>
                <small v-if="c.shortcut || idx < 9" class="annotation-muted">{{ c.shortcut || idx + 1 }}</small>
              </span>
            </div>
          </div>

          <div class="ann-panel-block">
            <div class="ann-panel-heading">
              <strong>
                {{ job.task_type === 'anomaly' ? text('缺陷区域列表', 'Defect regions') : text('对象列表', 'Object list') }}
                ({{ draft.objects.length }})
              </strong>
              <span v-if="supportsMultiSelect && !readOnly && (selectedIds?.length ?? 0) > 1" class="annotation-muted" style="font-size: 12px">
                {{ text('已选', 'Selected') }} {{ selectedIds?.length }}
              </span>
            </div>

            <div
              v-if="supportsMultiSelect && !readOnly && (selectedIds?.length ?? 0) > 1"
              class="ann-batch-bar"
            >
              <div class="ann-batch-bar__row">
                <Select
                  v-model="batchCategory"
                  floating
                  :aria-label="text('批量修改类别', 'Batch change class')"
                  :options="enabledCategories.map(c => ({ value: c.id, label: c.name }))"
                />
                <Button size="sm" variant="secondary" @click="emit('batchChangeClass', batchCategory)">
                  {{ text('批量改类', 'Reclass') }}
                </Button>
              </div>
              <div class="ann-batch-bar__row">
                <Button size="sm" variant="danger" @click="emit('batchDelete')">
                  {{ text('批量删除', 'Delete selected') }}
                </Button>
                <Button size="sm" variant="ghost" @click="emit('clearMultiSelect')">
                  {{ text('清空多选', 'Clear') }}
                </Button>
              </div>
            </div>

            <div v-if="draft.objects.length" class="ann-object-list">
              <div
                v-for="(object, idx) in draft.objects"
                :key="object.id"
                class="ann-object-row"
                :class="{
                  'is-current': object.id === selectedId || (selectedIds ?? []).includes(object.id),
                  'is-hidden': hiddenIds.includes(object.id),
                  'is-locked': (lockedIds ?? []).includes(object.id),
                }"
              >
                <input
                  v-if="supportsMultiSelect && !readOnly"
                  type="checkbox"
                  class="ann-object-row__check"
                  :checked="(selectedIds ?? []).includes(object.id)"
                  :aria-label="text('多选对象', 'Multi-select object') + ' ' + objectDisplayName(object, idx)"
                  @click.stop
                  @change="emit('toggleSelectObject', object.id)"
                />
                <button
                  type="button"
                  class="ann-icon-btn"
                  :title="hiddenIds.includes(object.id) ? text('显示对象', 'Show') : text('隐藏对象', 'Hide')"
                  :aria-label="hiddenIds.includes(object.id) ? text('显示对象', 'Show') : text('隐藏对象', 'Hide')"
                  @click.stop="emit('toggleHidden', object.id)"
                >
                  <component :is="hiddenIds.includes(object.id) ? EyeOff : Eye" :size="14" />
                </button>
                <button
                  type="button"
                  class="ann-icon-btn"
                  :class="{ 'is-locked-btn': (lockedIds ?? []).includes(object.id) }"
                  :title="(lockedIds ?? []).includes(object.id) ? text('解锁对象（本会话）', 'Unlock object') : text('锁定对象（本会话防误改）', 'Lock object (session only)')"
                  :aria-label="(lockedIds ?? []).includes(object.id) ? text('解锁对象', 'Unlock') : text('锁定对象', 'Lock')"
                  @click.stop="emit('toggleLock', object.id)"
                >
                  <component :is="(lockedIds ?? []).includes(object.id) ? Lock : Unlock" :size="14" />
                </button>
                <button
                  type="button"
                  class="ann-object-row__select"
                  @click="emit('selectObject', object.id)"
                >
                  <i class="ann-color-dot" :style="{ background: categoryFor(object.category_id)?.color || '#3385ff' }" />
                  <span class="ann-object-row__name">{{ objectDisplayName(object, idx) }}</span>
                  <span
                    v-if="['anomaly', 'segmentation'].includes(job.task_type)"
                    class="ann-object-row__kind"
                    :title="isRleObject(object) ? text('像素掩膜', 'Pixel mask') : text('多边形轮廓', 'Polygon contour')"
                  >
                    <component :is="isRleObject(object) ? Brush : Pentagon" :size="12" />
                  </span>
                </button>
                <button
                  v-if="!readOnly"
                  type="button"
                  class="ann-icon-btn is-danger"
                  :disabled="(lockedIds ?? []).includes(object.id)"
                  :title="(lockedIds ?? []).includes(object.id) ? text('对象已锁定，解锁后可删除', 'Locked object cannot be deleted') : text('删除对象', 'Delete')"
                  :aria-label="text('删除对象', 'Delete')"
                  @click.stop="emit('deleteObject', object.id)"
                >
                  <Trash2 :size="14" />
                </button>
              </div>
            </div>
            <p v-else class="annotation-muted">
              {{ text('暂无标注对象，可在左侧选择工具绘制。', 'No objects yet. Select a tool on the left rail to draw.') }}
            </p>
          </div>

          <div v-if="currentObject" class="ann-panel-block ann-current-box">
            <div class="ann-panel-heading">
              <strong>
                {{ text('当前对象', 'Selected') }}：
                <span :style="{ color: categoryFor(currentObject.category_id)?.color }">
                  {{ categoryFor(currentObject.category_id)?.name }}
                </span>
              </strong>
              <button
                v-if="currentLocked"
                type="button"
                class="ann-link-btn"
                @click="emit('toggleLock', currentObject.id)"
              >
                <Lock :size="12" />
                {{ text('已锁定 · 解锁', 'Locked · Unlock') }}
              </button>
            </div>

            <div class="ann-drawer-field">
              <span class="ann-drawer-field__label">{{ text('所属类别', 'Class') }}</span>
              <Select
                :model-value="currentObject.category_id"
                floating
                :disabled="readOnly || currentLocked"
                :aria-label="text('修改对象类别', 'Change class')"
                :options="enabledCategories.map(c => ({ value: c.id, label: c.name }))"
                @update:model-value="emit('changeClass', Number($event))"
              />
            </div>

            <PosePointList
              v-if="job.task_type === 'pose'"
              :object="currentObject"
              :rules="job.rules"
              :revision="job.rules_revision"
              :index="pointIndex"
              :readonly="readOnly || currentLocked"
              @select="emit('placePoint', $event)"
              @visibility="(idx, val) => emit('setVisibility', idx, val)"
            />

            <label v-if="job.task_type === 'obb'" class="ann-drawer-field">
              <span class="ann-drawer-field__label">
                {{ text('旋转角度 (°)', 'Angle (°)') }}
                <small class="annotation-muted">{{ text('按 Shift 15° 吸附', 'Shift snaps 15°') }}</small>
              </span>
              <input
                type="number"
                step="0.1"
                class="ann-compact-input"
                :disabled="readOnly || currentLocked"
                :value="Number(currentObject.rotation.toFixed(2))"
                @change="changeAngle"
              />
            </label>

            <template v-if="['segmentation', 'anomaly'].includes(job.task_type) && activeRing">
              <Select
                :model-value="activeRingIndex"
                floating
                :aria-label="text('轮廓', 'Contour')"
                :options="ringOptions"
                @update:model-value="pickRing($event)"
              />
              <div class="ann-point-table">
                <table>
                  <colgroup>
                    <col style="width: 48px" />
                    <col />
                    <col />
                  </colgroup>
                  <thead>
                    <tr>
                      <th>{{ text('顶点', 'Vertex') }}</th>
                      <th class="is-num">X</th>
                      <th class="is-num">Y</th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr v-for="i in Math.floor(activeRing.points.length / 2)" :key="i" :class="{ active: activeVertex === 2 * i - 2 }">
                      <td>
                        <button type="button" :aria-pressed="activeVertex === 2 * i - 2" @click="vertex = { hole: activeRing.hole, ring: activeRing.ring, index: 2 * i - 2 }">
                          P{{ String(i).padStart(2, '0') }}
                        </button>
                      </td>
                      <td v-for="axis in [0, 1] as const" :key="axis" class="is-num">
                        <input
                          v-if="activeVertex === 2 * i - 2 && !readOnly && !currentLocked"
                          type="number"
                          step="0.01"
                          min="0"
                          :max="axis === 0 ? sample.width : sample.height"
                          class="ann-compact-input ann-point-input"
                          :aria-label="`P${String(i).padStart(2, '0')} ${axis === 0 ? 'X' : 'Y'}`"
                          :value="formatCoord(activeRing.points[2 * i - 2 + axis]!)"
                          @change="changeVertexCoordinate($event, axis)"
                        />
                        <template v-else>{{ formatCoord(activeRing.points[2 * i - 2 + axis]!) }}</template>
                      </td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </template>

            <div
              v-else-if="currentRleSummary"
              class="ann-rle-summary"
              data-rle-mask-summary
            >
              <div class="ann-rle-summary__header">
                <Brush :size="13" />
                <strong>{{ text('像素掩膜', 'Pixel mask') }}</strong>
              </div>
              <div class="ann-meta-compact">
                <div>
                  <small>{{ text('缺陷面积', 'Mask area') }}</small>
                  <strong>{{ currentRleSummary.pixelCount.toLocaleString() }} px</strong>
                </div>
                <div>
                  <small>{{ text('整图占比', 'Coverage') }}</small>
                  <strong>{{ (currentRleSummary.ratio * 100).toFixed(2) }}%</strong>
                </div>
                <div>
                  <small>{{ text('独立连通区', 'Components') }}</small>
                  <strong>{{ currentRleSummary.componentCount }}</strong>
                </div>
                <div v-if="currentRleSummary.bbox">
                  <small>{{ text('外接尺寸', 'Bounds W×H') }}</small>
                  <strong>{{ formatCoord(currentRleSummary.bbox[2]) }} × {{ formatCoord(currentRleSummary.bbox[3]) }}</strong>
                </div>
              </div>
              <div v-if="currentRleSummary.bbox" class="ann-rle-summary__bbox">
                <span>X {{ formatCoord(currentRleSummary.bbox[0]) }}</span>
                <span>Y {{ formatCoord(currentRleSummary.bbox[1]) }}</span>
              </div>
              <div v-if="job.task_type === 'anomaly' && !readOnly && !currentLocked" class="ann-rle-summary__actions">
                <Button
                  size="sm"
                  variant="secondary"
                  :disabled="currentRleSummary.componentCount <= 1"
                  @click="emit('splitMaskComponents')"
                >
                  <Split :size="13" />
                  {{ text('按连通域拆分', 'Split regions') }}
                </Button>
                <Button
                  size="sm"
                  variant="secondary"
                  :disabled="!canMergeSameClass"
                  @click="emit('mergeSameClass')"
                >
                  <Merge :size="13" />
                  {{ text('合并同类', 'Merge class') }}
                </Button>
              </div>
            </div>
            <div v-if="currentObject.bbox && job.task_type !== 'segmentation'" class="ann-box-grid">
              <label v-for="(label, index) in job.task_type === 'obb' ? [text('中心 X', 'Center X'), text('中心 Y', 'Center Y'), 'W', 'H'] : ['X', 'Y', 'W', 'H']" :key="label" class="ann-box-cell">
                <span>{{ label }}</span>
                <input
                  type="number"
                  class="ann-compact-input"
                  :value="Number(boxValues[index]!.toFixed(1))"
                  :disabled="readOnly || currentLocked"
                  :min="index < 2 ? 0 : 0.01"
                  step="0.5"
                  @change="changeBoxCoordinate($event, index)"
                />
              </label>
            </div>
          </div>
        </template>
      </template>

      <template v-else-if="activeTab === 'properties'">
        <div class="ann-panel-block">
          <strong>{{ text('样本基础信息', 'Sample properties') }}</strong>
          <div class="ann-meta-compact">
            <div>
              <small>{{ text('文件名', 'File') }}</small>
              <strong style="overflow-wrap: anywhere">{{ sample.file_name }}</strong>
            </div>
            <div>
              <small>{{ text('原图分辨率', 'Dimensions') }}</small>
              <strong>{{ sample.width }} × {{ sample.height }}</strong>
            </div>
            <div>
              <small>{{ text('当前修订', 'Revision') }}</small>
              <strong>r{{ sample.revision }} · 规则 r{{ job.rules_revision }}</strong>
            </div>
            <div>
              <small>{{ text('对象数量', 'Objects') }}</small>
              <strong>{{ draft.objects.length }}</strong>
            </div>
          </div>
        </div>
        <div v-if="job.rules.instructions" class="ann-panel-block">
          <strong>{{ text('标注规范指引', 'Guidelines') }}</strong>
          <p class="annotation-muted" style="white-space: pre-wrap">{{ job.rules.instructions }}</p>
        </div>
      </template>

      <div v-if="assistAvailable" v-show="activeTab === 'assist'" class="ann-right-panel__assist">
        <slot name="assist" />
      </div>

      <div v-if="draft.disposition === 'skipped'" class="ann-panel-block ann-skip-callout">
        <strong>{{ text('已标记跳过', 'Sample skipped') }}</strong>
        <p style="margin: 0; font-size: 12px">{{ draft.reason }}</p>
      </div>
    </div>

    <footer v-if="(dirty || conflict) && !readOnly" class="ann-right-panel__footer">
      <div class="ann-unsynced-note" role="status">
        {{ text('存在本地未同步的修改', 'Local unsaved changes pending sync') }}
      </div>
    </footer>
  </aside>
</template>

<style scoped>
.ann-point-table {
  max-height: 260px;
  overflow-y: auto;
  overflow-x: hidden;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-sm);
  background: var(--am-surface-soft);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}
.ann-point-table table {
  width: 100%;
  border-collapse: collapse;
  text-align: left;
  table-layout: fixed;
}
.ann-point-table th,
.ann-point-table td {
  padding: 5px 6px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  border-bottom: 1px solid var(--am-border);
}
.ann-point-table th {
  position: sticky;
  top: 0;
  z-index: 1;
  background: var(--am-surface);
  color: var(--am-text-muted);
  font-weight: 600;
}
.ann-point-table tbody tr:last-child td {
  border-bottom: 0;
}
.ann-point-table .is-num {
  text-align: right;
}
.ann-point-table tr.active {
  background: var(--am-brand-soft);
}
.ann-point-table button {
  padding: 0;
  color: inherit;
  border: 0;
  background: transparent;
  font: inherit;
  cursor: pointer;
}
.ann-point-table .ann-point-input {
  width: 100%;
  box-sizing: border-box;
  min-height: 26px !important;
  padding: 2px 4px !important;
  text-align: right;
  font-size: 12px;
}
.ann-object-row__kind {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  margin-left: auto;
  color: var(--am-text-muted);
}
.ann-rle-summary {
  display: grid;
  gap: 8px;
  padding: 10px;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-sm);
  background: var(--am-surface-soft);
  font-variant-numeric: tabular-nums;
}
.ann-rle-summary__header {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: var(--am-text-strong);
}
.ann-rle-summary__bbox {
  display: flex;
  align-items: center;
  gap: 12px;
  font-size: 12px;
  color: var(--am-text-muted);
}
.ann-rle-summary__actions {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  padding-top: 4px;
  border-top: 1px solid var(--am-border);
}
.ann-right-panel {
  display: grid;
  grid-template-rows: auto minmax(0, 1fr) auto;
  padding: 0;
  min-height: 0;
  min-width: 0;
  overflow: hidden;
}
.ann-right-panel__tabs {
  padding: 4px 8px 0;
  border-bottom: 1px solid var(--am-border);
  width: 100%;
  box-sizing: border-box;
  overflow: hidden;
}
.ann-right-panel__tabs.local-tabs--underline {
  display: flex;
  width: 100%;
  gap: 2px;
  overflow-x: visible;
}
.ann-right-panel__tabs :deep(.local-tabs__tab) {
  flex: 1 1 0;
  min-width: 0;
  min-height: 40px;
  padding-inline: 6px;
  gap: 3px;
  white-space: nowrap;
}
.ann-right-panel__assist { min-width: 0; }
.ann-right-panel__body {
  overflow-y: auto;
  overflow-x: hidden;
  padding: 12px;
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  align-content: start;
  gap: 14px;
  min-width: 0;
}
.ann-right-panel__footer {
  padding: 10px 12px;
  border-top: 1px solid var(--am-border);
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 8px;
}
.ann-panel-block {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 8px;
  min-width: 0;
}
.ann-panel-block strong {
  font-size: 13px;
  color: var(--am-text-strong);
}
.ann-panel-heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.ann-link-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  border: 0;
  background: transparent;
  color: var(--am-brand-primary);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
  padding: 2px 4px;
}
.ann-link-btn:hover {
  text-decoration: underline;
}
.ann-category-badges {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.ann-cat-pill {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 3px 8px;
  border: 1px solid var(--am-border);
  border-radius: 5px;
  background: var(--am-surface-soft);
  font-size: 12px;
}
.ann-classify-list {
  display: grid;
  gap: 8px;
}
.ann-classify-card {
  display: flex;
  align-items: center;
  justify-content: space-between;
  width: 100%;
  padding: 10px 12px;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-sm);
  background: var(--am-surface);
  color: inherit;
  cursor: pointer;
}
.ann-classify-card:hover:not(:disabled) {
  background: var(--am-hover-surface);
}
.ann-classify-card.is-selected {
  border-color: var(--am-brand-primary);
  background: var(--am-action-soft);
}
.ann-classify-card__left {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}
.ann-batch-bar {
  display: grid;
  gap: 6px;
  padding: 8px;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-sm);
  background: var(--am-surface-soft);
}
.ann-batch-bar__row {
  display: flex;
  align-items: center;
  gap: 6px;
}
.ann-batch-bar__row > :first-child {
  flex: 1 1 auto;
  min-width: 0;
}
.ann-object-list {
  display: grid;
  gap: 4px;
}
.ann-object-row {
  display: flex;
  align-items: center;
  gap: 3px;
  padding: 4px 6px;
  border: 1px solid transparent;
  border-radius: var(--am-radius-sm);
}
.ann-object-row__check {
  flex: 0 0 auto;
  margin: 0 2px 0 0;
  cursor: pointer;
}
.ann-object-row:hover {
  background: var(--am-hover-surface);
}
.ann-object-row.is-current {
  border-color: var(--am-brand-primary);
  background: var(--am-action-soft);
}
.ann-object-row.is-hidden {
  opacity: 0.55;
}
.ann-object-row.is-locked {
  border-style: dashed;
}
.ann-object-row__select {
  flex: 1 1 auto;
  display: flex;
  align-items: center;
  gap: 7px;
  min-width: 0;
  border: 0;
  background: transparent;
  color: inherit;
  font: inherit;
  font-size: 13px;
  text-align: left;
  cursor: pointer;
  padding: 4px 2px;
}
.ann-object-row__name {
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.ann-icon-btn {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 22px;
  height: 22px;
  border: 0;
  border-radius: 4px;
  background: transparent;
  color: var(--am-text-muted);
  cursor: pointer;
}
.ann-icon-btn:disabled {
  opacity: 0.35;
  cursor: not-allowed;
}
.ann-icon-btn.is-locked-btn {
  color: #d97706;
}
.ann-icon-btn:hover {
  background: var(--am-surface-muted);
  color: var(--am-text-strong);
}
.ann-icon-btn.is-danger:hover {
  color: #dc2626;
}
.ann-current-box {
  border-top: 1px solid var(--am-border);
  padding-top: 12px;
}
.ann-box-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
}
.ann-box-cell {
  display: grid;
  gap: 4px;
  min-width: 0;
  font-size: 12px;
  color: var(--am-text-muted);
}
.ann-compact-input {
  width: 100%;
  min-width: 0;
  box-sizing: border-box;
  min-height: 32px !important;
  padding: 5px 8px !important;
  font-variant-numeric: tabular-nums;
}
.ann-meta-compact {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px;
}
.ann-meta-compact > div {
  display: grid;
  gap: 2px;
  min-width: 0;
}
.ann-meta-compact small {
  font-size: 11px;
  color: var(--am-text-muted);
}
.ann-tag-chip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 3px 8px;
  border: 1px solid var(--am-border);
  border-radius: 999px;
  background: var(--am-surface-soft);
  color: var(--am-text);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
}
.ann-tag-chip:hover {
  border-color: var(--am-brand-primary);
}
.ann-issue-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.ann-record-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  gap: 8px;
}
.ann-record-list li {
  display: grid;
  gap: 2px;
  padding: 8px;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-sm);
  font-size: 12px;
}
.ann-review-callout,
.ann-skip-callout {
  padding: 10px;
  border-radius: var(--am-radius-sm);
  border: 1px solid color-mix(in srgb, #f59e0b 40%, var(--am-border));
  background: color-mix(in srgb, #f59e0b 10%, var(--am-surface));
}
.ann-unsynced-note {
  font-size: 12px;
  color: #b4690e;
  background: color-mix(in srgb, #f59e0b 12%, var(--am-surface));
  border: 1px solid color-mix(in srgb, #f59e0b 35%, var(--am-border));
  border-radius: var(--am-radius-sm);
  padding: 6px 8px;
  text-align: center;
}
.ann-right-footer-btns {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
</style>
