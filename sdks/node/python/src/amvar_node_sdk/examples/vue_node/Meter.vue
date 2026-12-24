<template>
  <section>
    <div class="reading">
      <span>校正结果</span>
      <output>{{ result ?? '—' }}</output>
    </div>
    <form v-if="field" @submit.prevent="submit">
      <div class="stepper">
        <button type="button" aria-label="减一" :disabled="locked || !valid || value === 0" @click="step(-1)">−</button>
        <input type="number" v-model="value" aria-label="原始读数" placeholder="原始读数" required
          min="0" max="8192" step="any" :disabled="locked" @input="message = ''" />
        <button type="button" aria-label="加一" :disabled="locked || !valid || value === 8192" @click="step(1)">+</button>
      </div>
      <button class="submit" :disabled="locked || !valid">{{ pending ? '提交中' : '提交读数' }}</button>
    </form>
    <small v-if="field" role="status">{{ !valid && value !== '' ? '请输入 0 至 8192 之间的读数' : message || (disabled && !pending ? '暂停输入' : '') }}</small>
  </section>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { Host } from '../../workbench'
const props = defineProps<{ field: boolean; result: number | null; disabled: boolean; send?: Host['sendValue'] }>()
const value = ref<number | ''>('')
const message = ref('')
const pending = ref(false)
// 服务端撤销读数后清除旧回执，原始输入由操作员自行确认。
watch(() => props.result, result => { if (result === null) message.value = '' })
const locked = computed(() => props.disabled || pending.value)
const valid = computed(() => typeof value.value === 'number' && value.value >= 0 && value.value <= 8192)
function step(delta: number) {
  message.value = ''
  value.value = Math.min(8192, Math.max(0, Number(value.value) + delta))
}
async function submit() {
  if (locked.value || !valid.value || !props.send) return
  pending.value = true
  message.value = ''
  try {
    await props.send(value.value)
    message.value = '已提交读数 ' + value.value
  } catch {
    message.value = '未确认成功，请核对执行记录'
  } finally {
    pending.value = false
  }
}
</script>

<style>
section { display: grid; gap: 10px; max-width: 440px; margin: auto; font: inherit; color: var(--am-text); }
.reading, form, .stepper { display: flex; align-items: center; gap: 8px; }
.reading { justify-content: space-between; }
output { font-size: 26px; font-weight: 600; font-variant-numeric: tabular-nums; }
form { flex-wrap: wrap; }
.stepper { flex: 1 1 146px; gap: 4px; min-width: 0; }
input, button { height: 34px; box-sizing: border-box; font: inherit; color: inherit; border-radius: 6px; border: 1px solid var(--am-border-strong); background: var(--am-surface-soft); }
button { cursor: pointer; min-width: 34px; }
button:hover:not(:disabled) { border-color: var(--am-action-primary); }
input { width: 100%; min-width: 0; text-align: center; }
.submit { background: var(--am-action-primary); border: none; color: var(--am-action-primary-text, #09271f); padding-inline: 12px; }
:disabled { opacity: .55; cursor: default; }
small { color: var(--am-text-muted); min-height: 18px; }
</style>
