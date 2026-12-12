<template>
  <div
    class="file-picker"
    :class="{ 'file-picker--dragging': dragging, 'file-picker--disabled': disabled, 'file-picker--has-file': selectedFiles.length > 0 }"
    @dragenter.prevent="activateDrag"
    @dragover.prevent="activateDrag"
    @dragleave.prevent="deactivateDrag"
    @drop.prevent="handleDrop"
  >
    <Label
      class="file-picker__label"
      :class="{ 'file-picker__label--visually-hidden': !showLabel }"
      :for="inputId"
    >{{ label }}</Label>
    <VisuallyHidden>
      <input
        :id="inputId"
        ref="inputElement"
        class="file-picker__native-input"
        type="file"
        :accept="nativeAccept"
        :multiple="multiple"
        :disabled="disabled"
        :aria-invalid="rejectedFiles.length > 0 || undefined"
        :aria-describedby="rejectedFiles.length > 0 ? `${inputId}-error` : undefined"
        tabindex="-1"
        @change="handleInputChange"
      />
    </VisuallyHidden>

    <div class="file-picker__dropzone" @click="openFileDialog">
      <div class="file-picker__icon" aria-hidden="true">
        <component :is="iconComponent" :size="22" />
      </div>
      <div class="file-picker__content">
        <slot name="content">
        <strong v-if="selectedFiles.length === 0">{{ t('common.filePicker.noFile') }}</strong>
        <span v-if="selectedFiles.length === 0">{{ description || t('common.filePicker.dropHint') }}</span>
        <ul v-if="selectedFiles.length > 0" class="file-picker__files">
          <li v-for="file in selectedFiles" :key="`${file.name}-${file.size}-${file.lastModified}`">
            <span class="file-picker__file-name" :title="file.name">{{ file.name }}</span>
            <span class="file-picker__file-size">{{ formatFileSize(file.size) }}</span>
          </li>
        </ul>
        </slot>
      </div>
      <div class="file-picker__actions">
        <Button size="sm" variant="secondary" :disabled="disabled" @click.stop="openFileDialog">
          <slot name="choose-label">{{ selectedFiles.length > 0 ? t('common.filePicker.replace') : t('common.filePicker.choose') }}</slot>
        </Button>
        <Button v-if="selectedFiles.length > 0 && showClear" size="sm" variant="ghost" :disabled="disabled" @click.stop="clearFiles">
          <X :size="14" />
          {{ t('common.filePicker.clear') }}
        </Button>
      </div>
    </div>
    <p v-if="rejectedFiles.length" :id="`${inputId}-error`" class="file-picker__error" role="alert">
      {{ t('common.filePicker.typeRejected', { files: rejectedFiles.join(', '), accept }) }}
    </p>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, useId, watch } from 'vue'
import { FileArchive, ImageUp, UploadCloud, X } from '@lucide/vue'
import { Label, VisuallyHidden } from 'reka-ui'
import { useI18n } from 'vue-i18n'

import Button from './Button.vue'

type FilePickerIcon = 'upload' | 'image' | 'archive'
type FilePickerValue = File | File[] | null

const props = withDefaults(
  defineProps<{
    modelValue?: FilePickerValue
    id?: string
    label: string
    description?: string
    accept?: string
    multiple?: boolean
    disabled?: boolean
    icon?: FilePickerIcon
    showLabel?: boolean
    showClear?: boolean
  }>(),
  {
    modelValue: null,
    id: '',
    description: '',
    accept: '',
    multiple: false,
    disabled: false,
    icon: 'upload',
    showLabel: true,
    showClear: true,
  },
)

const emit = defineEmits<{
  'update:modelValue': [value: FilePickerValue]
  change: [value: FilePickerValue]
  rejected: []
}>()

const { t } = useI18n()
const generatedInputId = useId()
const inputElement = ref<HTMLInputElement | null>(null)
const dragging = ref(false)
const rejectedFiles = ref<string[]>([])
watch([() => props.accept, () => props.modelValue, () => props.disabled], () => { rejectedFiles.value = [] })

const inputId = computed(() => props.id || generatedInputId)
const acceptRules = computed(() => props.accept.split(',').map(item => item.trim().toLowerCase()).filter(Boolean))
// 浏览器无法按通用二进制 MIME 枚举 PLY/PCD 等扩展名；选择后仍严格检查声明类型。
const nativeAccept = computed(() => acceptRules.value.includes('application/octet-stream') ? '' : props.accept)
const selectedFiles = computed(() => {
  if (Array.isArray(props.modelValue)) return props.modelValue
  return props.modelValue ? [props.modelValue] : []
})
const iconComponent = computed(() => {
  if (props.icon === 'image') return ImageUp
  if (props.icon === 'archive') return FileArchive
  return UploadCloud
})

function openFileDialog(): void {
  if (props.disabled) return
  inputElement.value?.click()
}

function handleInputChange(event: Event): void {
  const input = event.target as HTMLInputElement
  applyFiles(Array.from(input.files ?? []))
  input.value = ''
}

function handleDrop(event: DragEvent): void {
  dragging.value = false
  if (props.disabled) return
  const files = Array.from(event.dataTransfer?.files ?? [])
  applyFiles(files)
}

function applyFiles(files: File[]): void {
  if (props.disabled) return
  const acceptedFiles = files.filter((file) => matchesAccept(file))
  if (acceptedFiles.length === 0) {
    if (files.length > 0) {
      rejectedFiles.value = files.map(file => file.name)
      emit('rejected')
    }
    return
  }
  rejectedFiles.value = []
  const nextValue = props.multiple ? acceptedFiles : acceptedFiles[0]
  emit('update:modelValue', nextValue)
  emit('change', nextValue)
}

function clearFiles(): void {
  if (props.disabled) return
  rejectedFiles.value = []
  emit('update:modelValue', null)
  emit('change', null)
  if (inputElement.value) inputElement.value.value = ''
}

function activateDrag(): void {
  if (!props.disabled) dragging.value = true
}

function deactivateDrag(): void {
  dragging.value = false
}

function matchesAccept(file: File): boolean {
  if (acceptRules.value.length === 0) return true
  const fileName = file.name.toLowerCase()
  const fileType = (file.type || 'application/octet-stream').toLowerCase()
  return acceptRules.value.some((rule) => {
    if (rule.startsWith('.')) return fileName.endsWith(rule)
    if (rule.endsWith('/*')) return fileType.startsWith(rule.slice(0, -1))
    return fileType === rule
  })
}

function formatFileSize(size: number): string {
  if (size < 1024) return `${size} B`
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`
  return `${(size / 1024 / 1024).toFixed(1)} MB`
}
</script>

<style scoped>
.file-picker__error {
  margin: 6px 0 0;
  color: var(--am-danger-text);
  font-size: 12px;
  overflow-wrap: anywhere;
}
.file-picker__label--visually-hidden {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  margin: -1px;
  overflow: hidden;
  clip: rect(0, 0, 0, 0);
  white-space: nowrap;
  border: 0;
}
</style>
