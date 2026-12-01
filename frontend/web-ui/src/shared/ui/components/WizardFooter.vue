<template>
  <footer class="ui-wizard-footer">
    <div class="ui-wizard-footer__group"><slot name="start" /></div>
    <div class="ui-wizard-footer__group ui-wizard-footer__end"><slot /></div>
  </footer>
</template>

<style scoped>
.ui-wizard-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px;
  padding: 14px 20px;
  border-block-start: 1px solid var(--am-border);
  background: var(--am-surface);
}
.ui-wizard-footer__group { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.ui-wizard-footer__end { margin-inline-start: auto; }
</style>
