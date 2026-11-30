<template>
  <div class="ui-list-toolbar">
    <div v-if="$slots.search" class="ui-list-toolbar__search"><slot name="search" /></div>
    <div class="ui-list-toolbar__actions"><slot /></div>
  </div>
</template>

<style scoped>
.ui-list-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px 12px;
}
.ui-list-toolbar__search { flex: 1 1 180px; max-width: var(--am-list-search-width, 330px); min-width: 0; }
.ui-list-toolbar__actions { display: flex; align-items: center; justify-content: flex-end; flex-wrap: wrap; gap: 10px; margin-inline-start: auto; }
</style>
