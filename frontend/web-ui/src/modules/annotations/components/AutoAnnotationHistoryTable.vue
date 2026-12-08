<script setup lang="ts">
import { ArrowLeftRight } from '@lucide/vue'
import Button from '@/shared/ui/components/Button.vue'
import ResourceTable from '@/shared/ui/data-display/ResourceTable.vue'
import StatusBadge, { type StatusBadgeTone } from '@/shared/ui/data-display/StatusBadge.vue'
import EmptyState from '@/shared/ui/feedback/EmptyState.vue'
import { formatSystemDateTime } from '@/shared/formatters/date-time'
import TaskProgress from '@/modules/tasks/components/TaskProgress.vue'
import { useAnnotationText } from '../composables/useAnnotationText'
import type { AutoAnnotationRun } from '../services/auto-annotation.service'

defineProps<{
  history: AutoAnnotationRun[]
  historyOffset: number
  compareIds: string[]
  canRun: boolean
}>()

const emit = defineEmits<{
  toggleCompare: [runId: string]
  openCompare: []
  prevPage: []
  nextPage: []
  openReview: [runId: string]
  openDetail: [runId: string]
  reuseTrial: [run: AutoAnnotationRun]
}>()

const { text, status } = useAnnotationText()

function runProgressPercent(run: AutoAnnotationRun) {
  if (typeof run.percent === 'number') return run.percent
  const done = run.counts.succeeded + run.counts.failed
  return Math.round((100 * done) / Math.max(1, run.counts.total))
}

function runStateLabel(state: string) {
  const names: Record<string, string> = {
    partial: text('部分成功', 'Partial'),
    waiting: text('等待推理空闲', 'Waiting'),
    queued: text('排队中', 'Queued'),
    running: text('运行中', 'Running'),
    paused: text('已暂停', 'Paused'),
    succeeded: text('已完成', 'Succeeded'),
    cancelled: text('已取消', 'Cancelled'),
    failed: text('失败', 'Failed'),
  }
  return names[state] ?? status(state)
}

function stateBadgeTone(state: string): StatusBadgeTone {
  if (state === 'succeeded') return 'success'
  if (state === 'partial' || state === 'waiting' || state === 'cancelled') return 'warning'
  if (state === 'failed') return 'danger'
  return 'info'
}
</script>

<template>
  <section class="annotation-panel ann-history-card" :aria-label="text('自动标注运行记录', 'Auto annotation runs')">
    <div class="ann-history-card__head">
      <strong>{{ text('运行历史', 'Run history') }} ({{ history.length }})</strong>
      <div class="ann-row-actions">
        <Button
          size="sm"
          variant="secondary"
          :disabled="compareIds.length !== 2"
          @click="emit('openCompare')"
        >
          <ArrowLeftRight :size="14" />
          {{ text(`A/B 对比 (${compareIds.length}/2)`, `Compare (${compareIds.length}/2)`) }}
        </Button>
        <Button v-if="historyOffset > 0" size="sm" variant="secondary" @click="emit('prevPage')">
          {{ text('较新运行', 'Newer') }}
        </Button>
        <Button v-if="history.length === 20" size="sm" variant="secondary" @click="emit('nextPage')">
          {{ text('更早运行', 'Older') }}
        </Button>
      </div>
    </div>

    <EmptyState
      v-if="!history.length"
      :title="text('暂无自动标注运行记录', 'No auto-annotation runs yet')"
      :description="text('先完成一次小批试跑，验证提示词或类别映射效果后再启动批量生成。', 'Run a small trial first to verify prompts or mappings before starting a batch run.')"
    />

    <ResourceTable v-else class="ann-table-wrap ann-table" :label="text('自动标注运行列表', 'Auto-annotation runs table')">
      <colgroup>
        <col style="width: 42px" />
        <col style="width: 60px" />
        <col />
        <col style="width: 138px" />
        <col style="width: 98px" />
        <col style="width: 112px" />
        <col style="width: 142px" />
        <col style="width: 196px" />
      </colgroup>
      <thead>
        <tr>
          <th>{{ text('比', 'AB') }}</th>
          <th>{{ text('模式', 'Mode') }}</th>
          <th>{{ text('模型来源', 'Source') }}</th>
          <th>{{ text('样本进度', 'Progress') }}</th>
          <th>{{ text('状态', 'Status') }}</th>
          <th>{{ text('候选统计', 'Candidates') }}</th>
          <th>{{ text('创建时间', 'Created') }}</th>
          <th>{{ text('操作', 'Actions') }}</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="run in history" :key="run.id">
          <td>
            <input
              type="checkbox"
              :checked="compareIds.includes(run.id)"
              :disabled="run.counts.succeeded === 0"
              :aria-label="text(`选择运行 ${run.id} 参与对比`, `Select run ${run.id} for comparison`)"
              @change="emit('toggleCompare', run.id)"
            />
          </td>
          <td>
            <span class="annotation-badge">
              {{ run.mode === 'trial' ? text('试跑', 'Trial') : text('批量', 'Batch') }}
            </span>
          </td>
          <td
            :title="`${run.source.name} (${run.source.kind === 'workflow-app' ? (run.source.display_version || text('Workflow 应用', 'Workflow app')) : `${run.source.backend ?? ''} · ${run.source.device ?? ''}`})`"
          >
            <strong class="ann-ellipsis">{{ run.source.name }}</strong>
            <div class="annotation-muted ann-ellipsis" style="font-size: 12px">
              {{
                run.source.kind === 'workflow-app'
                  ? `${text('Workflow 应用', 'Workflow app')} · ${run.source.display_version || run.source.workflow_app_version_id || '—'}`
                  : `${run.source.backend ?? ''} · ${run.source.device ?? ''}`
              }}
            </div>
          </td>
          <td>
            <TaskProgress compact :percent="runProgressPercent(run)" :failed="run.state === 'failed'" />
            <small class="annotation-muted">
              {{ run.counts.succeeded }}/{{ run.counts.total }}
              <template v-if="run.counts.failed"> · {{ text(`失败 ${run.counts.failed}`, `failed ${run.counts.failed}`) }}</template>
            </small>
          </td>
          <td>
            <StatusBadge
              with-dot
              :tone="stateBadgeTone(run.state)"
              :label="runStateLabel(run.state)"
            />
          </td>
          <td class="ann-num">
            <template v-if="run.candidate_counts">
              <span>{{ text(`待审 ${run.candidate_counts.pending}`, `P:${run.candidate_counts.pending}`) }}</span>
              <span class="annotation-muted"> / {{ run.candidate_counts.total }}</span>
            </template>
            <span v-else class="annotation-muted">—</span>
          </td>
          <td class="ann-num ann-ellipsis">{{ formatSystemDateTime(run.created_at, 'minutes') }}</td>
          <td class="ann-actions-cell">
            <div class="ann-row-actions">
              <Button size="sm" variant="ghost" class="ui-button--row-view" @click="emit('openDetail', run.id)">
                {{ text('详情', 'Details') }}
              </Button>
              <Button
                v-if="run.counts.succeeded > 0"
                size="sm"
                variant="secondary"
                @click="emit('openReview', run.id)"
              >
                {{ text('审阅', 'Review') }}
              </Button>
              <Button
                v-if="run.mode === 'trial' && run.state === 'succeeded' && canRun"
                size="sm"
                variant="ghost"
                @click="emit('reuseTrial', run)"
              >
                {{ text('复用', 'Reuse') }}
              </Button>
            </div>
          </td>
        </tr>
      </tbody>
    </ResourceTable>
  </section>
</template>

<style scoped>
.ann-history-card {
  display: grid;
  gap: 14px;
}
.ann-history-card :deep(.empty-state) {
  border: 0;
  background: transparent;
  padding: 20px 12px;
}
.ann-history-card__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
}
</style>
