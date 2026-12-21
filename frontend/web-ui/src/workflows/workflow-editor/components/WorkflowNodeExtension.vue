<template>
  <ExtensionOutlet v-if="binding && snapshot" :key="viewKey" :binding="binding" :snapshot="snapshot"
    :class="{ 'workflow-extension-field': !!field, 'is-ready': ready }"
    :commit="commit" :action="action" :cloud-viewer="cloud.mount" @ready="ready = true" @error="release">
    <template #fallback><slot /></template>
  </ExtensionOutlet>
  <slot v-else />
  <Button v-if="!field && editor?.(node.node).canUndo(node.node)" size="sm" variant="secondary"
    class="workflow-extension-undo" @click="editor?.(node.node).undo(node.node)">
    <Undo2 :size="14" aria-hidden="true" />撤销扩展参数修改
  </Button>
</template>

<script setup lang="ts">
import { computed, inject, onBeforeUnmount, ref, watch } from 'vue'
import { Undo2 } from '@lucide/vue'
import Button from '@/shared/ui/components/Button.vue'
import ExtensionOutlet from '@/platform/extensions/ExtensionOutlet.vue'
import { resolveContribution } from '@/platform/extensions/runtime'
import type { CommitResult, PreviewResult } from '@/platform/extensions/types'
import { extensionEditorKey, type ParameterPatch } from '../parameters/extension-edit'
import { parameterEditorSourcesKey } from '../parameters/editor-context'
import { useCloudExtension } from '../parameters/useCloudExtension'
import { extensionPreviewKey, previewControlFields } from '../preview/useExtensionPreview'
import type { WorkflowNodeParameterView } from '../parameters/useWorkflowNodeParameters'
import type { NodeParameterUiField } from '../types'

const props = defineProps<{ node: WorkflowNodeParameterView; field?: NodeParameterUiField }>()
const editor = inject(extensionEditorKey, undefined)
const sources = inject(parameterEditorSourcesKey, undefined)
const cloud = useCloudExtension(() => props.node, () => editor?.(props.node.node).projectId)
const preview = inject(extensionPreviewKey, undefined)
const owner = Symbol('preview-owner')
const ready = ref(false)
function release() {
  ready.value = false
  preview?.release(owner)
}
onBeforeUnmount(release)
const binding = computed(() => {
  const definition = props.node.definition
  if (!editor || !definition?.node_pack_id || definition.node_type_id !== props.node.node.node_type_id) return null
  const view = resolveContribution(props.field ? 'parameterEditor' : 'inspector', definition.node_type_id, props.field?.parameter_name)
  return view?.packId === definition.node_pack_id ? view : null
})
const viewKey = computed(() => JSON.stringify([editor?.(props.node.node).documentId, props.node.node.node_id]))
watch([() => binding.value?.key, viewKey], release, { flush: 'sync' })
const snapshot = computed(() => {
  if (!binding.value || !editor) return null
  const context = editor(props.node.node)
  const node = props.node.node
  const field = props.field
  // 只交付直接连线和参数，预览输出不进入配置快照。
  const upstream = Object.fromEntries(Object.entries(sources?.(node.node_id) ?? {}).map(([port, entries]) =>
    [port, entries.map(({ nodeId, nodeTypeId, outputPort, parameters }) => ({ nodeId, nodeTypeId, outputPort, parameters }))]))
  return {
    ...cloud.summary.value,
    expected: context.revision, projectId: context.projectId, applicationId: context.applicationId, documentId: context.documentId,
    nodeId: node.node_id, nodeType: node.node_type_id, parameter: field?.parameter_name,
    parameters: node.parameters, schema: field?.json_schema ?? props.node.definition?.parameter_schema,
    preview: preview?.snapshot(owner) ?? null, previewControlFields: previewControlFields(props.node),
    upstream, readonly: context.readonly || !!field && (field.readonly || context.connected(node.node_id, field.parameter_name)),
  }
})
function commit(expected: string, patch: ParameterPatch): CommitResult {
  if (!editor || !binding.value || !snapshot.value || snapshot.value.readonly) return { status: 'readonly' }
  return editor(props.node.node).commit(props.node.node, expected, patch, props.field?.parameter_name)
}
function action(name: string, payload: unknown): PreviewResult | Promise<PreviewResult> {
  if (!editor || !binding.value || !preview) return { status: 'forbidden' }
  return preview.action(owner, props.node, editor(props.node.node), props.field?.parameter_name, name, payload)
}
</script>

<style scoped>
.workflow-extension-undo { justify-self: start; }
</style>
