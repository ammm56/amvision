<template>
  <div ref="rootRef" class="ann-color-picker">
    <button
      ref="triggerRef"
      type="button"
      class="ann-color-trigger"
      :disabled="disabled"
      :aria-label="ariaLabel || text('选择颜色', 'Pick color')"
      :aria-expanded="open"
      @click="toggleOpen"
    >
      <span class="ann-color-trigger__swatch" :style="{ background: modelValue }" />
      <span class="ann-color-trigger__hex">{{ modelValue.toUpperCase() }}</span>
    </button>

    <Teleport to="body">
      <div
        v-if="open && !disabled"
        ref="popoverRef"
        class="ann-color-popover"
        role="dialog"
        :aria-label="text('预设颜色', 'Preset colors')"
        :style="popoverStyle"
      >
        <div class="ann-color-grid">
          <button
            v-for="hex in PRESET_COLORS"
            :key="hex"
            type="button"
            class="ann-color-cell"
            :class="{ 'is-active': modelValue.toLowerCase() === hex.toLowerCase() }"
            :style="{ background: hex }"
            :title="hex"
            :aria-label="hex"
            @click="pickPreset(hex)"
          />
        </div>
        <div class="ann-color-footer">
          <button type="button" class="ann-color-custom-btn" @click="openNativePicker">
            <Pipette :size="13" />
            {{ text('自定义…', 'Custom…') }}
          </button>
          <input
            ref="nativeInput"
            class="ann-color-native-hidden"
            type="color"
            :value="modelValue"
            :disabled="disabled"
            tabindex="-1"
            @input="onNativeInput"
          />
        </div>
      </div>
    </Teleport>
  </div>
</template>

<script setup lang="ts">
import { onBeforeUnmount, ref } from 'vue'
import { Pipette } from '@lucide/vue'
import { useAnnotationText } from '../composables/useAnnotationText'

const PRESET_COLORS = [
  '#00D992',
  '#3385FF',
  '#F59E0B',
  '#EF4444',
  '#8B5CF6',
  '#EC4899',
  '#06B6D4',
  '#84CC16',
  '#F97316',
  '#64748B',
]

const props = withDefaults(
  defineProps<{
    modelValue: string
    disabled?: boolean
    ariaLabel?: string
  }>(),
  {
    disabled: false,
    ariaLabel: '',
  },
)

const emit = defineEmits<{
  'update:modelValue': [value: string]
}>()

const { text } = useAnnotationText()
const rootRef = ref<HTMLElement | null>(null)
const triggerRef = ref<HTMLButtonElement | null>(null)
const popoverRef = ref<HTMLElement | null>(null)
const nativeInput = ref<HTMLInputElement | null>(null)
const open = ref(false)
const popoverStyle = ref<Record<string, string>>({})

const POPOVER_WIDTH = 176
const POPOVER_ESTIMATED_HEIGHT = 124

function updatePopoverPosition() {
  const trigger = triggerRef.value
  if (!trigger || typeof window === 'undefined') return
  const rect = trigger.getBoundingClientRect()
  const spaceBelow = window.innerHeight - rect.bottom - 8
  const top =
    spaceBelow >= POPOVER_ESTIMATED_HEIGHT || rect.top < POPOVER_ESTIMATED_HEIGHT
      ? rect.bottom + 6
      : Math.max(8, rect.top - POPOVER_ESTIMATED_HEIGHT - 6)
  const left = Math.max(8, Math.min(rect.left, window.innerWidth - POPOVER_WIDTH - 8))
  popoverStyle.value = {
    top: `${Math.round(top)}px`,
    left: `${Math.round(left)}px`,
  }
}

function handleOutsideClick(event: PointerEvent) {
  const target = event.target as Node | null
  if (!target) return
  if (rootRef.value?.contains(target) || popoverRef.value?.contains(target)) return
  closePopover()
}

function handleViewportChange() {
  if (open.value) updatePopoverPosition()
}

function attachListeners() {
  window.addEventListener('pointerdown', handleOutsideClick)
  window.addEventListener('scroll', handleViewportChange, true)
  window.addEventListener('resize', handleViewportChange)
}

function detachListeners() {
  window.removeEventListener('pointerdown', handleOutsideClick)
  window.removeEventListener('scroll', handleViewportChange, true)
  window.removeEventListener('resize', handleViewportChange)
}

function closePopover() {
  open.value = false
  detachListeners()
}

function toggleOpen() {
  if (props.disabled) return
  if (open.value) {
    closePopover()
    return
  }
  updatePopoverPosition()
  open.value = true
  attachListeners()
}

function pickPreset(hex: string) {
  emit('update:modelValue', hex)
  closePopover()
}

function openNativePicker() {
  nativeInput.value?.click()
}

function onNativeInput(event: Event) {
  emit('update:modelValue', (event.target as HTMLInputElement).value)
}

onBeforeUnmount(() => {
  detachListeners()
})
</script>

<style scoped>
.ann-color-picker {
  position: relative;
  display: inline-flex;
  align-items: center;
}
.ann-color-trigger {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 30px;
  padding: 2px 8px 2px 4px;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-sm);
  background: var(--am-input, var(--am-surface));
  color: var(--am-text);
  font: inherit;
  cursor: pointer;
  transition: border-color var(--am-motion-fast) var(--am-ease-standard);
}
.ann-color-trigger:hover:not(:disabled) {
  border-color: var(--am-border-strong);
}
.ann-color-trigger:focus-visible {
  outline: 2px solid var(--am-input-focus-ring);
  outline-offset: 1px;
}
.ann-color-trigger:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
.ann-color-trigger__swatch {
  width: 18px;
  height: 18px;
  border-radius: 4px;
  border: 1px solid rgb(0 0 0 / 0.14);
  flex-shrink: 0;
}
.ann-color-trigger__hex {
  font-family: var(--am-font-mono);
  font-size: 11px;
  color: var(--am-text-muted);
}
.ann-color-popover {
  position: fixed;
  z-index: 950;
  width: 176px;
  padding: 10px;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-md);
  background: var(--am-surface);
  box-shadow: 0 8px 24px rgb(0 0 0 / 0.16);
  display: grid;
  gap: 8px;
}
.ann-color-grid {
  display: grid;
  grid-template-columns: repeat(5, 1fr);
  gap: 6px;
}
.ann-color-cell {
  width: 24px;
  height: 24px;
  border-radius: 5px;
  border: 2px solid transparent;
  padding: 0;
  cursor: pointer;
}
.ann-color-cell.is-active {
  border-color: var(--am-text-strong);
  box-shadow: 0 0 0 1px var(--am-surface) inset;
}
.ann-color-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  border-top: 1px solid var(--am-border);
  padding-top: 6px;
}
.ann-color-custom-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  border: 0;
  background: transparent;
  color: var(--am-text);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
  padding: 2px 4px;
  border-radius: 4px;
}
.ann-color-custom-btn:hover {
  background: var(--am-hover-surface);
  color: var(--am-brand-primary);
}
.ann-color-native-hidden {
  position: absolute;
  opacity: 0;
  width: 1px;
  height: 1px;
  pointer-events: none;
}
</style>
