<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { Maximize, Pencil, Trash2, Undo2 } from '@lucide/vue'
import Button from '@/shared/ui/components/Button.vue'
import ConfirmDialog from '@/shared/ui/components/ConfirmDialog.vue'
import PaginationControls from '@/shared/ui/components/PaginationControls.vue'
import InlineMessage from '@/shared/ui/feedback/InlineMessage.vue'
import AnnotationFrameEdit from './AnnotationFrameEdit.vue'
import BatchMemberImage from './BatchMemberImage.vue'
import { listBatchMembers, type BatchMember, type FrameEdit } from '../services/annotation.service'
import { useAnnotationText } from '../composables/useAnnotationText'

const props = defineProps<{ project: string; batch: string; count: number }>()
const emit = defineEmits<{ editing: [active: boolean] }>()
const edits = defineModel<Record<number, FrameEdit>>({ required: true })
const { text } = useAnnotationText()
const pageSizes = [6, 12, 24]
const limit = ref(pageSizes[0])
const offset = ref(0)
const items = ref<BatchMember[]>([])
const error = ref('')
const selected = ref<number[]>([])
const pendingRemoval = ref<number[]>([])
const lastRemoved = ref<number[]>([])
const loading = ref(false)
const retry = ref(0)
const active = ref<{ member: BatchMember; previewOnly: boolean }>()
const editor = ref<InstanceType<typeof AnnotationFrameEdit>>()
const names = new Map<number, string>()
let returnFocus: HTMLElement | undefined

const retained = computed(() => props.count - Object.values(edits.value).filter(edit => edit.excluded).length)
const visible = computed(() => items.value.filter(item => !edits.value[item.id]?.excluded))
const pageSelected = computed(() => visible.value.filter(item => selected.value.includes(item.id)).length)
const pendingNames = computed(() => pendingRemoval.value.slice(0, 6).map(id => names.get(id)).filter(Boolean))

function patch(ids: number[], value: FrameEdit) {
  const next = { ...edits.value }
  ids.forEach(id => { next[id] = { ...next[id], ...value } })
  edits.value = next
}

async function openFrame(member: BatchMember, previewOnly: boolean, event: MouseEvent) {
  returnFocus = event.currentTarget as HTMLElement
  active.value = { member, previewOnly }
  await nextTick()
  editor.value?.focus()
}

async function closeFrame() {
  active.value = undefined
  await nextTick()
  returnFocus?.focus()
  returnFocus = undefined
}

function saveFrame(edit: FrameEdit) {
  if (!active.value) return
  const id = active.value.member.id
  const next = { ...edits.value }
  const excluded = next[id]?.excluded
  if (edit.crop || edit.rotation || excluded) next[id] = { ...edit, ...(excluded ? { excluded } : {}) }
  else delete next[id]
  edits.value = next
  void closeFrame()
}

function togglePage() {
  const pageIds = visible.value.map(item => item.id)
  selected.value = pageSelected.value === pageIds.length
    ? selected.value.filter(id => !pageIds.includes(id))
    : [...new Set([...selected.value, ...pageIds])]
}

function setPageSize(size: number) {
  offset.value = 0
  limit.value = size
}

function confirmRemoval() {
  const ids = pendingRemoval.value
  patch(ids, { excluded: true })
  lastRemoved.value = ids
  selected.value = selected.value.filter(id => !ids.includes(id))
  pendingRemoval.value = []
}

function restoreLastRemoval() {
  patch(lastRemoved.value, { excluded: false })
  lastRemoved.value = []
}

watch(() => !!active.value, current => emit('editing', current), { flush: 'sync' })
watch(() => [props.project, props.batch], () => {
  offset.value = 0
  selected.value = []
  lastRemoved.value = []
  pendingRemoval.value = []
  returnFocus = undefined
  names.clear()
}, { flush: 'sync' })

watch(() => [props.project, props.batch, offset.value, limit.value, retry.value], async (_, __, cleanup) => {
  const controller = new AbortController()
  cleanup(() => controller.abort())
  active.value = undefined
  error.value = ''
  items.value = []
  loading.value = true
  try {
    const page = await listBatchMembers(props.project, props.batch, offset.value, limit.value, controller.signal)
    if (!controller.signal.aborted) {
      items.value = page.items
      for (const item of page.items) names.set(item.id, item.file_name)
    }
  } catch (e) {
    if (!controller.signal.aborted) error.value = (e as Error).message
  } finally {
    if (!controller.signal.aborted) loading.value = false
  }
}, { immediate: true })
</script>

<template>
  <section class="ann-frame-results" :aria-busy="loading">
    <div v-show="!active" class="ann-frame-review">
      <div class="annotation-toolbar ann-frame-review__toolbar">
        <strong>{{ text('保留图片', 'Retained images') }} {{ retained }} / {{ count }}</strong>
        <label v-if="visible.length">
          <input type="checkbox" :checked="pageSelected === visible.length" :indeterminate="pageSelected > 0 && pageSelected < visible.length" @change="togglePage" />
          {{ text('选择本页', 'Select page') }}
        </label>
        <span>{{ text('已选', 'Selected') }} {{ selected.length }}</span>
        <span class="grow" />
        <Button size="sm" variant="secondary" :disabled="!selected.length" @click="pendingRemoval = [...selected]"><Trash2 :size="14" />{{ text('移除所选', 'Remove selected') }}</Button>
        <Button v-if="lastRemoved.length" size="sm" variant="secondary" @click="restoreLastRemoval"><Undo2 :size="14" />{{ text('撤销上次移除', 'Undo last removal') }}</Button>
      </div>
      <InlineMessage v-if="error" tone="danger" :message="error">
        <template #actions><Button size="sm" @click="retry++">{{ text('重试', 'Retry') }}</Button></template>
      </InlineMessage>
      <p v-else-if="loading" role="status">{{ text('正在读取抽帧图片…', 'Loading extracted frames…') }}</p>
      <p v-else-if="!retained" role="status">{{ text('本次没有保留图片。至少保留一张图片才能继续。', 'Retain at least one image to continue.') }}</p>
      <p v-else-if="!visible.length" role="status">{{ text('本页没有保留图片。', 'There are no retained images on this page.') }}</p>
      <div v-else class="ann-frames">
        <article v-for="item in visible" :key="item.id" class="ann-frame-card">
          <button
            type="button" class="ann-frame-card__image" :aria-label="text('编辑 ' + item.file_name, 'Edit ' + item.file_name)"
            @click="openFrame(item, false, $event)"
          >
            <BatchMemberImage :project="project" :batch="batch" :member="item.id" :alt="item.file_name" thumbnail :edit="edits[item.id]" />
          </button>
          <label class="ann-frame-card__select">
            <input v-model="selected" type="checkbox" :value="item.id" :aria-label="text('选择 ' + item.file_name, 'Select ' + item.file_name)" />
          </label>
          <div class="ann-frame-card__footer">
            <span :title="item.file_name">{{ item.file_name }}</span>
            <div class="ann-frame-card__actions">
              <Button size="sm" icon-only variant="ghost" :title="text('预览', 'Preview')" :aria-label="text('预览 ' + item.file_name, 'Preview ' + item.file_name)" @click="openFrame(item, true, $event)"><Maximize :size="14" /></Button>
              <Button size="sm" icon-only variant="ghost" :title="text('编辑', 'Edit')" :aria-label="text('编辑图片 ' + item.file_name, 'Edit image ' + item.file_name)" @click="openFrame(item, false, $event)"><Pencil :size="14" /></Button>
              <Button size="sm" icon-only variant="ghost" :title="text('移除', 'Remove')" :aria-label="text('移除 ' + item.file_name, 'Remove ' + item.file_name)" @click="pendingRemoval = [item.id]"><Trash2 :size="14" /></Button>
            </div>
          </div>
        </article>
      </div>
      <PaginationControls
        v-if="retained && count > pageSizes[0]" :offset="offset" :limit="limit" :item-count="items.length"
        :total-count="count" :page-sizes="pageSizes" :disabled="loading"
        @previous="offset -= limit" @next="offset += limit" @go="offset = $event" @update:limit="setPageSize"
      />
    </div>
    <AnnotationFrameEdit
      v-if="active" :key="active.member.id" ref="editor" :project="project" :batch="batch" :member="active.member"
      :edit="edits[active.member.id]" :preview-only="active.previewOnly" @save="saveFrame" @cancel="closeFrame"
    />
    <ConfirmDialog
      v-if="pendingRemoval.length"
      :title="text('移除所选抽帧图片', 'Remove selected frames')"
      :message="text('从本次作业移除所选的 ' + pendingRemoval.length + ' 张图片。原始抽帧批次仍可复用。', 'Remove ' + pendingRemoval.length + ' selected images from this job. The original frame batch remains available.')"
      :confirm-label="text('确认移除', 'Remove')"
      :cancel-label="text('取消', 'Cancel')"
      @confirm="confirmRemoval"
      @cancel="pendingRemoval = []"
    >
      <ul v-if="pendingNames.length" class="ann-frame-removal-names">
        <li v-for="name in pendingNames" :key="name">{{ name }}</li>
        <li v-if="pendingRemoval.length > pendingNames.length">{{ text('另有 ' + (pendingRemoval.length - pendingNames.length) + ' 张', (pendingRemoval.length - pendingNames.length) + ' more') }}</li>
      </ul>
    </ConfirmDialog>
  </section>
</template>

<style scoped>
.ann-frame-results { min-width: 0; container-type: inline-size; }
.ann-frame-review { display: grid; gap: 12px; min-width: 0; }
.ann-frame-review__toolbar label { display: inline-flex; align-items: center; gap: 5px; }
.ann-frames { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; }
.ann-frame-card {
  position: relative;
  min-width: 0;
  overflow: hidden;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-md);
  background: var(--am-surface);
}
.ann-frame-card:has(input:checked) { border-color: var(--am-brand-primary); }
.ann-frame-card__image {
  position: relative;
  display: grid;
  place-items: center;
  width: 100%;
  aspect-ratio: 16 / 9;
  max-height: 180px;
  padding: 0;
  border: 0;
  overflow: hidden;
  background: var(--am-surface-muted);
  cursor: pointer;
}
.ann-frame-card__image:focus-visible { outline-offset: -2px; }
.ann-frame-card__image img { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: contain; }
.ann-frame-card__select { position: absolute; inset: 6px auto auto 6px; display: grid; padding: 3px; border-radius: 4px; background: var(--am-surface); }
.ann-frame-card__select input { margin: 0; }
.ann-frame-card__footer { display: flex; align-items: center; justify-content: space-between; gap: 4px; padding: 4px 5px; font-size: 12px; }
.ann-frame-card__footer span { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ann-frame-card__actions { display: flex; flex-shrink: 0; gap: 2px; }
.ann-frame-card__actions .ui-button { min-width: 27px; min-height: 27px; width: 27px; height: 27px; padding: 0; }
.ann-frame-removal-names { overflow-wrap: anywhere; }
@container (max-width: 620px) {
  .ann-frame-card__footer { display: grid; gap: 2px; }
  .ann-frame-card__actions { justify-content: end; }
}
@container (max-width: 420px) {
  .ann-frames { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@container (max-width: 345px) {
  .ann-frames { grid-template-columns: minmax(0, 1fr); }
}
</style>
