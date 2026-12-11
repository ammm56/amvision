<script setup lang="ts">
import { computed } from 'vue'
import { useAnnotationText } from '../composables/useAnnotationText'
const ratios = defineModel<[number, number, number]>({ required: true })
defineProps<{ disabled?: boolean }>()
const { text } = useAnnotationText()
const second = computed(() => ratios.value[0] + ratios.value[1])
function adjust(event: Event, first: boolean) {
  const position = Number((event.target as HTMLInputElement).value)
  const a = first ? Math.min(second.value, position) : ratios.value[0]
  const b = first ? second.value : Math.max(a, position)
  ratios.value = [a, b - a, 100 - b]
  ;(event.target as HTMLInputElement).value = String(first ? a : b)
}
</script>
<template>
  <fieldset class="ann-split" :disabled="disabled">
    <legend>{{ text('样本划分', 'Sample splits') }}</legend>
    <div class="ann-split__rail" :style="{ '--train': ratios[0] + '%', '--valid': second + '%' }">
      <input type="range" min="0" max="100" step="1" :value="ratios[0]" :aria-label="text('训练集结束位置', 'Training boundary')" @input="adjust($event, true)" />
      <input type="range" min="0" max="100" step="1" :value="second" :aria-label="text('验证集结束位置', 'Validation boundary')" @input="adjust($event, false)" />
    </div>
    <div class="ann-split__labels"><span>{{ text('训练','Train') }} {{ ratios[0] }}%</span><span>{{ text('验证','Validation') }} {{ ratios[1] }}%</span><span>{{ text('测试','Test') }} {{ ratios[2] }}%</span></div>
  </fieldset>
</template>
<style scoped>
.ann-split { min-width: 0; margin: 0; padding: 0; border: 0; font-size: 13px; }
.ann-split__rail { position: relative; margin: 14px 8px; height: 6px; border-radius: 4px; background: linear-gradient(to right, var(--am-brand-primary) 0 var(--train), #558dd7 var(--train) var(--valid), #c39150 var(--valid) 100%); }
.ann-split__rail input { position: absolute; inset: -8px -8px; width: calc(100% + 16px); height: 22px; margin: 0; padding: 0; border: 0; appearance: none; background: transparent; pointer-events: none; }
.ann-split__rail input:focus-visible { z-index: 1; outline: 2px solid var(--am-brand-primary); }
.ann-split__rail input::-webkit-slider-thumb { appearance: none; width: 16px; height: 18px; border: 2px solid var(--am-text-muted); background: var(--am-surface); border-radius: 5px; pointer-events: auto; cursor: ew-resize; }
.ann-split__rail input::-moz-range-thumb { width: 14px; height: 16px; background: var(--am-surface); pointer-events: auto; cursor: ew-resize; }
.ann-split__labels { display: flex; justify-content: space-between; gap: 6px; font-variant-numeric: tabular-nums; }
</style>
