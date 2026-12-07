<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { Eye, EyeOff, Lock, RotateCcw, Settings2, SkipForward, Trash2, Unlock } from '@lucide/vue'
import { formatSystemDateTime } from '@/shared/formatters/date-time'
import Button from '@/shared/ui/components/Button.vue'
import Select from '@/shared/ui/components/Select.vue'
import TabList from '@/shared/ui/navigation/TabList.vue'
import PosePointList from './PosePointList.vue'
import * as api from '../services/annotation.service'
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
  reviewMode: boolean
  canReview: boolean
  semanticBusy: boolean
  saving: boolean
  dirty: boolean
  conflict: boolean
  pointIndex: number
  records: { id: string; action: string; actor: string; created_at: string; payload: Record<string, unknown> }[]
  returnReason: string
  showAssistTab?: boolean
  pendingCandidateCount?: number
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
  placePoint: [index: number]
  setVisibility: [index: number, value: number]
  openSkip: []
  unskip: []
  'update:returnReason': [value: string]
  submitReturn: []
}>()

const router = useRouter()
const { text } = useAnnotationText()

const activeTab = ref<'objects' | 'properties' | 'assist' | 'issues' | 'records'>('objects')
watch(
  () => props.reviewMode,
  isReview => {
    activeTab.value = isReview ? 'objects' : 'objects'
  },
  { immediate: true },
)

const tabs = computed(() =>
  props.reviewMode
    ? [
        { id: 'objects', label: text('对象', 'Objects'), count: props.draft.objects.length || undefined },
        { id: 'issues', label: text('问题', 'Issues') },
        { id: 'records', label: text('记录', 'Records'), count: sampleRecords.value.length || undefined },
      ]
    : [
        { id: 'objects', label: text('对象', 'Objects'), count: props.draft.objects.length || undefined },
        { id: 'properties', label: text('属性', 'Properties') },
        ...(props.showAssistTab
          ? [{ id: 'assist', label: text('AI 辅助', 'AI Assist'), count: props.pendingCandidateCount || undefined }]
          : []),
      ],
)

const currentObject = computed(() =>
  props.draft.objects.find(o => o.id === props.selectedId) ?? null,
)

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

const sampleRecords = computed(() =>
  props.records.filter(r => r.payload?.sample_id === props.sample.id),
)

const commonIssueTags = computed(() => [
  text('边界偏大/偏小', 'Inaccurate bounds'),
  text('类别错误', 'Wrong class'),
  text('存在漏标目标', 'Missing target'),
  text('多余误标', 'False positive'),
])

function categoryFor(categoryId: number) {
  return props.job.rules.categories.find(c => c.id === categoryId)
}

function objectDisplayName(obj: api.AnnotationObject, index: number) {
  const cat = categoryFor(obj.category_id)
  return `${cat?.name || `#${obj.category_id}`} ${index + 1}`
}

function appendIssueSnippet(snippet: string) {
  const base = props.returnReason.trim()
  emit('update:returnReason', base ? `${base}；${snippet}` : snippet)
}

function selectIssueObject(obj: api.AnnotationObject, index: number) {
  emit('selectObject', obj.id)
  const label = objectDisplayName(obj, index)
  if (!props.returnReason.includes(label)) {
    appendIssueSnippet(`[${label}] `)
  }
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

    <div class="ann-right-panel__body">
      <template v-if="activeTab === 'objects'">
        <template v-if="job.task_type === 'semantic-segmentation'">
          <div class="ann-panel-block">
            <strong>{{ text('语义掩膜图层', 'Semantic mask') }}</strong>
            <p class="annotation-muted">
              {{ text('每个像素对应一个类别；锁定类别像素受画笔保护，忽略像素不参与训练与指标计算。', 'One label per pixel. Locked classes are protected from brush strokes.') }}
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
        </template>

        <template v-else-if="job.task_type === 'classification'">
          <div class="ann-panel-block">
            <div class="ann-panel-heading">
              <strong>{{ text('图像级类别（单标签）', 'Image class (single label)') }}</strong>
              <button
                type="button"
                class="ann-link-btn"
                @click="router.push(`/annotations/${encodeURIComponent(job.id)}/rules`)"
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

        <template v-else>
          <div class="ann-panel-block">
            <div class="ann-panel-heading">
              <strong>{{ text('类别', 'Classes') }}</strong>
              <button
                type="button"
                class="ann-link-btn"
                @click="router.push(`/annotations/${encodeURIComponent(job.id)}/rules`)"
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
                @change="emit('changeAngle', ($event.target as HTMLInputElement).valueAsNumber)"
              />
            </label>

            <div v-if="currentObject.bbox && job.task_type !== 'segmentation'" class="ann-box-grid">
              <label v-for="(label, index) in ['X', 'Y', 'W', 'H']" :key="label" class="ann-box-cell">
                <span>{{ label }}</span>
                <input
                  type="number"
                  class="ann-compact-input"
                  :value="Number(currentObject.bbox[index]!.toFixed(1))"
                  :disabled="readOnly || currentLocked"
                  :min="index < 2 ? 0 : 0.01"
                  step="0.5"
                  @change="emit('changeBox', index, Number(($event.target as HTMLInputElement).value))"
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

      <template v-else-if="activeTab === 'assist' && !reviewMode">
        <slot name="assist" />
      </template>

      <template v-else-if="activeTab === 'issues'">
        <div class="ann-panel-block">
          <strong>{{ text('退回原因填写', 'Return reason') }} *</strong>
          <div v-if="draft.objects.length" class="ann-issue-objects">
            <small class="annotation-muted">{{ text('点击对象快捷引用问题对象：', 'Reference an object:') }}</small>
            <div class="ann-category-badges">
              <button
                v-for="(obj, idx) in draft.objects"
                :key="obj.id"
                type="button"
                class="ann-tag-chip"
                @click="selectIssueObject(obj, idx)"
              >
                <i class="ann-color-dot" :style="{ background: categoryFor(obj.category_id)?.color || '#3385ff' }" />
                {{ objectDisplayName(obj, idx) }}
              </button>
            </div>
          </div>
          <div class="ann-category-badges">
            <button
              v-for="preset in commonIssueTags"
              :key="preset"
              type="button"
              class="ann-tag-chip"
              @click="appendIssueSnippet(preset)"
            >
              + {{ preset }}
            </button>
          </div>
          <textarea
            :value="returnReason"
            maxlength="2000"
            style="min-height: 110px; width: 100%; box-sizing: border-box"
            :placeholder="text('请描述需要修改的问题，退回后将流转回标注草稿状态', 'Describe what should be corrected')"
            @input="emit('update:returnReason', ($event.target as HTMLTextAreaElement).value)"
          />
          <div class="ann-issue-footer">
            <small class="annotation-muted">{{ returnReason.length }}/2000</small>
            <div class="ann-row-actions">
              <Button size="sm" variant="ghost" :disabled="!returnReason" @click="emit('update:returnReason', '')">
                {{ text('清空', 'Clear') }}
              </Button>
              <Button
                size="sm"
                variant="danger"
                :disabled="!canReview || !returnReason.trim()"
                @click="emit('submitReturn')"
              >
                {{ text('确认退回', 'Confirm return') }}
              </Button>
            </div>
          </div>
        </div>
      </template>

      <template v-else-if="activeTab === 'records'">
        <div class="ann-panel-block">
          <strong>{{ text('当前样本操作记录', 'Sample history') }}</strong>
          <ul v-if="sampleRecords.length" class="ann-record-list">
            <li v-for="rec in sampleRecords" :key="rec.id">
              <strong>{{ rec.action }}</strong>
              <span>{{ rec.actor }} · {{ formatSystemDateTime(rec.created_at, 'minutes') }}</span>
              <small v-if="typeof rec.payload?.reason === 'string' && rec.payload.reason" class="annotation-muted">
                {{ rec.payload.reason }}
              </small>
            </li>
          </ul>
          <p v-else class="annotation-muted">{{ text('暂无当前样本的操作记录。', 'No records for this sample yet.') }}</p>
        </div>
      </template>

      <div v-if="sample.review.reason" class="ann-panel-block ann-review-callout">
        <strong>{{ text('上次复核备注', 'Last review note') }}</strong>
        <p style="margin: 0; font-size: 12px">{{ sample.review.reason }}</p>
      </div>

      <div v-if="draft.disposition === 'skipped'" class="ann-panel-block ann-skip-callout">
        <strong>{{ text('已标记跳过', 'Sample skipped') }}</strong>
        <p style="margin: 0; font-size: 12px">{{ draft.reason }}</p>
      </div>
    </div>

    <footer class="ann-right-panel__footer">
      <div v-if="(dirty || conflict) && !readOnly" class="ann-unsynced-note" role="status">
        {{ text('存在本地未同步的修改', 'Local unsaved changes pending sync') }}
      </div>
      <div v-if="!readOnly" class="ann-right-footer-btns">
        <Button
          size="sm"
          variant="secondary"
          :disabled="semanticBusy || (job.task_type === 'semantic-segmentation' && saving)"
          @click="emit('openSkip')"
        >
          <SkipForward :size="14" />
          {{ text('跳过样本', 'Skip sample') }}
        </Button>
        <Button
          v-if="draft.disposition === 'skipped'"
          size="sm"
          variant="secondary"
          :disabled="semanticBusy || (job.task_type === 'semantic-segmentation' && saving)"
          @click="emit('unskip')"
        >
          <RotateCcw :size="14" />
          {{ text('恢复处理', 'Resume annotation') }}
        </Button>
      </div>
    </footer>
  </aside>
</template>

<style scoped>
.ann-right-panel {
  display: grid;
  grid-template-rows: auto minmax(0, 1fr) auto;
  padding: 0;
  min-height: 0;
  overflow: hidden;
}
.ann-right-panel__tabs {
  padding: 4px 8px 0;
  border-bottom: 1px solid var(--am-border);
  width: 100%;
  box-sizing: border-box;
  overflow: hidden;
}
.ann-right-panel__tabs :deep(.local-tabs--underline) {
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
}
.ann-right-panel__body {
  overflow-y: auto;
  overflow-x: hidden;
  padding: 12px;
  display: grid;
  align-content: start;
  gap: 14px;
}
.ann-right-panel__footer {
  padding: 10px 12px;
  border-top: 1px solid var(--am-border);
  display: grid;
  gap: 8px;
}
.ann-panel-block {
  display: grid;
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
