<script setup lang="ts">
import ChecksumButton from '@/shared/ui/components/ChecksumButton.vue'
import { computed, ref } from 'vue'
import { AlertTriangle, Laptop, Server } from '@lucide/vue'
import ConfirmDialog from '@/shared/ui/components/ConfirmDialog.vue'
import Button from '@/shared/ui/components/Button.vue'
import { useAnnotationText } from '../composables/useAnnotationText'
import type { Draft, Rules } from '../services/annotation.service'
import { draftDifferences, mergeDraft, type MergeChoice, type DraftDifference } from '../services/draft-merge'

const props = defineProps<{
  base: Draft | null
  local: Draft
  server: Draft
  rules: Rules
  revision: number
  localRulesRevision?: number
  serverRulesRevision?: number
}>()

const emit = defineEmits<{
  resolve: [draft: Draft]
  cancel: []
  discard: []
}>()

const { text } = useAnnotationText()
const rows = computed(() => draftDifferences(props.base, props.local, props.server))
const enabledCategoryIds = computed(
  () => new Set(props.rules.categories.filter(c => c.enabled).map(c => c.id)),
)
const rulesChanged = computed(
  () =>
    props.localRulesRevision !== undefined &&
    props.serverRulesRevision !== undefined &&
    props.localRulesRevision !== props.serverRulesRevision,
)
const invalidLocalRowIds = computed(() => {
  const invalid = new Set<string>()
  for (const row of rows.value) {
    if (
      row.local &&
      'category_id' in row.local &&
      !enabledCategoryIds.value.has(row.local.category_id)
    ) {
      invalid.add(row.id)
    }
  }
  return invalid
})
const choices = ref<Record<string, MergeChoice>>(
  Object.fromEntries(
    rows.value
      .filter(r => r.suggested)
      .map(r => [r.id, invalidLocalRowIds.value.has(r.id) ? 'server' : r.suggested!]),
  ),
)
const complete = computed(() =>
  rows.value.every(
    r =>
      Boolean(choices.value[r.id]) &&
      !(choices.value[r.id] === 'local' && invalidLocalRowIds.value.has(r.id)),
  ),
)

const localDiffCount = computed(
  () => rows.value.filter(r => JSON.stringify(r.local) !== JSON.stringify(r.base)).length,
)
const serverDiffCount = computed(
  () => rows.value.filter(r => JSON.stringify(r.server) !== JSON.stringify(r.base)).length,
)

function maskDigest(value: DraftDifference['local']) {
  if (value && 'semantic_mask' in value && !value.semantic_mask_edit) return value.semantic_mask?.sha256
}

function describe(value: DraftDifference['local']) {
  if (!value) return text('已删除 / 不存在', 'Deleted / absent')
  if ('category_id' in value) {
    const name = props.rules.categories.find(c => c.id === value.category_id)?.name ?? `#${value.category_id}`
    return `${name}${value.bbox ? ` · ${value.bbox.map(v => Math.round(v * 100) / 100).join(', ')}` : ''}`
  }
  if ('disposition' in value) return `${value.disposition}${value.reason ? ` · ${value.reason}` : ''}`
  if (value.semantic_mask_edit) return text('已编辑像素掩膜', 'Edited pixels')
  if (value.semantic_mask) return `${value.semantic_mask.width} × ${value.semantic_mask.height}`
  return text('无掩膜', 'No mask')
}
</script>

<template>
  <ConfirmDialog
    :title="text('并发修改冲突', 'Concurrent edit conflict')"
    :confirm-label="text('合并到编辑器', 'Merge into editor')"
    :cancel-label="text('保留并关闭', 'Keep and close')"
    :confirm-disabled="!complete"
    confirm-variant="primary"
    size="wide"
    @cancel="emit('cancel')"
    @confirm="emit('resolve', mergeDraft(base, local, server, choices))"
  >
    <div class="ann-conflict-summary">
      <div v-if="rulesChanged" class="ann-conflict-banner is-rules">
        <AlertTriangle :size="16" />
        <span>
          {{
            text(
              `作业标注规则已从 r${localRulesRevision} 变更为 r${serverRulesRevision}，请先核对类别启用状态及兼容性后再合并。`,
              `Annotation rules changed from r${localRulesRevision} to r${serverRulesRevision}. Check class compatibility before merging.`,
            )
          }}
        </span>
      </div>
      <div class="ann-conflict-banner">
        <AlertTriangle :size="16" />
        <span>
          {{ text(`服务端已更新至修订 r${revision}，当前本地修改尚未同步。合并后仍需保存并重新提交复核。`, `Server reached revision r${revision} while local edits are unsynced. Saving and review are required after merge.`) }}
        </span>
      </div>

      <div class="ann-conflict-cards">
        <div class="ann-conflict-card">
          <div class="ann-conflict-card__head">
            <Laptop :size="15" />
            <strong>{{ text('本地草稿', 'Local draft') }}</strong>
          </div>
          <small class="annotation-muted">{{ text(`涉及 ${localDiffCount} 处本地变动`, `${localDiffCount} local changes`) }}</small>
        </div>
        <div class="ann-conflict-card">
          <div class="ann-conflict-card__head">
            <Server :size="15" />
            <strong>{{ text(`服务端最新 (r${revision})`, `Server (r${revision})`) }}</strong>
          </div>
          <small class="annotation-muted">{{ text(`涉及 ${serverDiffCount} 处服务端变动`, `${serverDiffCount} server changes`) }}</small>
        </div>
      </div>
    </div>

    <div v-for="row in rows" :key="row.id" class="difference">
      <strong>
        {{
          row.kind === 'object'
            ? `${text('对象', 'Object')} ${row.id.slice(7)}`
            : row.kind === 'mask'
              ? text('语义掩膜', 'Semantic mask')
              : text('样本状态', 'Sample status')
        }}
      </strong>
      <span v-if="row.base" class="annotation-muted">
        {{ text('修改前基线', 'Base') }}: {{ describe(row.base) }}
        <ChecksumButton v-if="maskDigest(row.base)" :value="maskDigest(row.base)" :label="text('修改前基线', 'Base')" />
      </span>
      <div class="choices">
        <div
          v-for="side in (['local', 'server'] as const)"
          :key="side"
          class="choice-card"
          :class="{
            'is-picked': choices[row.id] === side,
            'is-disabled': side === 'local' && invalidLocalRowIds.has(row.id),
          }"
        >
          <label class="choice-card__title">
            <input
              v-model="choices[row.id]"
              type="radio"
              :name="row.id"
              :value="side"
              :disabled="side === 'local' && invalidLocalRowIds.has(row.id)"
            />
            <strong>{{ side === 'local' ? text('采用本地', 'Use local') : text('采用服务端', 'Use server') }}</strong>
            <span
              v-if="side === 'local' && invalidLocalRowIds.has(row.id)"
              class="ann-check-pill is-bad"
              style="padding: 1px 6px; font-size: 11px"
            >
              {{ text('类别已失效', 'Disabled class') }}
            </span>
          </label>
          <span class="choice-card__desc">{{ describe(row[side]) }}
            <ChecksumButton v-if="maskDigest(row[side])" :value="maskDigest(row[side])"
              :label="side === 'local' ? text('本地', 'Local') : text('服务端', 'Server')" />
          </span>
          <details v-if="row.kind === 'object'" @click.stop>
            <summary>{{ text('查看差异明细', 'View details') }}</summary>
            <pre>{{ JSON.stringify(row[side], null, 2) }}</pre>
          </details>
        </div>
      </div>
    </div>

    <template #leading-actions>
      <Button variant="danger" @click="emit('discard')">
        {{ text('放弃本地副本', 'Discard local copy') }}
      </Button>
    </template>
  </ConfirmDialog>
</template>

<style scoped>
.ann-conflict-summary {
  display: grid;
  gap: 10px;
  padding-bottom: 10px;
  border-bottom: 1px solid var(--am-border);
}
.ann-conflict-banner {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 12px;
  border-radius: var(--am-radius-sm);
  background: color-mix(in srgb, #f59e0b 12%, var(--am-surface));
  color: #b4690e;
  font-size: 13px;
}
.ann-conflict-cards {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px;
}
.ann-conflict-card {
  padding: 10px 12px;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-sm);
  background: var(--am-surface-soft);
  display: grid;
  gap: 3px;
}
.ann-conflict-card__head {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  color: var(--am-text-strong);
}
.difference {
  display: grid;
  gap: 8px;
  padding: 12px 0;
  border-bottom: 1px solid var(--am-border);
  overflow-wrap: anywhere;
}
.choices {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
}
.choice-card {
  position: relative;
  display: grid;
  gap: 6px;
  min-width: 0;
  padding: 10px;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-sm);
  background: var(--am-surface);
  cursor: pointer;
}
.choice-card.is-picked {
  border-color: var(--am-brand-primary);
  background: var(--am-action-soft);
}
.choice-card.is-disabled {
  opacity: 0.6;
  cursor: not-allowed;
}
.ann-conflict-banner.is-rules {
  background: color-mix(in srgb, #ef4444 10%, var(--am-surface));
  color: #dc2626;
}
.choice-card__title {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
}
.choice-card__title::after {
  content: '';
  position: absolute;
  inset: 0;
  cursor: inherit;
}
.choice-card__desc :deep(button), .choices details { position: relative; }
.choice-card__desc {
  font-size: 12px;
  color: var(--am-text-muted);
}
.choices details summary {
  font-size: 12px;
  color: var(--am-brand-primary);
  cursor: pointer;
}
.choices pre {
  max-height: 150px;
  overflow: auto;
  font-size: 11px;
  margin: 6px 0 0;
  padding: 8px;
  border-radius: 4px;
  background: var(--am-code-surface);
}
@media (max-width: 700px) {
  .ann-conflict-cards,
  .choices {
    grid-template-columns: 1fr;
  }
}
</style>
