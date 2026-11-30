<template>
  <PaginationControls :offset="offset" :limit="pageSize" :item-count="itemCount" :total-count="total"
    :disabled="loading" @previous="$emit('page', page - 1)" @next="$emit('page', page + 1)"
    @go="$emit('page', $event / pageSize + 1)" @update:limit="$emit('page-size', $event)" />
</template>

<script setup lang="ts">
import { computed } from 'vue'
import PaginationControls from '@/shared/ui/components/PaginationControls.vue'

const props = defineProps<{ page: number; pageSize: number; itemCount: number; total: number; loading?: boolean }>()
defineEmits<{ page: [number]; 'page-size': [number] }>()
const offset = computed(() => (props.page - 1) * props.pageSize)
</script>
