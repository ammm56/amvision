<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { AlertTriangle, CheckCircle2, ExternalLink, RefreshCw, ShieldAlert } from '@lucide/vue'
import Button from '@/shared/ui/components/Button.vue'
import SideDrawer from '@/shared/ui/components/SideDrawer.vue'
import Select from '@/shared/ui/components/Select.vue'
import SegmentedButtonGroup from '@/shared/ui/components/SegmentedButtonGroup.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import * as api from '../services/annotation.service'
import { useAnnotationText } from '../composables/useAnnotationText'

const props = defineProps<{
  open: boolean
  job: api.AnnotationJob
  initialScope?: 'all' | 'approved' | 'active'
}>()

const emit = defineEmits<{
  close: []
}>()

const router = useRouter()
const { text } = useAnnotationText()

const scope = ref<'all' | 'approved' | 'active'>(props.initialScope ?? 'all')
const iouThreshold = ref(0.85)
const minAreaPx = ref(16)
const minEdgePx = ref(4)
const severityFilter = ref<'all' | 'blocking' | 'warning'>('all')
const loading = ref(false)
const error = ref('')
const report = ref<api.QualityCheckReport | null>(null)

const filteredIssues = computed(() => {
  const list = report.value?.issues ?? []
  if (severityFilter.value === 'all') return list
  return list.filter(item => item.severity === severityFilter.value)
})

const maxCategoryObjects = computed(() =>
  Math.max(1, ...(report.value?.category_distribution.map(c => c.object_count) ?? [1])),
)

async function executeCheck() {
  if (loading.value) return
  loading.value = true
  error.value = ''
  try {
    report.value = await api.runQualityCheck(props.job.id, {
      iou_threshold: Number(iouThreshold.value) || 0.85,
      min_area_px: Number(minAreaPx.value) || 16,
      min_edge_px: Number(minEdgePx.value) || 4,
      scope: scope.value,
    })
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    loading.value = false
  }
}

watch(
  () => props.open,
  isOpen => {
    if (isOpen) {
      scope.value = props.initialScope ?? scope.value
      void executeCheck()
    }
  },
  { immediate: true },
)

function jumpToIssue(issue: api.QualityCheckIssue) {
  if (!issue.sample_id) return
  emit('close')
  void router.push({
    path: `/annotations/${encodeURIComponent(props.job.id)}/samples/${encodeURIComponent(issue.sample_id)}`,
    query: issue.object_id ? { object: issue.object_id } : undefined,
  })
}
</script>

<template>
  <SideDrawer
    :open="open"
    :title="text('标注质量预检报告', 'Annotation Quality Check')"
    :close-label="text('关闭', 'Close')"
    size="default"
    plain
    :busy="loading"
    @close="emit('close')"
  >
    <div class="ann-qc-body">
      <div class="ann-qc-controls">
        <label class="ann-qc-field">
          <span>{{ text('检查范围', 'Scope') }}</span>
          <Select
            v-model="scope"
            floating
            :disabled="loading"
            :aria-label="text('检查范围', 'Scope')"
            :options="[
              { value: 'all', label: text('全部样本', 'All samples') },
              { value: 'active', label: text('排除跳过样本', 'Active (non-skipped)') },
              { value: 'approved', label: text('仅已通过样本', 'Approved only') },
            ]"
          />
        </label>
        <label class="ann-qc-field">
          <span>{{ text('重复框 IoU 阈值', 'Duplicate IoU') }}</span>
          <input
            v-model.number="iouThreshold"
            type="number"
            min="0.5"
            max="0.99"
            step="0.05"
            :disabled="loading"
          />
        </label>
        <label class="ann-qc-field">
          <span>{{ text('极小面积 (px²)', 'Min area (px²)') }}</span>
          <input
            v-model.number="minAreaPx"
            type="number"
            min="1"
            max="100000"
            step="4"
            :disabled="loading"
          />
        </label>
        <label class="ann-qc-field">
          <span>{{ text('极小边长 (px)', 'Min edge (px)') }}</span>
          <input
            v-model.number="minEdgePx"
            type="number"
            min="1"
            max="1000"
            step="1"
            :disabled="loading"
          />
        </label>
        <div class="ann-qc-run">
          <Button size="sm" variant="primary" :loading="loading" @click="executeCheck">
            <RefreshCw v-if="!loading" :size="14" />
            {{ text('运行预检', 'Run check') }}
          </Button>
        </div>
      </div>

      <InlineError v-if="error" :message="error" />

      <template v-if="report">
        <div class="ann-qc-summary" :class="report.summary.passed ? 'is-pass' : 'is-fail'">
          <div class="ann-qc-stat">
            <small>{{ text('预检结论', 'Result') }}</small>
            <strong class="ann-qc-badge">
              <CheckCircle2 v-if="report.summary.passed" :size="15" />
              <ShieldAlert v-else :size="15" />
              {{ report.summary.passed ? text('无阻断问题', 'No blocking errors') : text('存在阻断问题', 'Blocking errors found') }}
            </strong>
          </div>
          <div class="ann-qc-stat">
            <small>{{ text('阻断项', 'Blocking') }}</small>
            <strong :class="{ 'is-bad-num': report.summary.blocking_count > 0 }">{{ report.summary.blocking_count }}</strong>
          </div>
          <div class="ann-qc-stat">
            <small>{{ text('警告项', 'Warnings') }}</small>
            <strong :class="{ 'is-warn-num': report.summary.warning_count > 0 }">{{ report.summary.warning_count }}</strong>
          </div>
          <div class="ann-qc-stat">
            <small>{{ text('已检样本', 'Checked') }}</small>
            <strong>{{ report.summary.checked_samples }} / {{ report.summary.total_samples }}</strong>
          </div>
          <div class="ann-qc-stat">
            <small>{{ text('总对象数', 'Objects') }}</small>
            <strong>{{ report.summary.total_objects }}</strong>
          </div>
          <div class="ann-qc-stat">
            <small>{{ text('空图 / 跳过', 'Empty / Skipped') }}</small>
            <strong>{{ Math.round(report.summary.empty_ratio * 100) }}% / {{ Math.round(report.summary.skipped_ratio * 100) }}%</strong>
          </div>
        </div>

        <section class="ann-qc-section">
          <strong>{{ text('类别样本与目标分布', 'Class distribution') }}</strong>
          <div class="ann-qc-dist-list">
            <div v-for="cat in report.category_distribution" :key="cat.category_id" class="ann-qc-dist-row">
              <span class="ann-qc-cat-name">
                <i class="ann-color-dot" :style="{ background: cat.color }" />
                <span>{{ cat.name }}</span>
                <small v-if="!cat.enabled" class="annotation-muted">{{ text('已禁用', 'Disabled') }}</small>
              </span>
              <div class="ann-qc-bar-track">
                <div
                  class="ann-qc-bar-fill"
                  :style="{ width: `${Math.min(100, (cat.object_count / maxCategoryObjects) * 100)}%`, background: cat.color }"
                />
              </div>
              <span class="ann-num annotation-muted">
                {{ cat.sample_count }} {{ text('图', 'img') }} · {{ cat.object_count }} {{ text('个', 'obj') }}
              </span>
            </div>
          </div>
        </section>

        <section class="ann-qc-section">
          <div class="ann-panel-heading">
            <strong>
              {{ text('异常与告警明细', 'Issues & warnings') }}
              ({{ filteredIssues.length }}<template v-if="report.truncated">+</template>)
            </strong>
            <SegmentedButtonGroup
              v-model="severityFilter"
              :label="text('问题级别筛选', 'Issue severity filter')"
              :options="[
                { value: 'all', label: text('全部', 'All') },
                { value: 'blocking', label: text('仅阻断', 'Blocking') },
                { value: 'warning', label: text('仅警告', 'Warnings') },
              ]"
            />
          </div>

          <p v-if="!filteredIssues.length" class="annotation-muted">
            {{ text('当前筛选下未发现问题。', 'No issues match this filter.') }}
          </p>

          <ul v-else class="ann-qc-issue-list">
            <li
              v-for="(issue, idx) in filteredIssues"
              :key="idx"
              class="ann-qc-issue-row"
              :class="issue.severity === 'blocking' ? 'is-blocking' : 'is-warning'"
            >
              <div class="ann-qc-issue-main">
                <span class="ann-qc-severity-tag">
                  <ShieldAlert v-if="issue.severity === 'blocking'" :size="13" />
                  <AlertTriangle v-else :size="13" />
                  {{ issue.severity === 'blocking' ? text('阻断', 'Blocking') : text('警告', 'Warning') }}
                </span>
                <strong v-if="issue.file_name" class="ann-qc-file">
                  #{{ (issue.ordinal ?? 0) + 1 }} {{ issue.file_name }}
                </strong>
                <span>{{ issue.message }}</span>
              </div>
              <Button
                v-if="issue.sample_id"
                size="sm"
                variant="secondary"
                @click="jumpToIssue(issue)"
              >
                <ExternalLink :size="13" />
                {{ text('前往定位', 'Inspect') }}
              </Button>
            </li>
          </ul>
        </section>
      </template>
    </div>

    <template #footer>
      <Button variant="secondary" @click="emit('close')">
        {{ text('关闭', 'Close') }}
      </Button>
    </template>
  </SideDrawer>
</template>

<style scoped>
.ann-qc-body {
  display: grid;
  gap: 16px;
}
.ann-qc-controls {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(135px, 1fr));
  gap: 10px;
  align-items: end;
  padding: 12px;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-sm);
  background: var(--am-surface-soft);
}
.ann-qc-field {
  display: grid;
  gap: 4px;
  font-size: 12px;
  color: var(--am-text-muted);
}
.ann-qc-field input {
  width: 100%;
  box-sizing: border-box;
  min-height: 32px;
  padding: 4px 8px;
}
.ann-qc-run {
  display: flex;
  justify-content: flex-end;
}
.ann-qc-summary {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(120px, 1fr));
  gap: 10px;
  padding: 12px;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-sm);
  background: var(--am-surface);
}
.ann-qc-summary.is-pass {
  border-color: color-mix(in srgb, #16a34a 40%, var(--am-border));
}
.ann-qc-summary.is-fail {
  border-color: color-mix(in srgb, #dc2626 45%, var(--am-border));
}
.ann-qc-stat {
  display: grid;
  gap: 3px;
}
.ann-qc-stat small {
  font-size: 11px;
  color: var(--am-text-muted);
}
.ann-qc-badge {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 13px;
}
.is-bad-num {
  color: #dc2626;
}
.is-warn-num {
  color: #d97706;
}
.ann-qc-section {
  display: grid;
  gap: 10px;
}
.ann-panel-heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
}
.ann-qc-dist-list {
  display: grid;
  gap: 8px;
}
.ann-qc-dist-row {
  display: grid;
  grid-template-columns: minmax(110px, 160px) minmax(0, 1fr) auto;
  align-items: center;
  gap: 10px;
  font-size: 13px;
}
.ann-qc-cat-name {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.ann-qc-bar-track {
  height: 8px;
  border-radius: 999px;
  background: var(--am-surface-muted);
  overflow: hidden;
}
.ann-qc-bar-fill {
  height: 100%;
  border-radius: 999px;
}
.ann-qc-issue-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  gap: 8px;
}
.ann-qc-issue-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 10px 12px;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-sm);
  background: var(--am-surface);
}
.ann-qc-issue-row.is-blocking {
  border-color: color-mix(in srgb, #dc2626 40%, var(--am-border));
  background: color-mix(in srgb, #dc2626 6%, var(--am-surface));
}
.ann-qc-issue-row.is-warning {
  border-color: color-mix(in srgb, #f59e0b 35%, var(--am-border));
}
.ann-qc-issue-main {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 8px;
  font-size: 13px;
  min-width: 0;
}
.ann-qc-severity-tag {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 11px;
  font-weight: 600;
  padding: 2px 6px;
  border-radius: 4px;
  background: var(--am-surface-soft);
}
.ann-qc-file {
  font-size: 12px;
}
</style>
