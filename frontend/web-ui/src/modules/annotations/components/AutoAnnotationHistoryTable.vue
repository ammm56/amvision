<script setup lang="ts">
import { RotateCcw, Undo2 } from '@lucide/vue'
import Button from '@/shared/ui/components/Button.vue'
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

function runSourceLabel(run: AutoAnnotationRun) {
  const source = run.source
  return source.kind === 'workflow-app'
    ? [text('工作流应用', 'Workflow app'), source.display_version || source.workflow_app_version_id].filter(Boolean).join(' · ')
    : [source.backend, source.device].filter(Boolean).join(' · ')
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

    <ul v-else class="ann-history-list" :aria-label="text('自动标注运行列表', 'Auto-annotation runs')">
      <li v-for="run in history" :key="run.id" class="ann-history-run">
        <div class="ann-history-run__header">
          <strong class="ann-ellipsis" :title="run.source.name">{{ run.source.name }}</strong>
          <StatusBadge with-dot :tone="stateBadgeTone(run.state)" :label="runStateLabel(run.state)" />
        </div>
        <p class="annotation-muted ann-history-run__meta">
          <template v-if="runSourceLabel(run)">{{ runSourceLabel(run) }} · </template>
          {{ formatSystemDateTime(run.created_at, 'minutes') }} · {{ writeStrategyLabel(run.write_strategy) }}
        </p>
        <TaskProgress compact :percent="runProgressPercent(run)" :failed="run.state === 'failed'" />
        <p class="annotation-muted ann-history-run__meta">
          {{ run.counts.succeeded }}/{{ run.counts.total }}
          <template v-if="run.counts.failed"> · {{ text('失败', 'Failed') }} {{ run.counts.failed }}</template>
          <template v-if="run.reverted"> · {{ text('已撤回', 'Reverted') }}</template>
          <template v-else-if="typeof run.applied_samples === 'number'">
            · {{ text('写入', 'Applied') }} {{ run.applied_samples }} {{ text('张', 'samples') }} / {{ run.applied_objects ?? 0 }} {{ text('对象', 'objects') }}
          </template>
        </p>
        <div v-if="canRun && (canRetry(run) || canUndo(run))" class="ann-history-run__actions">
          <Button v-if="canRetry(run)" size="sm" variant="secondary" :disabled="busy" @click="emit('retry', run)">
            <RotateCcw :size="13" />
            {{ text('重试失败', 'Retry') }}
          </Button>
          <Button v-if="canUndo(run)" size="sm" variant="ghost" :disabled="busy" @click="emit('undo', run)">
            <Undo2 :size="13" />
            {{ text('撤回本批', 'Undo') }}
          </Button>
        </div>
      </li>
    </ul>
  </section>
</template>

<style scoped>
.ann-history-card { display: grid; grid-template-columns: minmax(0, 1fr); min-inline-size: 0; gap: 10px; padding: 8px; }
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
.ann-history-list { display: grid; grid-template-columns: minmax(0, 1fr); gap: 10px; margin: 0; padding: 0; list-style: none; }
.ann-history-run { display: grid; grid-template-columns: minmax(0, 1fr); gap: 6px; padding-block-start: 8px; border-block-start: 1px solid var(--am-border); }
.ann-history-run__header, .ann-history-run__actions { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; }
.ann-history-run__header > strong { flex: 1 1 80px; min-inline-size: 0; }
.ann-history-run__meta { margin: 0; font-size: 12px; overflow-wrap: anywhere; }
</style>
