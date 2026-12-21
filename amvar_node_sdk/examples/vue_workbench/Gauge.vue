<template>
  <section class="gauge">
    <header>
      <strong>量规读数模拟</strong>
      <span>项目 {{ project }}</span>
    </header>
    <p>标准长度 20 mm。调整补偿量可在本页试算，工作流参数保持不变。</p>
    <output aria-live="polite">{{ (20 + bias).toFixed(2) }} <small>mm</small></output>
    <label>
      补偿量 {{ bias.toFixed(2) }} mm
      <input v-model.number="bias" type="range" min="-5" max="5" step="0.25">
    </label>
    <button type="button" :disabled="bias === 0" @click="bias = 0">归零</button>
  </section>
</template>

<script setup lang="ts">
import { ref } from 'vue'

defineProps<{ project: string }>()
const bias = ref(0)
</script>

<style>
/* 宿主通过 ShadowRoot 隔离样式，避免生成依赖构建目录的作用域 ID。 */
.gauge {
  display: grid;
  gap: 16px;
  max-width: 520px;
  padding: 20px;
  border: 1px solid var(--am-border);
  border-radius: 10px;
  color: var(--am-text);
  background: var(--am-surface);
  font: 14px/1.5 system-ui, sans-serif;
}
header { display: flex; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
span, p { color: var(--am-text-muted); margin: 0; overflow-wrap: anywhere; }
output { font-size: 32px; font-weight: 650; font-variant-numeric: tabular-nums; }
small { font-size: 16px; }
label { display: grid; gap: 8px; }
input { margin: 0; accent-color: var(--am-action-primary); }
button {
  justify-self: start;
  border: 1px solid var(--am-border-strong);
  padding: 6px 16px;
  border-radius: 6px;
  font: inherit;
  color: inherit;
  background: var(--am-surface-soft);
  cursor: pointer;
}
button:disabled { opacity: .6; cursor: default; }
</style>
