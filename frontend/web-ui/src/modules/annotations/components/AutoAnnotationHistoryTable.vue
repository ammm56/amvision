<script setup lang="ts">
import { RotateCcw, Undo2 } from '@lucide/vue'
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
  canRun: boolean
  busy?: boolean
}>()

const emit = defineEmits<{
  prevPage: []
  nextPage: []
  retry: [run: AutoAnnotationRun]
  undo: [run: AutoAnnotationRun]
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

function writeStrategyLabel(strategy: string | undefined) {
  return strategy === 'overwrite'
    ? text('覆盖非跳过', 'Overwrite')
    : text('仅未标注', 'Unannotated only')
}

function isTerminal(state: string) {
  return ['succeeded', 'partial', 'failed', 'cancelled'].includes(state)
}

function canRetry(run: AutoAnnotationRun) {
  return isTerminal(run.state) && (run.counts.failed > 0 || run.counts.unfinished > 0)
}

function canUndo(run: AutoAnnotationRun) {
  return isTerminal(run.state) && !run.reverted && (run.applied_samples ?? 0) > 0
}
</script>

<template>
  <section class="annotation-panel ann-history-card" :aria-label="text('自动标注运行历史', 'Auto annotation runs')">
    <div class="ann-history-card__head">
      <strong>{{ text('批量运行历史与撤回', 'Run History & Undo') }} ({{ history.length }})</strong>
      <div class="ann-row-actions">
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
      :description="text('可在上方抽 5 张预览调好阈值与提示词后，直接启动批量自动标注。', 'Preview 5 samples to tune thresholds/prompts, then run batch auto-labeling.')"
    />

    <ResourceTable v-else class="ann-table-wrap ann-table" :label="text('自动标注运行列表', 'Auto-annotation runs table')">
      <colgroup>
        <col />
        <col style="width: 112px" />
        <col style="width: 138px" />
        <col style="width: 102px" />
        <col style="width: 152px" />
        <col style="width: 142px" />
        <col style="width: 176px" />
      </colgroup>
      <thead>
        <tr>
          <th>{{ text('模型来源', 'Source') }}</th>
          <th>{{ text('写入策略', 'Strategy') }}</th>
          <th>{{ text('样本进度', 'Progress') }}</th>
          <th>{{ text('状态', 'Status') }}</th>
          <th>{{ text('写入结果', 'Applied') }}</th>
          <th>{{ text('创建时间', 'Created') }}</th>
          <th>{{ text('操作', 'Actions') }}</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="run in history" :key="run.id">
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
            <span class="annotation-badge">{{ writeStrategyLabel(run.write_strategy) }}</span>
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
            <StatusBadge v-if="run.reverted" tone="neutral" :label="text('已撤回', 'Reverted')" />
            <template v-else-if="typeof run.applied_samples === 'number'">
              <span>{{ run.applied_samples }} {{ text('张', 'imgs') }}</span>
              <span class="annotation-muted"> · {{ run.applied_objects ?? 0 }} {{ text('对象', 'objs') }}</span>
            </template>
            <span v-else class="annotation-muted">—</span>
          </td>
          <td class="ann-num ann-ellipsis">{{ formatSystemDateTime(run.created_at, 'minutes') }}</td>
          <td class="ann-actions-cell">
            <div class="ann-row-actions">
              <Button
                v-if="canRun && canRetry(run)"
                size="sm"
                variant="secondary"
                :disabled="busy"
                @click="emit('retry', run)"
              >
                <RotateCcw :size="13" />
                {{ text('重试失败', 'Retry') }}
              </Button>
              <Button
                v-if="canRun && canUndo(run)"
                size="sm"
                variant="ghost"
                :disabled="busy"
                @click="emit('undo', run)"
              >
                <Undo2 :size="13" />
                {{ text('撤回本批', 'Undo') }}
              </Button>
              <span v-if="!canRetry(run) && !canUndo(run)" class="annotation-muted">—</span>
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
