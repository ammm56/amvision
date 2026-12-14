<template>
  <SideDrawer open title="导出应用" close-label="关闭" plain size="compact" :busy="busy" @close="emit('close')">
    <InlineError :message="error" />
    <Button v-if="error" @click="load">重新预览</Button>
    <div v-if="data" class="pkg">
      <div class="line"><strong :title="data.display_name">{{ data.display_name }}</strong>
        <small>最新发布 {{ data.versions.find(v => v.key === data?.latest_version)?.display_version || '暂无' }}</small>
      </div>
      <section>
        <h3>导出内容 <button class="info" aria-label="导出说明" type="button" @click="help = !help"><Info :size="14" /></button></h3>
        <p v-if="help">导出已保存草稿、最新发布和所选实例使用的版本。目标环境需提供节点包、模型及外部资源。导入后实例与触发保持停止。</p>
        <label><input type="checkbox" checked disabled />应用及工作流</label>
        <label v-for="group in groups" :key="group.title">
          <input type="checkbox" :checked="!!group.total && group.size === group.total" :disabled="!group.total"
            :indeterminate="group.size > 0 && group.size < group.total" @change="group.toggle(($event.target as HTMLInputElement).checked)" />
          {{ group.title }}<small>{{ group.size }} / {{ group.total }}</small>
        </label>
      </section>
      <section v-for="runtime in data.runtimes" :key="runtime.key">
        <label>
          <input type="checkbox" :checked="instances.has(runtime.key)" @change="toggleInstance(runtime.key, !instances.has(runtime.key))" />
          <strong :title="runtime.display_name">{{ runtime.display_name }}</strong>
          <small>{{ data.versions.find(v => v.key === runtime.version)?.display_version }}</small>
        </label>
        <label v-for="item in children(runtime.key)" :key="item.key" class="child">
          <input v-model="triggers" type="checkbox" :value="item.key" :disabled="!instances.has(runtime.key)" />
          <span :title="item.display_name">{{ item.display_name }}</span><small>{{ protocolName(item.trigger_kind) }}</small>
        </label>
      </section>
      <details><summary>依赖项 · {{ dependencies.length }}</summary>
        <div v-for="item in dependencies" :key="item.key || item.name" class="line">
          <span :title="item.name">{{ item.name }}</span><small>{{ item.version || item.kind }}</small>
        </div>
      </details>
    </div>
    <p v-else-if="!error">正在读取应用配置…</p>
    <template #footer>
      <Button :disabled="busy" @click="emit('close')">取消</Button>
      <Button variant="primary" :disabled="!data || !!error" :loading="busy" @click="download"><Download :size="15" />导出应用</Button>
    </template>
  </SideDrawer>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'
import { Download, Info } from '@lucide/vue'
import { getErrorMessage } from '@/shared/api/error'
import Button from '@/shared/ui/components/Button.vue'
import SideDrawer from '@/shared/ui/components/SideDrawer.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import { exportPackage, previewExport, protocolName } from '../services/app-package.service'

const props = defineProps<{ projectId: string; applicationId: string }>()
const emit = defineEmits<{ close: [] }>()
const controller = new AbortController()
onBeforeUnmount(() => controller.abort())
const data = ref<Awaited<ReturnType<typeof previewExport>>>()
const instances = ref(new Set<string>())
const triggers = ref(new Set<string>())
const error = ref('')
const busy = ref(false)
const help = ref(false)
const children = (key: string) => data.value?.triggers.filter(t => t.runtime === key) ?? []

function toggleInstance(key: string, include: boolean) {
  if (include) instances.value.add(key)
  else instances.value.delete(key)
  for (const child of children(key)) {
    if (include) triggers.value.add(child.key)
    else triggers.value.delete(child.key)
  }
}
const groups = computed(() => [
  { title: '运行实例', size: instances.value.size, total: data.value?.runtimes.length ?? 0,
    toggle: (enabled: boolean) => data.value?.runtimes.forEach(row => toggleInstance(row.key, enabled)) },
  { title: '触发入口', size: triggers.value.size, total: data.value?.triggers.filter(t => instances.value.has(t.runtime)).length ?? 0,
    toggle: (enabled: boolean) => { triggers.value = new Set(data.value?.triggers.filter(t => enabled && instances.value.has(t.runtime)).map(t => t.key)) } },
])
const dependencies = computed(() => {
  const p = data.value
  if (!p) return []
  const selected = new Set(['draft', p.latest_version, ...instances.value, ...triggers.value])
  for (const r of p.runtimes) if (instances.value.has(r.key)) selected.add(r.version)
  const rows = Object.entries(p.dependencies).filter(([k]) => selected.has(k.replace(/^refs-/, ''))).flatMap(([, v]) => v)
  return [...new Map(rows.map(row => [row.key || [row.kind, row.name, row.version].join('/'), row])).values()]
})
async function load() {
  error.value = ''
  data.value = undefined
  try {
    data.value = await previewExport(props.projectId, props.applicationId, controller.signal)
    instances.value = new Set(data.value.runtimes.map(r => r.key))
    triggers.value = new Set(data.value.triggers.map(t => t.key))
  } catch (e) { error.value = getErrorMessage(e) }
}
void load()
async function download() {
  if (!data.value || busy.value) return
  busy.value = true
  try {
    const blob = await exportPackage(props.projectId, props.applicationId, data.value.revision, [...instances.value], [...triggers.value], controller.signal)
    if (controller.signal.aborted) return
    const link = document.createElement('a')
    link.href = URL.createObjectURL(blob)
    link.download = data.value.display_name.replace(/[\\/:*?"<>|]/g, '_') + '.workflow-app.zip'
    link.click()
    setTimeout(() => URL.revokeObjectURL(link.href), 30000)
    emit('close')
  } catch (e) { error.value = getErrorMessage(e) }
  finally { busy.value = false }
}
</script>

<style scoped>
.pkg, section { display:grid; gap:12px; grid-template-columns:minmax(0,1fr); }
section, details { border-top:1px solid var(--am-border); padding-top:14px; }
label, h3, .line { display:flex; align-items:center; gap:8px; min-width:0; margin:0; font-size:14px; }
.child { padding-left:24px; font-size:13px; }
.line { padding-block:5px; }
small, strong, span { overflow:hidden; white-space:nowrap; text-overflow:ellipsis; }
small { color:var(--am-text-muted); margin-left:auto; max-width:45%; flex:none; }
input, summary { cursor:pointer; }
.info { color:var(--am-text-muted); background:none; border:none; padding:0; display:flex; cursor:pointer; }
p { margin:0; color:var(--am-text-muted); line-height:1.6; }
</style>
