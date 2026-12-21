<template>
  <dialog ref="dialog" class="confirm-dialog" :aria-label="title" @cancel.prevent="emit('cancel')" @keydown.stop>
    <header><strong>{{ title }}</strong><button type="button" :aria-label="cancelLabel" @click="emit('cancel')">×</button></header>
    <section><p v-if="message">{{ message }}</p><slot /></section>
    <footer>
      <slot name="leading-actions" />
      <button type="button" @click="emit('cancel')">{{ cancelLabel }}</button>
      <button v-if="showConfirm !== false" type="button" class="apply" :disabled="confirmDisabled" @click="emit('confirm')">{{ confirmLabel }}</button>
    </footer>
  </dialog>
</template>
<script setup lang="ts">
import { onMounted, onBeforeUnmount, ref } from 'vue'
withDefaults(defineProps<{title:string;message?:string;cancelLabel:string;confirmLabel:string;confirmDisabled?:boolean;showConfirm?:boolean}>(),{showConfirm:true})
const emit=defineEmits<{cancel:[];confirm:[]}>()
const dialog=ref<HTMLDialogElement>()
onMounted(()=>dialog.value?.showModal())
onBeforeUnmount(()=>dialog.value?.close())
</script>
<style scoped>
dialog{background:var(--am-surface,#fff);color:var(--am-text,#222);border:1px solid var(--am-border,#ccc);padding:0;border-radius:8px;width:min(1240px,94vw);max-height:92dvh;min-width:0;font:inherit}
dialog[open]{display:grid;grid-template-rows:auto minmax(0,1fr) auto}
dialog::backdrop{background:#12182166}
section{overflow:auto;min-width:0;padding:16px}
header,footer{display:flex;align-items:center;gap:10px;padding:10px 16px}
header{justify-content:space-between;border-bottom:1px solid var(--am-border)}
footer{justify-content:flex-end;border-top:1px solid var(--am-border)}
.apply{background:var(--am-brand-primary,#1665c0);color:white}
</style>
