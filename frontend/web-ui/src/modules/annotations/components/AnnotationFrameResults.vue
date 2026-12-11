<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { RotateCw, Trash2, Undo2 } from '@lucide/vue'
import Button from '@/shared/ui/components/Button.vue'
import ConfirmDialog from '@/shared/ui/components/ConfirmDialog.vue'
import PaginationControls from '@/shared/ui/components/PaginationControls.vue'
import InlineMessage from '@/shared/ui/feedback/InlineMessage.vue'
import BatchMemberImage from './BatchMemberImage.vue'
import { listBatchMembers, type BatchMember, type FrameEdit } from '../services/annotation.service'
import { useAnnotationText } from '../composables/useAnnotationText'
const props = defineProps<{ project: string; batch: string; count: number }>()
const edits = defineModel<Record<number, FrameEdit>>({ required: true })
const { text } = useAnnotationText()
const offset = ref(0)
const items = ref<BatchMember[]>([])
const error = ref('')
const selected = ref<number[]>([])
const pendingRemoval = ref<number[]>([])
const lastRemoved = ref<number[]>([])
const loading = ref(false)
const retry = ref(0)
const active = ref<BatchMember | null>(null)
const crop = ref<[number, number, number, number]>([0, 0, 0, 0])
const dimensions = ref<[number, number]>([0, 0])
const retained = computed(() => props.count - Object.values(edits.value).filter(edit => edit.excluded).length)
const visible = computed(() => items.value.filter(item => !edits.value[item.id]?.excluded))
const pageSelected = computed(() => visible.value.filter(item => selected.value.includes(item.id)).length)
const validCrop = computed(() => {
  const [x, y, width, height] = crop.value
  return crop.value.every(Number.isInteger) && x >= 0 && y >= 0 && width > 0 && height > 0 &&
    x + width <= dimensions.value[0] && y + height <= dimensions.value[1]
})
function patch(ids: number[], value: FrameEdit) {
  const next = { ...edits.value }
  ids.forEach(id => { next[id] = { ...next[id], ...value } })
  edits.value = next
}

function togglePage() {
  const pageIds = visible.value.map(item => item.id)
  selected.value = pageSelected.value === pageIds.length
    ? selected.value.filter(id => !pageIds.includes(id))
    : [...new Set([...selected.value, ...pageIds])]
}

function confirmRemoval() {
  const ids = pendingRemoval.value
  patch(ids, { excluded: true })
  lastRemoved.value = ids
  selected.value = selected.value.filter(id => !ids.includes(id))
  if (active.value && ids.includes(active.value.id)) active.value = null
  pendingRemoval.value = []
}

function restoreLastRemoval() {
  patch(lastRemoved.value, { excluded: false })
  lastRemoved.value = []
}

watch(active, () => { dimensions.value = [0, 0] })
function ready(width: number, height: number) {
  if (!active.value) return
  dimensions.value = [width, height]
  crop.value = [...(edits.value[active.value.id]?.crop ?? [0, 0, width, height])]
}

watch(() => [props.project, props.batch], () => {
  offset.value = 0
  selected.value = []
  lastRemoved.value = []
  pendingRemoval.value = []
}, { flush: 'sync' })

watch(() => [props.project, props.batch, offset.value, retry.value], async (_, __, cleanup) => {
  const controller = new AbortController()
  cleanup(() => controller.abort())
  active.value = null
  error.value = ''
  items.value = []
  loading.value = true
  try {
    const page = await listBatchMembers(props.project, props.batch, offset.value, 24, controller.signal)
    if (!controller.signal.aborted) items.value = page.items
  } catch (e) {
    if (!controller.signal.aborted) error.value = (e as Error).message
  } finally {
    if (!controller.signal.aborted) loading.value = false
  }
}, { immediate: true })
</script>
<template>
  <section class="ann-frame-results" :aria-busy="loading">
    <div class="annotation-toolbar">
      <strong>{{ text('保留图片', 'Retained images') }} {{ retained }} / {{ count }}</strong>
      <span>{{ text('已选', 'Selected') }} {{ selected.length }}</span>
      <label v-if="visible.length">
        <input type="checkbox" :checked="pageSelected === visible.length" :indeterminate="pageSelected > 0 && pageSelected < visible.length" @change="togglePage" />
        {{ text('选择本页', 'Select page') }}
      </label>
      <Button size="sm" variant="secondary" :disabled="!selected.length" @click="pendingRemoval = [...selected]"><Trash2 :size="14" />{{ text('移除所选', 'Remove selected') }}</Button>
      <Button v-if="lastRemoved.length" size="sm" variant="secondary" @click="restoreLastRemoval"><Undo2 :size="14" />{{ text('撤销上次移除', 'Undo last removal') }}</Button>
    </div>
    <InlineMessage v-if="error" tone="danger" :message="error">
      <template #actions><Button size="sm" @click="retry++">{{ text('重试', 'Retry') }}</Button></template>
    </InlineMessage>
    <p v-else-if="loading" role="status">{{ text('正在读取抽帧图片…', 'Loading extracted frames…') }}</p>
    <p v-else-if="!retained" role="status">{{ text('本次没有保留图片。至少保留一张图片才能继续。', 'Retain at least one image to continue.') }}</p>
    <div v-else class="ann-frames">
      <article v-for="item in visible" :key="item.id">
        <button type="button" :aria-pressed="active?.id === item.id" @click="active=item">
          <BatchMemberImage :project="project" :batch="batch" :member="item.id" :alt="item.file_name" thumbnail :edit="edits[item.id]" />
        </button>
        <label><input v-model="selected" type="checkbox" :value="item.id" /><span :title="item.file_name">{{ item.file_name }}</span></label>
      </article>
    </div>
    <PaginationControls v-if="retained && count > 24" :offset="offset" :limit="24" :item-count="items.length" :total-count="count" :page-sizes="[]" :disabled="loading" @previous="offset -= 24" @next="offset += 24" @go="offset = $event" />
    <section v-if="active" class="ann-frame-edit" :key="active.id">
      <strong>{{ active.file_name }}</strong>
      <div class="ann-frame-original"><BatchMemberImage :project="project" :batch="batch" :member="active.id" :alt="active.file_name" @dimensions="ready" />
        <svg v-if="dimensions[0] && validCrop" :viewBox="'0 0 '+dimensions.join(' ')" aria-hidden="true"><rect :x="crop[0]" :y="crop[1]" :width="crop[2]" :height="crop[3]" fill="none" stroke="var(--am-brand-primary)" stroke-width="2" vector-effect="non-scaling-stroke" /></svg>
      </div>
      <div class="ann-crop-fields"><label v-for="(label,i) in ['X','Y',text('宽','Width'),text('高','Height')]" :key="i">{{ label }}<input v-model.number="crop[i]" type="number" min="0" /></label></div>
      <div class="annotation-toolbar">
        <Button size="sm" :disabled="!validCrop" @click="patch([active.id],{crop:[...crop]})">{{ text('应用裁剪','Apply crop') }}</Button>
        <Button size="sm" @click="patch([active.id],{rotation:((edits[active.id]?.rotation || 0)+90)%360})"><RotateCw :size="14" />{{ edits[active.id]?.rotation || 0 }}°</Button>
        <Button size="sm" @click="pendingRemoval = [active.id]">{{ text('移除', 'Remove') }}</Button>
      </div>
    </section>
    <ConfirmDialog
      v-if="pendingRemoval.length"
      :title="text('移除所选抽帧图片', 'Remove selected frames')"
      :message="text(`从本次作业移除所选的 ${pendingRemoval.length} 张图片。原始抽帧批次仍可复用。`, `Remove ${pendingRemoval.length} selected images from this job. The original frame batch remains available.`)"
      :confirm-label="text('确认移除', 'Remove')"
      :cancel-label="text('取消', 'Cancel')"
      @confirm="confirmRemoval"
      @cancel="pendingRemoval = []"
    />
  </section>
</template>
<style scoped>
.ann-frame-results,.ann-frame-edit { display:grid; gap:12px; }
.ann-frames { display:grid; grid-template-columns:repeat(auto-fill,minmax(104px,1fr));gap:8px; }
.ann-frames article { min-width:0; }
.ann-frames button { display:grid;place-items:center;width:100%;height:84px;border:1px solid var(--am-border);border-radius:6px;background:var(--am-surface);overflow:hidden; }
.ann-frames button[aria-pressed=true] { border-color:var(--am-brand-primary); }
.ann-frames img { width:100%;height:100%;object-fit:contain; }
.ann-frames label { display:flex;align-items:center;gap:4px;font-size:12px; } .ann-frames span { overflow:hidden;text-overflow:ellipsis;white-space:nowrap; }
.ann-frame-original { position:relative;height:240px;background:var(--am-page); }
.ann-frame-original img,.ann-frame-original svg { position:absolute;inset:0;width:100%;height:100%;object-fit:contain; }
.ann-crop-fields { display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px; }
.ann-crop-fields input { width:100%; }
</style>
