<template>
  <div ref="rootElement" class="ui-multi-select" :class="{ 'is-open': open, 'is-disabled': disabled }">
    <button
      ref="triggerElement"
      class="ui-multi-select__button"
      type="button"
      :disabled="disabled"
      :aria-expanded="open"
      :aria-controls="open ? menuId : undefined"
      :aria-label="ariaLabel"
      :aria-activedescendant="open && activeIndex >= 0 ? optionId(activeIndex) : undefined"
      aria-haspopup="listbox"
      @click="toggleOpen"
      @keydown="handleTriggerKeydown"
      @blur="close"
    >
      <span v-if="selectedOptions.length === 0" class="ui-multi-select__placeholder">{{ resolvedPlaceholder }}</span>
      <span v-else class="ui-multi-select__chips">
        <span v-for="option in selectedOptions" :key="optionKey(option.value)" class="ui-multi-select__chip">
          {{ option.label }}
        </span>
      </span>
      <ChevronDown :size="16" />
    </button>
    <Teleport :to="menuHost">
      <div
        v-if="open"
        :id="menuId"
        ref="menuElement"
        class="ui-multi-select__menu"
        :style="menuStyle"
        role="listbox"
        :aria-label="ariaLabel"
        aria-multiselectable="true"
        @click.prevent.stop
      >
        <button
          v-for="(option, index) in options"
          :key="optionKey(option.value)"
          :id="optionId(index)"
          class="ui-multi-select__option"
          :class="{ 'is-selected': isSelected(option.value), 'is-active': activeIndex === index }"
          type="button"
          tabindex="-1"
          role="option"
          :aria-selected="isSelected(option.value)"
          @mousedown.prevent
          @click.prevent.stop="toggleOption(option.value)"
          @mouseenter="activeIndex = index"
        >
          <span class="ui-multi-select__option-check">
            <Check v-if="isSelected(option.value)" :size="14" />
          </span>
          <span class="ui-multi-select__option-text">
            <span>{{ option.label }}</span>
            <small v-if="option.description">{{ option.description }}</small>
          </span>
        </button>
      </div>
    </Teleport>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, shallowRef, useId, watch, type CSSProperties } from 'vue'
import { Check, ChevronDown } from '@lucide/vue'
import { useTranslation } from '@/platform/i18n'
import { revealSelectOption, selectMenuHost } from './select-menu'

type MultiSelectValue = string

interface MultiSelectOption {
  label: string
  value: MultiSelectValue
  description?: string
}

const props = withDefaults(
  defineProps<{
    modelValue: MultiSelectValue[]
    options: MultiSelectOption[]
    placeholder?: string
    disabled?: boolean
    ariaLabel?: string
  }>(),
  {
    placeholder: '',
    disabled: false,
  },
)

const { t } = useTranslation()
const emit = defineEmits<{
  'update:modelValue': [value: MultiSelectValue[]]
  change: [value: MultiSelectValue[]]
}>()

const rootElement = ref<HTMLElement | null>(null)
const triggerElement = ref<HTMLButtonElement | null>(null)
const menuElement = ref<HTMLElement | null>(null)
const open = ref(false)
const activeIndex = ref(-1)
const menuStyle = ref<CSSProperties>({})
const menuHost = shallowRef<HTMLElement | string>('body')
const menuId = `${useId()}-listbox`
const menuGap = 4
const menuMaxHeight = 220
const viewportMargin = 8

const selectedOptions = computed(() => props.options.filter((option) => props.modelValue.includes(option.value)))
const resolvedPlaceholder = computed(() => props.placeholder || t('common.selectPlaceholder'))

function optionKey(value: MultiSelectValue): string {
  return `string:${value}`
}

function isSelected(value: MultiSelectValue): boolean {
  return props.modelValue.includes(value)
}

function toggleOpen(): void {
  if (props.disabled) return
  if (open.value) {
    close()
    return
  }
  openMenu()
}

function close(): void {
  open.value = false
  activeIndex.value = -1
  menuStyle.value = {}
  document.removeEventListener('pointerdown', handleDocumentPointerDown)
  window.removeEventListener('resize', updateMenuPosition)
  window.removeEventListener('scroll', updateMenuPosition, true)
}

function optionId(index: number): string {
  return `${menuId}-option-${index}`
}

function openMenu(direction: 1 | -1 = 1): void {
  if (props.disabled || props.options.length === 0) return
  menuHost.value = selectMenuHost(triggerElement.value)
  open.value = true
  const selectedIndex = props.options.findIndex((option) => isSelected(option.value))
  activeIndex.value = selectedIndex >= 0 ? selectedIndex : direction > 0 ? 0 : props.options.length - 1
  void nextTick(updateMenuPosition)
  scrollActiveOption()
  document.addEventListener('pointerdown', handleDocumentPointerDown)
  window.addEventListener('resize', updateMenuPosition)
  window.addEventListener('scroll', updateMenuPosition, true)
}

function updateMenuPosition(event?: Event): void {
  if (!open.value || !rootElement.value) return
  if (event?.type === 'scroll' && event.target instanceof Node && menuElement.value?.contains(event.target)) return
  const triggerRect = rootElement.value.getBoundingClientRect()
  const viewportWidth = window.innerWidth
  const viewportHeight = window.innerHeight
  const scrollBoundary = rootElement.value.closest<HTMLElement>('.confirm-dialog__content')
  const boundaryRect = scrollBoundary?.getBoundingClientRect()
  const boundaryTop = Math.max(viewportMargin, boundaryRect?.top ?? viewportMargin)
  const boundaryBottom = Math.min(
    viewportHeight - viewportMargin,
    boundaryRect?.bottom ?? viewportHeight - viewportMargin,
  )
  const boundaryLeft = Math.max(viewportMargin, boundaryRect?.left ?? viewportMargin)
  const boundaryRight = Math.min(
    viewportWidth - viewportMargin,
    boundaryRect?.right ?? viewportWidth - viewportMargin,
  )

  // 滚动弹窗内容时，触发器离开可视区域就关闭菜单，避免 Teleport 菜单悬浮在弹窗外。
  if (triggerRect.bottom <= boundaryTop || triggerRect.top >= boundaryBottom) {
    close()
    return
  }

  const spaceBelow = boundaryBottom - triggerRect.bottom - menuGap
  const spaceAbove = triggerRect.top - boundaryTop - menuGap
  const openAbove = spaceBelow < menuMaxHeight && spaceAbove > spaceBelow
  const availableHeight = Math.max(0, Math.min(menuMaxHeight, openAbove ? spaceAbove : spaceBelow))
  if (availableHeight === 0) {
    close()
    return
  }
  const menuWidth = Math.min(triggerRect.width, boundaryRight - boundaryLeft)
  const menuLeft = Math.min(
    Math.max(boundaryLeft, triggerRect.left),
    Math.max(boundaryLeft, boundaryRight - menuWidth),
  )

  menuStyle.value = {
    top: openAbove ? 'auto' : `${triggerRect.bottom + menuGap}px`,
    bottom: openAbove ? `${viewportHeight - triggerRect.top + menuGap}px` : 'auto',
    left: `${menuLeft}px`,
    width: `${menuWidth}px`,
    maxHeight: `${availableHeight}px`,
  }
}

function moveActiveOption(direction: 1 | -1): void {
  if (!open.value) {
    openMenu(direction)
    return
  }
  const optionCount = props.options.length
  if (optionCount === 0) return
  activeIndex.value = (activeIndex.value + direction + optionCount) % optionCount
  scrollActiveOption()
}

function scrollActiveOption(): void {
  void nextTick(() => {
    if (open.value && activeIndex.value >= 0) revealSelectOption(menuElement.value, document.getElementById(optionId(activeIndex.value)))
  })
}

function handleTriggerKeydown(event: KeyboardEvent): void {
  if (props.disabled) return
  if (event.key === 'Escape') {
    if (open.value) {
      event.preventDefault()
      event.stopPropagation()
    }
    close()
    return
  }
  if (event.key === 'Tab') { close(); return }
  if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
    event.preventDefault()
    moveActiveOption(event.key === 'ArrowDown' ? 1 : -1)
    return
  }
  if ((event.key === 'Enter' || event.key === ' ') && open.value && activeIndex.value >= 0) {
    event.preventDefault()
    const option = props.options[activeIndex.value]
    if (option) toggleOption(option.value)
  }
}

function toggleOption(value: MultiSelectValue): void {
  if (!open.value || props.disabled || !props.options.some(option => option.value === value)) return
  const nextValue = isSelected(value)
    ? props.modelValue.filter((item) => item !== value)
    : [...props.modelValue, value]
  emit('update:modelValue', nextValue)
  emit('change', nextValue)
}

function handleDocumentPointerDown(event: PointerEvent): void {
  if (!open.value) return
  const target = event.target
  if (!(target instanceof Node)) return
  if (rootElement.value?.contains(target)) return
  if (menuElement.value?.contains(target)) return
  // 若控件被 label 包裹，点击 label 文案会触发原生合成 click，放行避免关闭后立刻重开。
  const ancestorLabel = rootElement.value?.closest('label')
  if (ancestorLabel && ancestorLabel.contains(target) && ancestorLabel.control === triggerElement.value) return
  close()
}

onBeforeUnmount(close)
watch(() => props.disabled, disabled => { if (disabled) close() })
watch(() => props.options.map(({ label, value, description }) => JSON.stringify([label, value, description])).join('\n'), () => {
  if (open.value) close()
})
</script>
