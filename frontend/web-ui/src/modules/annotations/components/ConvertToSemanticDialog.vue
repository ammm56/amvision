<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ArrowDown, ArrowUp, Layers } from '@lucide/vue'
import Button from '@/shared/ui/components/Button.vue'
import ConfirmDialog from '@/shared/ui/components/ConfirmDialog.vue'
import Select from '@/shared/ui/components/Select.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import * as api from '../services/annotation.service'
import { useAnnotationText } from '../composables/useAnnotationText'

const props = defineProps<{
  job: api.AnnotationJob
}>()

const emit = defineEmits<{
  close: []
  created: [result: { job_id: string; task_id: string }]
}>()

const { text } = useAnnotationText()

const name = ref(`${props.job.name}（${text('语义分割', 'Semantic')}）`.slice(0, 120))
const sourceVersionId = ref<string>('')
const scope = ref<'all' | 'annotated'>('all')
const versions = ref<api.AnnotationVersion[]>([])
const orderedCategoryIds = ref<number[]>(props.job.rules.categories.map(c => c.id))
const loadingVersions = ref(false)
const submitting = ref(false)
const error = ref('')
let requestId = crypto.randomUUID()

watch([name, sourceVersionId, scope, orderedCategoryIds], () => {
  requestId = crypto.randomUUID()
}, { deep: true })

const categoryById = computed(() =>
  new Map(props.job.rules.categories.map(c => [c.id, c])),
)

const versionOptions = computed(() => [
  { value: '', label: text(`当前草稿 (修订 r${props.job.revision})`, `Current draft (r${props.job.revision})`) },
  ...versions.value.map(v => ({
    value: v.id,
    label: `v${v.number} (${text('已固定版本', 'Frozen version')})${v.description ? ` · ${v.description}` : ''}`,
  })),
])

async function loadVersions() {
  loadingVersions.value = true
  try {
    const res = await api.listVersions(props.job.id, { offset: 0, limit: 50 })
    versions.value = res.items
  } catch {
    versions.value = []
  } finally {
    loadingVersions.value = false
  }
}

function movePriority(index: number, delta: -1 | 1) {
  const target = index + delta
  if (target < 0 || target >= orderedCategoryIds.value.length) return
  const next = [...orderedCategoryIds.value]
  const [item] = next.splice(index, 1)
  next.splice(target, 0, item!)
  orderedCategoryIds.value = next
}

async function submit() {
  const trimmed = name.value.trim()
  if (!trimmed || submitting.value) return
  submitting.value = true
  error.value = ''
  try {
    const res = await api.convertToSemantic(props.job.id, {
      request_id: requestId,
      name: trimmed,
      source_version_id: sourceVersionId.value || null,
      scope: scope.value,
      category_priority: orderedCategoryIds.value,
      expected_revision: props.job.revision,
    })
    emit('created', res)
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    submitting.value = false
  }
}

void loadVersions()
</script>

<template>
  <ConfirmDialog
    :title="text('实例分割转为语义分割作业', 'Convert Instance to Semantic Job')"
    :confirm-label="text('开始转换生成新作业', 'Create semantic job')"
    :cancel-label="text('取消', 'Cancel')"
    confirm-variant="primary"
    :confirm-disabled="!name.trim() || submitting"
    :busy="submitting"
    size="wide"
    @cancel="emit('close')"
    @confirm="submit"
  >
    <div class="ann-conv-body">
      <InlineError v-if="error" :message="error" />

      <p class="annotation-muted">
        {{
          text(
            '将在当前项目内新建一个独立的语义分割作业，按下方类别优先级将实例轮廓确定性栅格化为单通道索引掩膜（背景为 0）。衍生样本初始状态会按是否有有效掩膜对象自动归类为已标注或未标注。',
            'Creates a separate semantic-segmentation job in the same project, rasterizing instances deterministically by class priority (background = 0). Derived samples are classified as annotated or unannotated.',
          )
        }}
      </p>

      <label class="ann-drawer-field">
        <span class="ann-drawer-field__label">{{ text('目标语义作业名称', 'Target semantic job name') }} *</span>
        <input v-model="name" maxlength="120" :disabled="submitting" />
      </label>

      <div class="ann-conv-grid">
        <label class="ann-drawer-field">
          <span class="ann-drawer-field__label">{{ text('转换数据来源', 'Source snapshot') }}</span>
          <Select
            v-model="sourceVersionId"
            floating
            :disabled="submitting || loadingVersions"
            :aria-label="text('转换数据来源', 'Source snapshot')"
            :options="versionOptions"
          />
        </label>

        <label class="ann-drawer-field">
          <span class="ann-drawer-field__label">{{ text('样本包含范围', 'Sample scope') }}</span>
          <Select
            v-model="scope"
            floating
            :disabled="submitting"
            :aria-label="text('样本包含范围', 'Sample scope')"
            :options="[
              { value: 'all', label: text('全部样本（含未跳过与已标注）', 'All samples') },
              { value: 'annotated', label: text('仅已标注样本', 'Annotated samples only') },
            ]"
          />
        </label>
      </div>

      <div class="ann-drawer-field">
        <span class="ann-drawer-field__label">
          <Layers :size="14" style="vertical-align: -2px; margin-inline-end: 4px" />
          {{ text('类别重叠覆盖优先级（排在越靠前优先级越高，重叠像素优先保留）', 'Class overlay priority (higher rows win overlap)') }}
        </span>
        <ul class="ann-prio-list">
          <li v-for="(cid, idx) in orderedCategoryIds" :key="cid" class="ann-prio-row">
            <span class="ann-prio-rank">#{{ idx + 1 }}</span>
            <i class="ann-color-dot" :style="{ background: categoryById.get(cid)?.color || '#3385ff' }" />
            <span class="ann-prio-name">
              {{ categoryById.get(cid)?.name || `#${cid}` }}
              <small v-if="!categoryById.get(cid)?.enabled" class="annotation-muted">{{ text('已禁用', 'Disabled') }}</small>
            </span>
            <div class="ann-row-actions">
              <Button
                size="sm"
                variant="ghost"
                :disabled="idx === 0 || submitting"
                :aria-label="text('上移优先级', 'Move priority up')"
                @click="movePriority(idx, -1)"
              >
                <ArrowUp :size="13" />
              </Button>
              <Button
                size="sm"
                variant="ghost"
                :disabled="idx === orderedCategoryIds.length - 1 || submitting"
                :aria-label="text('下移优先级', 'Move priority down')"
                @click="movePriority(idx, 1)"
              >
                <ArrowDown :size="13" />
              </Button>
            </div>
          </li>
        </ul>
      </div>
    </div>
  </ConfirmDialog>
</template>

<style scoped>
.ann-conv-body {
  display: grid;
  gap: 14px;
}
.ann-conv-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 12px;
}
.ann-prio-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  gap: 6px;
  max-height: 220px;
  overflow: auto;
}
.ann-prio-row {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 10px;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-sm);
  background: var(--am-surface-soft);
}
.ann-prio-rank {
  font-size: 12px;
  font-weight: 600;
  color: var(--am-text-muted);
  min-width: 26px;
}
.ann-prio-name {
  flex: 1 1 auto;
  min-width: 0;
  font-size: 13px;
}
</style>
