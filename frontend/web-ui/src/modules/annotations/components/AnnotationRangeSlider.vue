<template>
  <label class="ann-slider" :class="{ 'is-disabled': disabled }">
    <span class="ann-slider__label">{{ label }}</span>
    <span class="ann-slider__track-wrap">
      <input
        class="ann-slider__input"
        type="range"
        :value="modelValue"
        :min="min"
        :max="max"
        :step="step"
        :disabled="disabled"
        :aria-label="label"
        :style="trackStyle"
        @input="onInput"
      />
    </span>
    <span class="ann-slider__value">{{ modelValue }}{{ unit }}</span>
  </label>
</template>

<script setup lang="ts">
import { computed } from 'vue'

const props = withDefaults(
  defineProps<{
    modelValue: number
    min: number
    max: number
    step?: number
    label: string
    unit?: string
    disabled?: boolean
  }>(),
  {
    step: 1,
    unit: '',
    disabled: false,
  },
)

const emit = defineEmits<{
  'update:modelValue': [value: number]
}>()

const percent = computed(() => {
  const span = props.max - props.min
  if (span <= 0) return 0
  return Math.max(0, Math.min(100, ((props.modelValue - props.min) / span) * 100))
})

const trackStyle = computed(() => ({
  background: `linear-gradient(to right, var(--am-brand-primary) 0%, var(--am-brand-primary) ${percent.value}%, var(--am-border) ${percent.value}%, var(--am-border) 100%)`,
}))

function onInput(event: Event) {
  const next = Number((event.target as HTMLInputElement).value)
  if (!Number.isNaN(next)) emit('update:modelValue', next)
}
</script>

<style scoped>
.ann-slider {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
  color: var(--am-text);
  white-space: nowrap;
  user-select: none;
}
.ann-slider.is-disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
.ann-slider__label {
  color: var(--am-text-muted);
}
.ann-slider__track-wrap {
  display: inline-flex;
  align-items: center;
  width: 96px;
}
.ann-slider__input {
  -webkit-appearance: none;
  appearance: none;
  width: 100%;
  height: 5px;
  margin: 0;
  padding: 0;
  border: 0;
  border-radius: 999px;
  cursor: pointer;
}
.ann-slider__input:disabled {
  cursor: not-allowed;
}
.ann-slider__input:focus-visible {
  outline: 2px solid var(--am-input-focus-ring);
  outline-offset: 4px;
}
.ann-slider__input::-webkit-slider-thumb {
  -webkit-appearance: none;
  appearance: none;
  width: 14px;
  height: 14px;
  border-radius: 50%;
  border: 2px solid var(--am-surface);
  background: var(--am-brand-primary);
  box-shadow: 0 1px 3px rgb(0 0 0 / 0.25);
  transition: transform var(--am-motion-fast) var(--am-ease-standard);
}
.ann-slider__input:not(:disabled)::-webkit-slider-thumb:hover {
  transform: scale(1.12);
}
.ann-slider__input::-moz-range-thumb {
  width: 14px;
  height: 14px;
  border-radius: 50%;
  border: 2px solid var(--am-surface);
  background: var(--am-brand-primary);
  box-shadow: 0 1px 3px rgb(0 0 0 / 0.25);
}
.ann-slider__value {
  min-width: 38px;
  font-variant-numeric: tabular-nums;
  font-weight: 600;
  color: var(--am-text-strong);
}
</style>
