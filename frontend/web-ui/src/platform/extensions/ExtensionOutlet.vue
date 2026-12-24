<template>
  <div class="extension-outlet" :data-extension="binding.packId" :data-view="binding.exportId || binding.pageId">
    <div ref="container" :aria-busy="!ready && !error" />
    <div v-if="error" class="extension-failure">
      <div role="alert">
        <span>{{ error }}</span>
        <button type="button" :disabled="retrying" @click="retry">{{ retrying ? '正在重试…' : '重新加载' }}</button>
      </div>
      <slot name="fallback" :message="error" :retry="retry" />
    </div>
    <span v-else-if="!ready" role="status">正在加载扩展…</span>
  </div>
</template>

<script setup lang="ts">
import { getActivePinia } from 'pinia'
import { getCurrentInstance, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { useProjectStore } from '@/app/stores/project.store'
import { retryExtension } from './runtime'
import type { CommitResult, ExtensionBinding, Host, PreviewResult, ViewPatch } from './types'
import { mountExtension } from './view'

const props = defineProps<{
  binding: ExtensionBinding
  snapshot: object
  cloudViewer?: Host['mountCloudPreview']
  commit?: (expected: string, patch: ViewPatch) => CommitResult | Promise<CommitResult>
  sendValue?: (value: string | number | boolean) => Promise<void>
  action?: (name: string, payload: unknown) => PreviewResult | Promise<PreviewResult>
}>()
const emit = defineEmits<{ ready: []; error: [message: string]; dirty: [value: boolean] }>()
const container = ref<HTMLElement>()
const ready = ref(false)
const error = ref('')
const retrying = ref(false)
const router = useRouter()
const appContext = getCurrentInstance()!.appContext
const pinia = getActivePinia()!
const projects = useProjectStore(pinia)
let handle: ReturnType<typeof mountExtension> | undefined

function fail(message: string) {
  error.value = message
  ready.value = false
  emit('error', message)
}
function attach() {
  handle?.dispose()
  handle = undefined
  error.value = ''
  ready.value = false
  if (!container.value) return
  const projectId = projects.selectedProjectId
  const asserted = (props.snapshot as { projectId?: string }).projectId
  if (asserted && asserted !== projectId) {
    fail('项目已变化，无法使用旧视图')
    return
  }
  try {
    handle = mountExtension({
      container: container.value, binding: props.binding, projectId, router, pinia, appContext,
      sendValue: props.sendValue, commit: props.commit, action: props.action, cloudViewer: props.cloudViewer, dirty: value => emit('dirty', value),
      ready() { ready.value = true; emit('ready') },
      error: fail,
    }, props.snapshot)
  } catch (reason) {
    fail(reason instanceof Error ? reason.message : '无法挂载扩展')
  }
}
async function retry() {
  if (retrying.value) return false
  retrying.value = true
  try {
    return await retryExtension(props.binding.packId)
  } finally {
    retrying.value = false
  }
}
onMounted(attach)
watch(() => props.binding.key, attach, { flush: 'post' })
watch(() => props.snapshot, value => handle?.update(value), { deep: true, flush: 'post' })
onBeforeUnmount(() => handle?.dispose())
</script>

<style scoped>
.extension-outlet { min-width: 0; max-width: 100%; }
.extension-outlet > [role="status"] { color: var(--am-text-muted); font-size: 12px; }
.extension-failure { display: grid; gap: 8px; }
[role="alert"] { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; font-size: 12px; overflow-wrap: anywhere; }
[role="alert"] button { color: var(--am-action-primary-strong); cursor: pointer; }
</style>
