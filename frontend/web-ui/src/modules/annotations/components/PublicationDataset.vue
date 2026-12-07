<script setup lang="ts">
import { ref, watch } from 'vue'
import { listDatasetCatalog, type DatasetItem } from '@/modules/datasets/services/dataset-workspace.service'
import Select from '@/shared/ui/components/Select.vue'
import Button from '@/shared/ui/components/Button.vue'
import PaginationControls from '@/shared/ui/components/PaginationControls.vue'
import SearchField from '@/shared/ui/components/SearchField.vue'
import { useSessionStore } from '@/app/stores/session.store'
import { useAnnotationText } from '../composables/useAnnotationText'

const props = defineProps<{ project: string; type: string }>()
const model = defineModel<string>({ required: true })
const { text } = useAnnotationText()
const session = useSessionStore()

const mode = ref(session.hasScopes(['datasets:read']) ? 'catalog' : 'id')
const query = ref('')
const search = ref('')
const offset = ref(0)
const retry = ref(0)
const rows = ref<DatasetItem[]>([])
const total = ref(0)
const busy = ref(false)
const error = ref('')

watch(
  [mode, search, offset, retry, () => props.project, () => props.type],
  async (_, __, invalidate) => {
    const abort = new AbortController()
    invalidate(() => abort.abort())
    rows.value = []
    total.value = 0
    error.value = ''
    busy.value = false
    if (mode.value !== 'catalog') return
    busy.value = true
    try {
      const page = await listDatasetCatalog(
        { project_id: props.project, task_type: props.type, q: search.value, offset: offset.value, limit: 20 },
        abort.signal,
      )
      if (!abort.signal.aborted) {
        rows.value = page.items
        total.value = page.total
        if (model.value && !page.items.some(item => item.dataset_id === model.value)) {
          // 保留从外部预选的 dataset_id 仅在列表内可见时自动匹配，否则保持用户输入
        }
      }
    } catch (cause) {
      if (!abort.signal.aborted) error.value = (cause as Error).message
    } finally {
      if (!abort.signal.aborted) busy.value = false
    }
  },
  { immediate: true },
)

function applySearch() {
  offset.value = 0
  search.value = query.value.trim()
}
</script>

<template>
  <div class="ann-pub-target">
    <div class="ann-pub-grid">
      <div class="ann-drawer-field">
        <span class="ann-drawer-field__label">{{ text('目标数据集方式', 'Target dataset source') }}</span>
        <Select
          v-model="mode"
          floating
          :options="[
            { value: 'catalog', label: text('选择已有数据集', 'Choose existing dataset'), disabled: !session.hasScopes(['datasets:read']) },
            { value: 'id', label: text('新建数据集名称 / ID', 'Enter new dataset ID') },
          ]"
        />
      </div>

      <template v-if="mode === 'catalog'">
        <div class="ann-drawer-field">
          <span class="ann-drawer-field__label">{{ text('目标数据集', 'Target dataset') }} *</span>
          <Select
            v-model="model"
            floating
            :disabled="busy"
            :aria-label="text('选择目标数据集', 'Select target dataset')"
            :placeholder="text('请选择目标数据集', 'Select target dataset')"
            :options="rows.map(r => ({ value: r.dataset_id, label: r.display_name || r.dataset_id, description: r.dataset_id }))"
          />
        </div>
      </template>

      <label v-else class="ann-drawer-field">
        <span class="ann-drawer-field__label">{{ text('目标数据集 ID', 'Target dataset ID') }} *</span>
        <input
          v-model.trim="model"
          pattern="[A-Za-z0-9_\-]+"
          maxlength="128"
          :placeholder="text('例如：parts-detection-out', 'e.g. parts-detection-out')"
        />
      </label>
    </div>

    <template v-if="mode === 'catalog'">
      <SearchField
        v-model="query"
        style="max-width: 320px"
        :placeholder="text('筛选数据集名称', 'Filter datasets')"
        @keydown.enter.prevent="applySearch"
      />
      <div v-if="error" role="alert" class="annotation-error">
        <span>{{ error }}</span>
        <Button size="sm" @click="retry++">{{ text('重试', 'Retry') }}</Button>
      </div>
      <div v-else-if="busy || !rows.length" class="annotation-muted" role="status">
        {{ busy ? text('正在读取数据集列表…', 'Loading datasets…') : text('没有匹配任务类型的数据集', 'No matching datasets') }}
      </div>
      <PaginationControls
        v-if="total > 20 || offset > 0"
        :offset="offset"
        :limit="20"
        :item-count="rows.length"
        :total-count="total"
        :page-sizes="[]"
        :disabled="busy"
        @previous="offset = Math.max(0, offset - 20)"
        @next="offset += 20"
        @go="offset = $event"
      />
    </template>
  </div>
</template>

<style scoped>
.ann-pub-target {
  display: grid;
  gap: 10px;
}
.ann-pub-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 14px;
}
</style>
