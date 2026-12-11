<script setup lang="ts">
import { computed } from 'vue'
import Select from '@/shared/ui/components/Select.vue'
import { useAnnotationText } from '../composables/useAnnotationText'
import type { Category } from '../services/annotation.service'
import type { AutoAnnotationPreviewItem } from '../services/auto-annotation.service'

const props = defineProps<{
  item: AutoAnnotationPreviewItem
  categories: Category[]
  oriented: boolean
  pointNames: string[]
  hasSkeleton: boolean
}>()
const selection = defineModel<string>('selection', { required: true })
const showSkeleton = defineModel<boolean>('showSkeleton', { required: true })
const { text } = useAnnotationText()
const categoryById = computed(() => new Map(props.categories.map(c => [c.id, c])))
const index = computed(() => Math.max(0, props.item.objects.findIndex(obj => obj.id === selection.value)))
const object = computed(() => props.item.objects[index.value])
const category = computed(() => categoryById.value.get(object.value?.category_id ?? -1))
const score = computed(() => props.item.scores[index.value])
const choices = computed(() => props.item.objects.map((obj, i) => ({
  value: obj.id, label: `${categoryById.value.get(obj.category_id)?.name ?? obj.category_id} #${i + 1}`,
})))
const box = computed(() => object.value?.bbox)
const number = (value: number) => Number(value.toFixed(2)).toString()
const points = computed(() => {
  const values = object.value?.keypoints ?? []
  return Array.from({ length: Math.max(props.pointNames.length, values.length) }, (_, i) => {
    const p = values[i]
    const visibility = p?.[2] ?? 0
    return {
      name: props.pointNames[i] || `P${String(i + 1).padStart(2, '0')}`,
      coordinate: p && visibility ? `${number(p[0])}, ${number(p[1])}` : '—',
      visibility,
      state: visibility === 2 ? text('可见', 'Visible') : visibility === 1 ? text('遮挡', 'Occluded') : text('缺失', 'Missing'),
    }
  })
})
</script>

<template>
  <div v-if="object" class="ann-geometry">
    <header><strong>{{ text('当前样本', 'Current sample') }}</strong><small>{{ text('未写入', 'Not written') }}</small></header>
    <Select v-if="choices.length > 1" :model-value="object.id" floating :options="choices"
      :aria-label="text('选择预测对象', 'Select prediction')" @update:model-value="selection = String($event)" />
    <div class="ann-geometry__object">
      <span><i :style="{ backgroundColor: category?.color }" />{{ category?.name ?? object.category_id }}</span>
      <span v-if="score != null" :title="text('置信度', 'Confidence')">{{ score.toFixed(2) }}</span>
    </div>
    <dl class="ann-geometry__timing"><dt>{{ text('推理耗时', 'Inference time') }}</dt><dd>{{ Math.round(item.elapsed_ms) }} ms</dd></dl>
    <template v-if="oriented && box">
      <header><strong>{{ text('旋转框', 'Oriented box') }}</strong><small>px</small></header>
      <dl class="ann-geometry__box">
        <div><dt>{{ text('中心 X', 'Center X') }}</dt><dd>{{ number(box[0] + box[2] / 2) }}</dd></div>
        <div><dt>{{ text('中心 Y', 'Center Y') }}</dt><dd>{{ number(box[1] + box[3] / 2) }}</dd></div>
        <div><dt>{{ text('宽', 'Width') }}</dt><dd>{{ number(box[2]) }}</dd></div>
        <div><dt>{{ text('高', 'Height') }}</dt><dd>{{ number(box[3]) }}</dd></div>
        <div class="ann-geometry__angle"><dt>{{ text('旋转角度', 'Rotation') }}</dt><dd>{{ number(object.rotation) }}°</dd></div>
      </dl>
    </template>
    <template v-else-if="!oriented">
      <header><strong>{{ text('关键点', 'Keypoints') }}</strong><small>{{ points.filter(p => p.visibility === 2).length }} / {{ points.length }} {{ text('可见', 'visible') }}</small></header>
      <table :aria-label="text('关键点坐标与可见性', 'Keypoint coordinates and visibility')">
        <thead><tr><th>{{ text('名称', 'Name') }}</th><th>{{ text('坐标', 'Position') }} (px)</th><th>{{ text('状态', 'State') }}</th></tr></thead>
        <tbody>
          <tr v-for="(point, i) in points" :key="i">
            <th scope="row"><small>{{ i + 1 }}</small> {{ point.name }}</th>
            <td class="ann-geometry__coordinate">{{ point.coordinate }}</td><td>{{ point.state }}</td>
          </tr>
        </tbody>
      </table>
      <label v-if="hasSkeleton"><input v-model="showSkeleton" type="checkbox" />{{ text('显示骨架', 'Show skeleton') }}</label>
    </template>
  </div>
</template>

<style scoped>
.ann-geometry { display:grid; gap:10px; min-width:0; container-type:inline-size; font-size:13px; font-variant-numeric:tabular-nums; }
header,.ann-geometry__object,.ann-geometry__timing,.ann-geometry__box div { display:flex; align-items:baseline; justify-content:space-between; gap:5px; }
header { margin-top:3px; }
small,dt { font-size:12px; color:var(--am-text-muted); }
.ann-geometry__object { align-items:center; padding:8px; background:var(--am-brand-soft, var(--am-surface)); border:1px solid var(--am-brand-primary); border-radius:5px; }
.ann-geometry__object i { display:inline-block; width:9px; height:9px; border-radius:2px; margin-inline-end:6px; }
dl,dd { margin:0; }
.ann-geometry__box { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:8px 12px; }
.ann-geometry__angle { grid-column:1/-1; font-weight:650; }
table { width:100%; border-collapse:collapse; font-size:13px; }
th,td { font-weight:400; text-align:start; vertical-align:top; padding:5px 3px; border-bottom:1px solid var(--am-border); }
thead th { font-size:12px; color:var(--am-text-muted); }
th:first-child { padding-inline-start:0; }
th:last-child,td:last-child { text-align:end; padding-inline-end:0; }
.ann-geometry__coordinate { white-space:nowrap; }
label { display:flex; align-items:center; gap:6px; }
@container (max-width:225px) {
  .ann-geometry__box { grid-template-columns:1fr; }
  thead { position:absolute; clip-path:inset(50%); width:1px; height:1px; overflow:hidden; }
  tr { display:grid; grid-template-columns:minmax(0,1fr) auto; align-items:baseline; padding-block:5px; border-bottom:1px solid var(--am-border); }
  th,td { padding:0; border:0; }
  tbody th { grid-area:1/1; overflow-wrap:anywhere; }
  td:last-child { grid-area:1/2; }
  .ann-geometry__coordinate { grid-area:2/1/3/3; color:var(--am-text-muted); }
}
</style>
