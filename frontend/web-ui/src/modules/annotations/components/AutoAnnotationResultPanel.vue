<script setup lang="ts">
import { computed, ref } from 'vue'
import TabList from '@/shared/ui/navigation/TabList.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import AutoAnnotationGeometryResult from './AutoAnnotationGeometryResult.vue'
import { formatCoord } from '../services/instance-mask'
import { useAnnotationText } from '../composables/useAnnotationText'
import type { AnnotationType, Category } from '../services/annotation.service'
import type { AutoAnnotationPreviewItem } from '../services/auto-annotation.service'

const props = defineProps<{ item: AutoAnnotationPreviewItem; categories: Category[]; task: AnnotationType; pointNames?: string[]; hasSkeleton?: boolean }>()
const selection = defineModel<string>('selection', { default: '' })
const showSkeleton = defineModel<boolean>('showSkeleton', { default: true })
const { text } = useAnnotationText()
const tab = ref('results')
const classification = computed(() => props.task === 'classification')
const geometry = computed(() => props.task === 'obb' || props.task === 'pose')
const categoryById = computed(() => new Map(props.categories.map(category => [category.id, category])))
const tabs = computed(() => [
  { id: 'results', label: classification.value ? text('分类结果', 'Classification') : geometry.value ? text('对象', 'Objects') : text('预测结果', 'Predictions'), count: classification.value ? undefined : props.item.objects.length },
  { id: 'properties', label: text('属性', 'Properties') },
])
</script>

<template>
  <aside class="annotation-panel ann-predictions">
    <TabList v-model="tab" :tabs="tabs" :label="text('当前样本结果', 'Sample results')" variant="underline" />
    <div class="ann-result-body">
      <template v-if="tab === 'properties'">
        <dl>
          <dt>{{ text('文件名', 'File') }}</dt><dd>{{ item.file_name }}</dd>
          <dt>{{ text('原图尺寸', 'Image size') }}</dt><dd>{{ item.width }} × {{ item.height }} px</dd>
          <dt>{{ text('预测耗时', 'Prediction time') }}</dt><dd>{{ Math.round(item.elapsed_ms) }} ms</dd>
        </dl>
      </template>
      <template v-else>
        <InlineError v-if="item.error" :message="item.error" />
        <p v-else-if="!item.objects.length">{{ text('未检测到候选', 'No predictions') }}</p>
        <AutoAnnotationGeometryResult v-else-if="geometry" :item="item" :categories="categories"
          :oriented="task === 'obb'" :point-names="pointNames ?? []" :has-skeleton="!!hasSkeleton"
          v-model:selection="selection" v-model:show-skeleton="showSkeleton" />
        <template v-else><section v-for="(object, index) in item.objects" :key="object.id">
          <div class="ann-result-labels">
            <span>{{ text('预测类别', 'Predicted class') }}</span><span v-if="item.scores[index] != null">{{ classification ? text('类别概率', 'Probability') : text('置信度', 'Confidence') }}</span>
          </div>
          <div class="ann-result-values">
            <strong><i v-if="categoryById.get(object.category_id)" :style="{ backgroundColor: categoryById.get(object.category_id)?.color }" />{{ categoryById.get(object.category_id)?.name ?? object.category_id }}</strong>
            <strong v-if="item.scores[index] != null">{{ Math.round(item.scores[index]! * 100) }}%</strong>
          </div>
          <dl v-if="classification">
            <dt>{{ text('标注范围', 'Scope') }}</dt><dd>{{ text('整张图片', 'Whole image') }}</dd>
          </dl>
          <template v-else-if="object.polygons?.length">
            <details v-for="(ring, r) in [...object.polygons, ...(object.holes ?? [])]" :key="r">
              <summary>{{ r < object.polygons.length ? text('外轮廓', 'Contour') : text('孔洞', 'Hole') }} · {{ ring.length / 2 }} {{ text('点', 'points') }}</summary>
              <table>
                <thead><tr><th>{{ text('顶点', 'Point') }}</th><th>X</th><th>Y</th></tr></thead>
                <tbody><tr v-for="n in Math.floor(ring.length / 2)" :key="n"><td>P{{ String(n).padStart(2, '0') }}</td><td>{{ formatCoord(ring[2*n-2]!) }}</td><td>{{ formatCoord(ring[2*n-1]!) }}</td></tr></tbody>
              </table>
            </details>
          </template>
          <dl v-else-if="object.bbox">
            <dt>{{ text('左上角', 'Origin') }}</dt><dd>({{ object.bbox[0] }}, {{ object.bbox[1] }})</dd>
            <dt>{{ text('尺寸', 'Size') }}</dt><dd>{{ object.bbox[2] }} × {{ object.bbox[3] }} px</dd>
          </dl>
        </section></template>
      </template>
      <dl v-if="!geometry || tab === 'properties' || !item.objects.length"><dt>{{ text('写入状态', 'Write status') }}</dt><dd>{{ text('未写入', 'Not written') }}</dd></dl>
    </div>
  </aside>
</template>

<style scoped>
.ann-predictions { display: flex; flex-direction: column; min-height: 0; min-width: 0; padding: 0; }
.ann-result-body { min-height: 0; overflow: auto; padding: 12px; font-size: 13px; overflow-wrap: anywhere; }
.ann-result-body section + section { border-top: 1px solid var(--am-border); padding-top: 12px; }
.ann-result-labels, .ann-result-values { display: flex; justify-content: space-between; gap: 6px; }
.ann-result-labels, dt { color: var(--am-text-muted); font-size: 12px; }
.ann-result-values { margin: 4px 0 12px; font-variant-numeric: tabular-nums; }
.ann-result-values i { display: inline-block; width: 9px; height: 9px; margin-inline-end: 5px; border-radius: 2px; }
dl { display: grid; grid-template-columns: auto minmax(0, 1fr); gap: 6px; margin: 0 0 12px; }
dd { margin: 0; text-align: end; font-variant-numeric: tabular-nums; }
details { margin-block: 8px; }
summary { cursor: pointer; }
table { width: 100%; margin-block: 6px; border-collapse: collapse; text-align: start; font-variant-numeric: tabular-nums; }
th, td { text-align: end; padding-block: 2px; }
th:first-child, td:first-child { text-align: start; }
</style>
