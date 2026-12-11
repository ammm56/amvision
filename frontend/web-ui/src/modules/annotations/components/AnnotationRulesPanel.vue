<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ArrowDown, ArrowUp, Pencil, Plus } from '@lucide/vue'
import { useFeedbackStore } from '@/app/stores/feedback.store'
import { useSessionStore } from '@/app/stores/session.store'
import Button from '@/shared/ui/components/Button.vue'
import ConfirmDialog from '@/shared/ui/components/ConfirmDialog.vue'
import ResourceMenu from '@/shared/ui/components/ResourceMenu.vue'
import SideDrawer from '@/shared/ui/components/SideDrawer.vue'
import ResourceTable from '@/shared/ui/data-display/ResourceTable.vue'
import StatusBadge from '@/shared/ui/data-display/StatusBadge.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import AnnotationColorPicker from './AnnotationColorPicker.vue'
import * as api from '../services/annotation.service'
import { useAnnotationText } from '../composables/useAnnotationText'

const props = defineProps<{ job: api.AnnotationJob }>()
const emit = defineEmits<{ updated: [] }>()

const session = useSessionStore()
const feedback = useFeedbackStore()
const { text, typeName } = useAnnotationText()

const writable = computed(() => session.hasScopes(['annotations:write']))
const manageable = computed(() => session.hasScopes(['annotations:manage']))
const canEditAny = computed(() => writable.value || manageable.value)

const cloneValue = <T,>(value: T): T => JSON.parse(JSON.stringify(value)) as T

const draftRules = ref<api.Rules>(cloneValue(props.job.rules))
watch(
  () => props.job.rules,
  nextRules => {
    draftRules.value = cloneValue(nextRules)
  },
  { deep: true },
)

const categoryDrawerOpen = ref(false)
const editingIndex = ref<number | null>(null)
const catForm = ref<api.Category>({
  id: 0,
  name: '',
  color: '#3385ff',
  shortcut: '',
  description: '',
  enabled: true,
})
const instructionsDrawerOpen = ref(false)
const instructionsInput = ref('')
const anomalyRequiredInput = ref(false)

const previewError = ref('')
const busy = ref(false)
const confirmAffected = ref<number | null>(null)
const pendingRules = ref<api.Rules | null>(null)
const pendingRequestId = ref(crypto.randomUUID())
const impactMessage = computed(() => {
  const disabled = pendingRules.value?.categories.find(
    next => !next.enabled && props.job.rules.categories.some(current => current.id === next.id && current.enabled),
  )
  const count = confirmAffected.value ?? 0
  return disabled
    ? text(`停用「${disabled.name}」后，将重算 ${count} 张样本的标注状态和修订版本。已画对象保留。`,
        `Disabling “${disabled.name}” will recompute the status and revision of ${count} samples. Existing objects are retained.`)
    : text(`将重算 ${count} 张样本的标注状态和修订版本。已画对象保留。`,
        `The status and revision of ${count} samples will be recomputed. Existing objects are retained.`)
})

function sourceSummary(job: api.AnnotationJob) {
  if (job.source.kind === 'image_batch') return text('未标注图片 ZIP', 'Image ZIP')
  const name = job.source.dataset_id || text('数据集', 'Dataset')
  return job.source.version_number ? `${name} v${job.source.version_number}` : name
}

function openAddCategory() {
  editingIndex.value = null
  const nextId = Math.max(-1, ...draftRules.value.categories.map(c => c.id)) + 1
  const idx = draftRules.value.categories.length
  const palette = ['#3385ff', '#f59e0b', '#10b981', '#c262ec', '#ef4444', '#06b6d4']
  catForm.value = {
    id: nextId,
    name: '',
    color: palette[idx % palette.length]!,
    shortcut: idx < 9 ? String(idx + 1) : '',
    description: '',
    enabled: true,
  }
  previewError.value = ''
  categoryDrawerOpen.value = true
}

function openEditCategory(index: number) {
  const item = draftRules.value.categories[index]
  if (!item) return
  editingIndex.value = index
  catForm.value = { shortcut: '', ...cloneValue(item) }
  previewError.value = ''
  categoryDrawerOpen.value = true
}

function openEditInstructions() {
  instructionsInput.value = draftRules.value.instructions
  anomalyRequiredInput.value = !!draftRules.value.anomaly_region_required
  previewError.value = ''
  instructionsDrawerOpen.value = true
}

function buildUpdatedCategoryRules(): api.Rules {
  const cloned = cloneValue(draftRules.value)
  const item: api.Category = {
    ...catForm.value,
    name: catForm.value.name.trim(),
    shortcut: (catForm.value.shortcut || '').trim(),
    description: catForm.value.description.trim(),
  }
  if (editingIndex.value === null) cloned.categories.push(item)
  else cloned.categories[editingIndex.value] = item
  return cloned
}

function buildReorderedCategoryRules(index: number, delta: -1 | 1): api.Rules | null {
  const target = index + delta
  if (target < 0 || target >= draftRules.value.categories.length) return null
  const cloned = cloneValue(draftRules.value)
  const [moved] = cloned.categories.splice(index, 1)
  if (!moved) return null
  cloned.categories.splice(target, 0, moved)
  return cloned
}

function categoryMenuItems(index: number) {
  const items = [{ id: 'edit', label: text('编辑属性', 'Edit class'), icon: Pencil }]
  if (manageable.value && index > 0) {
    items.push({ id: 'up', label: text('上移顺序', 'Move up'), icon: ArrowUp })
  }
  if (manageable.value && index < draftRules.value.categories.length - 1) {
    items.push({ id: 'down', label: text('下移顺序', 'Move down'), icon: ArrowDown })
  }
  return items
}

async function handleCategoryMenuAction(index: number, actionId: string) {
  if (actionId === 'edit') {
    openEditCategory(index)
    return
  }
  if (actionId === 'up' || actionId === 'down') {
    const next = buildReorderedCategoryRules(index, actionId === 'up' ? -1 : 1)
    if (next) await submitRules(next)
  }
}

async function submitRules(nextRules: api.Rules) {
  previewError.value = ''
  busy.value = true
  try {
    const preview = await api.updateRules(props.job.id, props.job.revision, nextRules, false, true)
    const affected = preview.affected_samples ?? 0
    if (affected > 0) {
      pendingRules.value = nextRules
      pendingRequestId.value = crypto.randomUUID()
      confirmAffected.value = affected
      return
    }
    await api.updateRules(props.job.id, props.job.revision, nextRules, true, false, crypto.randomUUID())
    categoryDrawerOpen.value = false
    instructionsDrawerOpen.value = false
    feedback.success(text('类别与规则已保存', 'Classes and rules saved'))
    emit('updated')
  } catch (e) {
    previewError.value = String(e instanceof Error ? e.message : e)
  } finally {
    busy.value = false
  }
}

async function confirmInvalidation() {
  if (!pendingRules.value) return
  busy.value = true
  previewError.value = ''
  try {
    await api.updateRules(
      props.job.id,
      props.job.revision,
      pendingRules.value,
      true,
      false,
      pendingRequestId.value,
    )
    confirmAffected.value = null
    pendingRules.value = null
    categoryDrawerOpen.value = false
    instructionsDrawerOpen.value = false
    feedback.success(text('类别与规则已更新，受影响样本标注状态已同步重算', 'Rules updated; affected sample statuses recomputed'))
    emit('updated')
  } catch (e) {
    previewError.value = String(e instanceof Error ? e.message : e)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <section class="ann-rules-panel">
    <div class="ann-meta-bar">
      <div class="ann-meta-item">
        <small>{{ text('任务类型', 'Task type') }}</small>
        <strong>{{ typeName(job.task_type) }}</strong>
      </div>
      <div class="ann-meta-item">
        <small>{{ text('数据来源', 'Source') }}</small>
        <strong>{{ sourceSummary(job) }}</strong>
      </div>
      <div class="ann-meta-item">
        <small>{{ text('规则版本', 'Rules revision') }}</small>
        <strong>r{{ job.rules_revision }}</strong>
      </div>
      <div style="margin-left: auto; display: inline-flex; gap: 8px; flex-wrap: wrap">
        <Button v-if="canEditAny" size="sm" variant="secondary" @click="openEditInstructions">
          <Pencil :size="14" />
          {{ text('编辑规则说明', 'Edit instructions') }}
        </Button>
        <Button v-if="manageable" size="sm" variant="primary" @click="openAddCategory">
          <Plus :size="14" />
          {{ text('添加类别', 'Add class') }}
        </Button>
      </div>
    </div>

    <div v-if="job.rules.instructions || job.task_type === 'anomaly' || (job.task_type === 'pose' && job.rules.keypoint_names.length)" class="annotation-panel ann-instructions-card">
      <strong>{{ text('作业标注规范', 'Job annotation guidelines') }}</strong>
      <p v-if="job.rules.instructions" class="ann-instructions-text">{{ job.rules.instructions }}</p>
      <p v-else class="annotation-muted">{{ text('未填写额外说明。', 'No additional instructions.') }}</p>
      <span v-if="job.task_type === 'anomaly'" class="annotation-muted">
        {{
          job.rules.anomaly_region_required
            ? text('要求：异常样本必须绘制缺陷区域。', 'Rule: Anomalous samples require a defect region.')
            : text('允许：异常样本可仅标记图像级标签或附加缺陷区域。', 'Rule: Defect regions are optional on anomalous samples.')
        }}
      </span>
      <div v-if="job.task_type === 'pose' && job.rules.keypoint_names.length" class="ann-pose-rules">
        <div class="ann-pose-rules__group">
          <small class="annotation-muted">{{ text('关键点顺序', 'Keypoint order') }}</small>
          <div class="ann-pose-rules__pills">
            <span v-for="(kp, kpIdx) in job.rules.keypoint_names" :key="kp" class="ann-check-pill">
              #{{ kpIdx + 1 }} {{ kp }}
            </span>
          </div>
        </div>
        <div v-if="job.rules.skeleton.length" class="ann-pose-rules__group">
          <small class="annotation-muted">{{ text('骨架连接', 'Skeleton links') }}</small>
          <div class="ann-pose-rules__pills">
            <span v-for="[a, b] in job.rules.skeleton" :key="`${a}-${b}`" class="ann-status-pill is-neutral">
              {{ job.rules.keypoint_names[a] ?? `#${a + 1}` }} ↔ {{ job.rules.keypoint_names[b] ?? `#${b + 1}` }}
            </span>
          </div>
        </div>
      </div>
    </div>

    <ResourceTable class="ann-table-wrap ann-table ann-rules-table" :label="text('标注类别表', 'Classes table')">
        <colgroup>
          <col class="col-rule-id" />
          <col class="col-rule-color" />
          <col class="col-rule-name" />
          <col class="col-rule-key" />
          <col class="col-rule-desc" />
          <col class="col-rule-state" />
          <col v-if="canEditAny" class="col-rule-actions" />
        </colgroup>
        <thead>
          <tr>
            <th>{{ text('编号', 'ID') }}</th>
            <th>{{ text('颜色', 'Color') }}</th>
            <th>{{ text('类别名称', 'Class name') }}</th>
            <th>{{ text('快捷键', 'Shortcut') }}</th>
            <th>{{ text('标注说明', 'Description') }}</th>
            <th>{{ text('状态', 'Status') }}</th>
            <th v-if="canEditAny">{{ text('操作', 'Actions') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="(cat, idx) in job.rules.categories" :key="cat.id">
            <td class="ann-num">#{{ cat.id }}</td>
            <td>
              <span class="ann-color-dot" :style="{ background: cat.color }" />
            </td>
            <td :title="cat.name">
              <strong class="ann-ellipsis">{{ cat.name }}</strong>
              <small v-if="cat.description" class="ann-rule-description" :title="cat.description">{{ cat.description }}</small>
            </td>
            <td>
              <kbd v-if="cat.shortcut" class="ann-keycap">{{ cat.shortcut }}</kbd>
              <span v-else class="annotation-muted">—</span>
            </td>
            <td :title="cat.description || ''"><span class="ann-ellipsis">{{ cat.description || '—' }}</span></td>
            <td>
              <StatusBadge
                with-dot
                :tone="cat.enabled ? 'success' : 'neutral'"
                :label="cat.enabled ? text('启用', 'Enabled') : text('已停用', 'Disabled')"
              />
            </td>
            <td v-if="canEditAny" class="ann-actions-cell">
              <div class="ann-row-actions">
                <Button size="sm" variant="ghost" class="ui-button--row-view" @click="openEditCategory(idx)">
                  {{ text('编辑', 'Edit') }}
                </Button>
                <ResourceMenu
                  :label="text('更多操作', 'More actions') + ' ' + cat.name"
                  :items="categoryMenuItems(idx)"
                  @action="handleCategoryMenuAction(idx, $event)"
                />
              </div>
            </td>
          </tr>
        </tbody>
    </ResourceTable>

    <SideDrawer
      :open="categoryDrawerOpen"
      :title="editingIndex === null ? text('新增类别', 'Add class') : text('编辑类别规则', 'Edit class rules')"
      :close-label="text('关闭', 'Close')"
      size="compact"
      plain
      :busy="busy"
      @close="categoryDrawerOpen = false"
    >
      <div class="ann-drawer-form">
        <InlineError v-if="previewError" :message="previewError" />
        <label class="ann-drawer-field">
          <span class="ann-drawer-field__label">{{ text('类别名称', 'Class name') }} *</span>
          <input v-model="catForm.name" :disabled="!manageable || busy" maxlength="255" />
        </label>
        <div class="ann-drawer-row">
          <div class="ann-drawer-field">
            <span class="ann-drawer-field__label">{{ text('显示颜色', 'Color') }}</span>
            <AnnotationColorPicker
              v-model="catForm.color"
              :disabled="busy"
              :aria-label="text('显示颜色', 'Color')"
            />
          </div>
          <label class="ann-drawer-field" style="flex: 1">
            <span class="ann-drawer-field__label">{{ text('快捷键（如 1–9）', 'Shortcut (e.g. 1–9)') }}</span>
            <input v-model="catForm.shortcut" maxlength="8" :disabled="busy" />
          </label>
        </div>
        <label class="ann-drawer-field">
          <span class="ann-drawer-field__label">{{ text('标注说明', 'Description') }}</span>
          <textarea v-model="catForm.description" :disabled="!manageable || busy" maxlength="2000" />
        </label>
        <label v-if="editingIndex !== null" class="ann-inline-check">
          <input v-model="catForm.enabled" type="checkbox" :disabled="!manageable || busy" />
          <span>{{ text('启用该类别', 'Enable this class') }}</span>
        </label>
        <p class="annotation-muted">
          {{
            manageable
              ? text('修改颜色或快捷键不会影响已标注样本；改名或停用类别会检查并重算受影响样本状态。', 'Color or shortcut edits preserve annotated samples; renaming or disabling recalculates affected samples.')
              : text('当前账号具备编辑权限，可调整展示颜色和快捷键。', 'With write scope you can customize class color and shortcut.')
          }}
        </p>
      </div>
      <template #footer>
        <Button variant="secondary" :disabled="busy" @click="categoryDrawerOpen = false">
          {{ text('取消', 'Cancel') }}
        </Button>
        <Button
          variant="primary"
          :loading="busy"
          :disabled="!catForm.name.trim()"
          @click="submitRules(buildUpdatedCategoryRules())"
        >
          {{ text('检查并保存', 'Check & save') }}
        </Button>
      </template>
    </SideDrawer>

    <SideDrawer
      :open="instructionsDrawerOpen"
      :title="text('编辑标注规则说明', 'Edit annotation instructions')"
      :close-label="text('关闭', 'Close')"
      size="compact"
      plain
      :busy="busy"
      @close="instructionsDrawerOpen = false"
    >
      <div class="ann-drawer-form">
        <InlineError v-if="previewError" :message="previewError" />
        <label v-if="job.task_type === 'anomaly'" class="ann-inline-check">
          <input v-model="anomalyRequiredInput" type="checkbox" :disabled="!manageable || busy" />
          <span>{{ text('异常样本必须标注缺陷区域', 'Require defect region on anomalous samples') }}</span>
        </label>
        <label class="ann-drawer-field">
          <span class="ann-drawer-field__label">{{ text('标注规范说明', 'Instructions') }}</span>
          <textarea v-model="instructionsInput" :disabled="!manageable || busy" maxlength="10000" style="min-height: 160px" />
        </label>
      </div>
      <template #footer>
        <Button variant="secondary" :disabled="busy" @click="instructionsDrawerOpen = false">
          {{ text('取消', 'Cancel') }}
        </Button>
        <Button
          v-if="manageable"
          variant="primary"
          :loading="busy"
          @click="submitRules({ ...draftRules, instructions: instructionsInput, anomaly_region_required: job.task_type === 'anomaly' ? anomalyRequiredInput : undefined })"
        >
          {{ text('检查并保存', 'Check & save') }}
        </Button>
      </template>
    </SideDrawer>

    <Teleport to="body">
      <ConfirmDialog
        v-if="confirmAffected !== null"
        :title="text('确认规则变更影响范围', 'Confirm rule change impact')"
        :message="impactMessage"
        :confirm-label="text('确认保存', 'Confirm save')"
        :cancel-label="text('取消', 'Cancel')"
        confirm-variant="primary"
        :busy="busy"
        @cancel="confirmAffected = null; pendingRules = null"
        @confirm="confirmInvalidation"
      >
        <InlineError v-if="previewError" :message="previewError" />
      </ConfirmDialog>
    </Teleport>
  </section>
</template>

<style scoped>
.ann-rules-panel {
  display: grid;
  gap: 16px;
}
.ann-instructions-card {
  display: grid;
  gap: 6px;
  padding: 14px 16px;
}
.ann-instructions-text {
  margin: 0;
  font-size: 13px;
  color: var(--am-text);
  white-space: pre-wrap;
}
.ann-drawer-row {
  display: flex;
  gap: 14px;
  align-items: flex-end;
}
.ann-inline-check {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  color: var(--am-text);
  cursor: pointer;
}
.ann-pose-rules {
  display: grid;
  gap: 8px;
  margin-top: 4px;
}
.ann-pose-rules__group {
  display: grid;
  gap: 4px;
}
.ann-pose-rules__pills {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.ann-rules-panel { container-type: inline-size; }
.ann-rule-description { display: none; }
.ann-rules-table .col-rule-id { width: 64px; }
.ann-rules-table .col-rule-color { width: 64px; }
.ann-rules-table .col-rule-name { width: 22%; }
.ann-rules-table .col-rule-key { width: 84px; }
.ann-rules-table .col-rule-desc { width: auto; }
.ann-rules-table .col-rule-state { width: 88px; }
.ann-rules-table .col-rule-actions { width: 108px; }
@media (max-width: 1120px) {
  .ann-rules-table .col-rule-id { width: 54px; }
  .ann-rules-table .col-rule-color { width: 52px; }
  .ann-rules-table .col-rule-name { width: 24%; }
  .ann-rules-table .col-rule-key { width: 68px; }
  .ann-rules-table .col-rule-state { width: 78px; }
  .ann-rules-table .col-rule-actions { width: 96px; }
}
@container (max-width: 540px) {
  .ann-rules-table .col-rule-id { width: 44px; }
  .ann-rules-table .col-rule-color { width: 42px; }
  .ann-rules-table .col-rule-name { width: auto; }
  .ann-rules-table .col-rule-key { width: 56px; }
  .ann-rules-table .col-rule-state { width: 66px; }
  .ann-rules-table .col-rule-actions { width: 86px; }
  .ann-rules-table .col-rule-desc,
  .ann-rules-table tr > :nth-child(5) { display: none; }
  .ann-rules-table td, .ann-rules-table th { padding-inline: 6px; }
  .ann-rule-description { display: block; color: var(--am-text-muted); overflow-wrap: anywhere; }
}
</style>
