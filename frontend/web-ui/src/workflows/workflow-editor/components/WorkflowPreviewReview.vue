<template>
  <ConfirmDialog title="复核预览操作" confirm-label="确认预览" :cancel-label="t('common.cancel')"
    confirm-variant="primary" size="wide" scroll-body :confirm-disabled="!canConfirm"
    @cancel="emit('finish', false)" @confirm="canConfirm && emit('finish', true)">
    <p>本次预览将执行以下需要确认的节点。请核对目标、上游操作和实际参数。</p>
    <pre>{{ JSON.stringify(run.execution_scope, null, 2) }}</pre>
    <p>执行范围（含上游） {{ scope.join('、') }}</p>
    <section v-for="item in entries" :key="item.id">
      <strong>{{ item.id }} · {{ item.type }}</strong>
      <p v-if="item.controls.length">本次运行允许临时调节 {{ item.controls.join('、') }}。调节不会写入工作流。</p>
      <pre>{{ JSON.stringify(item.parameters, null, 2) }}</pre>
      <ExtensionOutlet v-if="item.binding" :binding="item.binding" :snapshot="item.snapshot"
        @ready="ready.add(item.id)" @error="ready.delete(item.id)" />
      <p v-else role="alert">复核界面缺失，或与本次执行的版本不符。请取消预览并检查节点包。</p>
    </section>
    <details><summary>执行版本与复核摘要</summary>
      <p>复核摘要 <ChecksumButton :value="review.review_digest" /></p>
      <pre>{{ JSON.stringify({ execution: review.execution, ui: review.ui }, null, 2) }}</pre>
    </details>
  </ConfirmDialog>
</template>

<script setup lang="ts">
import ChecksumButton from '@/shared/ui/components/ChecksumButton.vue'
import { computed, reactive } from 'vue'
import { useTranslation } from '@/platform/i18n'
import ConfirmDialog from '@/shared/ui/components/ConfirmDialog.vue'
import ExtensionOutlet from '@/platform/extensions/ExtensionOutlet.vue'
import { extensionCatalog, resolveContribution } from '@/platform/extensions/runtime'
import type { PreviewReview, PreviewSubmission } from '../services/preview-review'
import { previewScopeNodeIds } from '../preview/preview-scope'

const { t } = useTranslation()
const props = defineProps<{ review: PreviewReview; run: PreviewSubmission }>()
const emit = defineEmits<{ finish: [approved: boolean] }>()
const ready = reactive(new Set<string>())
const scope = computed(() => {
  const { target_node_id: target, input_port: port } = props.run.execution_scope
  const graph = props.run.template
  const edges = (graph.edges ?? []).filter(edge => !port || edge.target_node_id !== target || edge.target_port === port)
  return [...previewScopeNodeIds({ nodes: graph.nodes, edges }, target)]
})
const entries = computed(() => Object.entries(props.review.nodes).map(([id, type]) => {
  const node = props.run.template.nodes.find(node => node.node_id === id && node.node_type_id === type && node.enabled !== false)
  const binding = resolveContribution('previewReview', type)
  const matched = node && binding && props.review.ui[binding.packId] === binding.uiDigest &&
    props.review.execution?.packages?.[binding.packId]?.content_sha256 === binding.backendDigest
  const parameters = node?.parameters
  const controls = extensionCatalog.value?.nodes.find(item => item.node_type_id === type)?.metadata?.preview_control_fields
  return {
    controls: Array.isArray(controls) ? controls.filter(value => typeof value === 'string') : [],
    id, type, parameters, binding: matched ? binding : null,
    snapshot: { nodeId: id, nodeType: type, parameters, executionScope: props.run.execution_scope, reviewDigest: props.review.review_digest },
  }
}))
const canConfirm = computed(() => entries.value.length > 0 && entries.value.every(item => item.binding && ready.has(item.id)))
</script>

<style scoped>
section { margin-block: 12px; padding-block: 8px; border-block-start: 1px solid var(--am-border); }
pre { white-space: pre-wrap; overflow-wrap: anywhere; font-size: 12px; }
</style>
