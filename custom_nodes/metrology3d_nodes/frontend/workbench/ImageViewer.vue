<template>
  <dialog v-if="open" ref="dialog" @cancel.prevent="emit('close')">
    <button type="button" @click="emit('close')">×</button>
    <img v-if="image?.src?.startsWith('blob:')" :src="image.src" :alt="image.title">
  </dialog>
</template>
<script setup lang="ts">
import { ref, watchPostEffect } from 'vue'
defineProps<{open:boolean;image?:{src?:string;title?:string}}>()
const emit=defineEmits<{close:[]}>()
const dialog=ref<HTMLDialogElement>()
watchPostEffect(()=>{if(dialog.value&&!dialog.value.open)dialog.value.showModal()})
</script>
<style scoped>img{max-width:90vw;max-height:80vh;display:block}</style>
