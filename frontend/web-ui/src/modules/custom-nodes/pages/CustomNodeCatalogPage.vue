<template>
  <section ref="pageSection" class="page-stack custom-node-catalog-page paged-workbench">
    <div class="custom-node-catalog__navigation">
      <TabList
        class="custom-node-catalog__tabs"
        variant="underline"
        :model-value="activeTab"
        :tabs="tabs"
        :label="t('customNodes.title')"
        @update:model-value="selectTab"
      />
      <div class="custom-node-catalog__nav-actions">
        <Button v-if="canRead && !denied" variant="secondary" :disabled="loading" :loading="loading" @click="loadCatalog">
          <RefreshCw :size="16" />
          {{ t('common.refresh') }}
        </Button>
        <Button v-if="operationAvailable && canRead && !denied" variant="secondary" @click="changeDrawer?.reopen()">{{ t(operationPending ? 'customNodes.ui.pending' : 'customNodes.ui.lastResult') }}</Button>
        <Button
          v-if="activeTab === 'packs' && canRead && canWrite && !denied && (!ready || nodePackRows.length || loading)"
          variant="primary"
           :disabled="loading || actionKey !== null || operationPending"
          @click="beginChange({ action: 'install' })"
        >
          <Upload :size="16" />
          {{ t('customNodes.actions.install') }}
        </Button>
      </div>
    </div>

    <NodePackChangeDrawer v-if="canRead && !denied" ref="changeDrawer" :intent="changeIntent" :can-write="canWrite" :storage-key="operationStorageKey"
      :pack-names="packNames" @pending="operationPending = $event" @available="operationAvailable = $event"
      @close="changeIntent = null" @changed="refreshAfterChange" @diagnostics="showDiagnostics" @pack="openRelatedPack" />
    <EmptyState v-if="!canRead || denied" :title="t('customNodes.ui.noAccess')" :description="t('customNodes.ui.noAccessHint')">
      <ButtonLink to="/projects" variant="secondary">{{ t('customNodes.ui.returnProjects') }}</ButtonLink>
      <Button v-if="canRead && denied" variant="secondary" @click="loadCatalog">{{ t('customNodes.ui.retry') }}</Button>
    </EmptyState>
    <template v-else>
    <InlineError :message="errorMessage" />
    <p v-if="ready && stale[readKey] && (activeTab !== 'diagnostics' || filteredIssues.length)" class="muted-note" role="status">
      {{ t('customNodes.ui.loadFailed') }} {{ checked[readKey] ? t('customNodes.ui.lastRead', { time: formatTimestamp(checked[readKey]) }) : '' }}
    </p>
    <PageLoading v-if="loading && !ready" />
    <EmptyState v-else-if="!ready" :title="t('customNodes.ui.loadFailed')">
      <Button variant="secondary" @click="loadCatalog">{{ t('customNodes.ui.retry') }}</Button>
    </EmptyState>

    <section v-else-if="activeTab === 'nodes'" class="catalog-workbench paged-workbench__region">
      <div class="catalog-workbench__main paged-workbench__region">
        <div class="catalog-toolbar">
          <SearchField class="catalog-toolbar__search" v-model="keyword" :aria-label="t('customNodes.fields.keyword')" :placeholder="t('customNodes.searchPlaceholder')" />

          <div class="catalog-toolbar__actions">
            <div class="catalog-toolbar__filter"><span>{{ t('customNodes.fields.source') }}</span><SelectField :aria-label="t('customNodes.fields.source')" :model-value="sourceFilter" :options="sourceOptions" @update:model-value="setSourceFilter" /></div>
            <div class="catalog-toolbar__filter"><span>{{ t('customNodes.ui.purpose') }}</span><SelectField :aria-label="t('customNodes.ui.purpose')" :model-value="categoryFilter" :options="categoryOptions" @update:model-value="setCategoryFilter" /></div>
            <details ref="advancedDetails" class="catalog-filter-menu" @toggle="resetFilterDraft" @keydown.esc.stop="closeAdvanced">
              <summary class="ui-button ui-button--secondary ui-button--md">
                <ListFilter :size="16" />
                {{ t('customNodes.actions.filters') }}
                <span v-if="activeFilterCount" class="catalog-filter-menu__count">{{ activeFilterCount }}</span>
              </summary>
              <div class="catalog-filter-menu__panel">
                <label class="field">
                  <span>{{ t('customNodes.fields.nodePack') }}</span>
                  <SelectField :model-value="draftFilters.pack" :options="nodePackOptions" @update:model-value="draftFilters.pack = selectValue($event)" />
                </label>
                <label class="field">
                  <span>{{ t('customNodes.fields.payloadType') }}</span>
                  <SelectField :model-value="draftFilters.port" :options="payloadOptions" @update:model-value="draftFilters.port = selectValue($event)" />
                </label>
                <label class="field">
                  <span>{{ t('customNodes.fields.capability') }}</span>
                  <SelectField :model-value="draftFilters.capability" :options="capabilityOptions" @update:model-value="draftFilters.capability = selectValue($event)" />
                </label>
                <label class="field">
                  <span>{{ t('customNodes.fields.runtimeKind') }}</span>
                  <SelectField :model-value="draftFilters.runtime" :options="runtimeKindOptions" @update:model-value="draftFilters.runtime = selectValue($event)" />
                </label>
                <div class="catalog-toolbar__actions">
                  <Button size="sm" variant="ghost" @click="clearNodeFilters(); closeAdvanced()">{{ t('customNodes.actions.clearFilters') }}</Button>
                  <Button size="sm" variant="primary" @click="applyAdvanced">{{ t('customNodes.ui.apply') }}</Button>
                </div>
              </div>
            </details>
          </div>
        </div>

        <div v-if="appliedFilters.length" class="catalog-applied-filters">
          <Button v-for="filter in appliedFilters" :key="filter.label" size="sm" variant="secondary" @click="filter.clear()">{{ filter.label }} ×</Button>
        </div>
        <EmptyState
          v-if="filteredNodes.length === 0"
          :title="t(nodePackFilter !== 'all' && !countByPack(nodePackFilter) ? 'customNodes.ui.noCatalogNodes' : 'customNodes.emptyTitle')"
        >
          <Button v-if="keyword || sourceFilter !== 'all' || categoryFilter !== 'all' || appliedFilters.length" variant="secondary" @click="resetNodeSearch">{{ t('customNodes.actions.clearFilters') }}</Button>
        </EmptyState>

        <div v-else class="paged-list">
          <div class="resource-table custom-node-catalog__table paginated-table">
            <table>
              <thead>
                <tr>
                  <th>{{ t('customNodes.columns.node') }}</th>
                  <th>{{ t('customNodes.columns.source') }}</th>
                  <th>{{ t('customNodes.columns.ports') }}</th>
                  <th class="catalog-secondary">{{ t('customNodes.fields.version') }}</th><th>{{ t('customNodes.ui.actions') }}</th>
                </tr>
              </thead>
              <tbody>
                <tr
                  v-for="node in pageNodes"
                  :key="node.node_type_id"
                  :class="{ 'is-selected': selectedNode?.node_type_id === node.node_type_id }"
                  :aria-selected="selectedNode?.node_type_id === node.node_type_id"
                >
                  <td>
                    <button type="button" class="resource-table__row-action" :title="readNodeDisplayName(node) || node.node_type_id" @click="selectNode(node)">
                      <strong>{{ readNodeDisplayName(node) || node.node_type_id }}</strong>
                    </button>
                    <span class="catalog-description">{{ readNodeDescription(node) }}</span>
                  </td>
                  <td>{{ readNodeSource(node) }}</td>
                  <td>{{ node.input_ports.length }} / {{ node.output_ports.length }}</td>
                  <td class="catalog-secondary">{{ node.version || '—' }}</td>
                  <td><Button size="sm" variant="ghost" class="ui-button--row-view" @click.stop="selectNode(node)">{{ t('customNodes.ui.view') }}</Button></td>
                </tr>
              </tbody>
            </table>
          </div>
          <PaginationControls :offset="offsets.nodes" :limit="limits.nodes"
            :item-count="pageNodes.length" :total-count="filteredNodes.length" @update:limit="setPageSize"
            @go="setOffset" @next="setOffset(offsets.nodes + limits.nodes)" @previous="setOffset(offsets.nodes - limits.nodes)" />
        </div>
      </div>

      <SideDrawer plain :open="!!selectedNode" :title="selectedNode ? readNodeDisplayName(selectedNode) : t('customNodes.detail.title')" :close-label="t('common.close')" panel-class="node-management-drawer" @close="closeNodeDetails">
        <NodeCatalogDetail v-if="selectedNode" :key="selectedNode.node_type_id" :node="selectedNode" :source="readNodeSource(selectedNode)" :can-open-editor="canWrite" @pack="openRelatedPack" />
        <template #footer>
          <div v-if="selectedNode" class="node-pack-actions node-pack-actions--end">
            <span v-if="copyStatus" role="status" class="muted-note">{{ copyStatus }}</span>
            <Button variant="secondary" @click="closeNodeDetails">{{ t('common.close') }}</Button>
            <Button variant="primary" @click="copyText(selectedNode.node_type_id)"><Copy :size="15" />{{ t('customNodes.ui.copyId') }}</Button>
          </div>
        </template>
      </SideDrawer>

    </section>

    <section v-else-if="activeTab === 'packs'" class="node-pack-workbench paged-workbench__region">
      <div class="catalog-toolbar">
        <SearchField class="catalog-toolbar__search" v-model="keyword" :aria-label="t('customNodes.fields.keyword')" :placeholder="t('customNodes.ui.searchPacks')" />
        <SelectField :aria-label="t('customNodes.fields.loadStatus')" :model-value="packFilter" :options="packStateOptions" @update:model-value="packFilter = selectValue($event)" />
      </div>
      <EmptyState v-if="!filteredPacks.length" :title="t(nodePackRows.length ? 'customNodes.ui.noMatches' : 'customNodes.ui.noPacks')">
        <Button v-if="nodePackRows.length" variant="secondary" @click="search.packs = ''; packFilter = 'all'">{{ t('customNodes.actions.clearFilters') }}</Button>
        <template v-else>
          <Button variant="secondary" @click="selectTab('nodes')">{{ t('customNodes.ui.allPacks') }}</Button>
          <Button v-if="canWrite && !loading" variant="primary" :disabled="actionKey !== null || operationPending" @click="beginChange({ action: 'install' })">{{ t('customNodes.actions.install') }}</Button>
        </template>
      </EmptyState>
      <div v-else class="resource-table node-pack-workbench__table paginated-table">
        <table>
          <thead>
            <tr>
              <th>{{ t('customNodes.columns.pack') }}</th>
              <th class="catalog-secondary">{{ t('customNodes.fields.version') }}</th>
              <th>{{ t('customNodes.ui.enabledState') }}</th>
              <th>{{ t('customNodes.fields.loadStatus') }}</th>
              <th class="catalog-secondary">{{ t('customNodes.fields.nodeCount') }}</th>
              <th>{{ t('customNodes.ui.actions') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="pack in pagePacks"
              :key="pack.id"
              :class="{ 'is-selected': selectedNodePackId === pack.id }"
            >
              <td>
                <button type="button" class="resource-table__row-action" :title="pack.displayName" @click="selectNodePack(pack.id)"><strong>{{ pack.displayName }}</strong></button>
                <span v-if="pack.description !== '-'" class="catalog-description">{{ pack.description }}</span>
              </td>
              <td class="catalog-secondary">{{ pack.version }}</td>
              <td>{{ pack.state === 'unknown' ? '—' : t(pack.enabled ? 'customNodes.ui.enabled' : 'customNodes.status.disabled') }}</td>
              <td><StatusBadge :tone="pack.statusTone">{{ pack.statusLabel }}</StatusBadge></td>
              <td class="catalog-secondary">{{ pack.nodeCount }}</td>
              <td>
                <div class="node-pack-row-actions">
                  <Button size="sm" variant="ghost" class="ui-button--row-view" @click="selectNodePack(pack.id)">{{ t('customNodes.ui.view') }}</Button>
                  <NodePackRowMenu :enabled="pack.enabled" :can-change="canWrite && pack.state !== 'unknown'" :busy="loading || actionKey !== null"
                    :can-download="canWrite && canDownloadCurrent(pack)" :download-busy="!!downloadRequest"
                    :operation-pending="operationPending" @action="handlePackMenu(pack, $event)" />
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <PaginationControls v-if="filteredPacks.length" :offset="offsets.packs" :limit="limits.packs" :item-count="pagePacks.length" :total-count="filteredPacks.length"
        @go="setOffset" @next="setOffset(offsets.packs + limits.packs)" @previous="setOffset(offsets.packs - limits.packs)" @update:limit="setPageSize" />
      <SideDrawer plain :open="!!selectedNodePackRow" :title="selectedNodePackRow?.displayName || t('customNodes.ui.packDetail')" :close-label="t('common.close')" panel-class="node-management-drawer" @close="selectedNodePackId = null">
        <template v-if="selectedNodePackRow">
          <div class="node-pack-heading">
            <StatusBadge :tone="selectedNodePackRow.statusTone">{{ selectedNodePackRow.statusLabel }}</StatusBadge>
            <StatusBadge v-if="!canWrite" tone="neutral">{{ t('customNodes.ui.readOnly') }}</StatusBadge>
            <p v-if="selectedNodePackRow.description !== '-'" class="muted-note">{{ selectedNodePackRow.description }}</p>
          </div>
          <TabList variant="underline" :model-value="packTab" :tabs="packDetailTabs" :label="t('customNodes.ui.packDetail')" @update:model-value="packTab = $event" />
          <InlineError :message="errorMessage" />
          <InlineMessage v-if="validation?.packId === selectedNodePackRow.id && validation.origin === 'packs'"
            class="node-pack-validation" :tone="validation.tone"
            :title="validation.message ? validation.title : undefined" :message="validation.message || validation.title" />
          <div v-if="packTab === 'overview'" class="node-detail-panel__section">
            <dl class="node-pack-facts">
              <div v-for="item in selectedNodePackDetails.filter((item) => overviewKeys.includes(item.key))" :key="item.key">
                <dt>{{ item.label }}</dt>
                <dd>{{ item.value }} <button v-if="item.key === 'node-count'" type="button" class="catalog-link" @click="browsePackNodes(selectedNodePackRow.id)">{{ t('customNodes.ui.viewNodes') }}</button></dd>
              </div>
            </dl>
            <section v-if="selectedNodePackRow.capabilities.length">
              <h3>{{ t('customNodes.fields.capabilityTags') }}</h3>
              <ul class="node-pack-capabilities"><li v-for="capability in selectedNodePackRow.capabilities" :key="capability">{{ capability }}</li></ul>
            </section>
            <details class="node-catalog-inspector__runtime">
              <summary>{{ t('customNodes.ui.technical') }}</summary>
              <dl class="node-pack-facts">
                <div v-for="item in selectedNodePackDetails.filter((item) => !overviewKeys.includes(item.key))" :key="item.key"><dt>{{ item.label }}</dt><dd>{{ item.value }}</dd></div>
              </dl>
              <Button size="sm" variant="secondary" @click="copyText(selectedNodePackRow.id)"><Copy :size="14" />{{ t('customNodes.ui.copyId') }}</Button>
              <p v-if="copyStatus" role="status" class="muted-note">{{ copyStatus }}</p>
            </details>
          </div>
          <section v-else-if="packTab === 'versions'" class="node-detail-panel__section">
            <h3>{{ t('customNodes.detail.versions') }}</h3>
            <InlineError :message="packDetailError" />
            <Button v-if="packDetailError" size="sm" variant="secondary" @click="loadSelectedNodePackLifecycle(selectedNodePackRow.id)">{{ t('customNodes.ui.retry') }}</Button>
            <p v-else-if="versionLoading" role="status" class="muted-note">{{ t('customNodes.ui.detailLoading') }}</p>
            <template v-else>
              <div v-if="versionRows.length" class="resource-table node-pack-versions">
                <table>
                  <thead><tr><th scope="col">{{ t('customNodes.ui.versions') }}</th><th v-if="canWrite" scope="col">{{ t('customNodes.ui.actions') }}</th></tr></thead>
                  <tbody>
                    <tr v-for="version in versionRows" :key="version.version">
                      <td>
                        <div class="node-pack-version-label">
                          <strong>{{ version.version }}</strong>
                          <StatusBadge v-if="version.active" tone="success">{{ t('customNodes.status.active') }}</StatusBadge>
                        </div>
                        <span v-if="version.installed_at" class="node-pack-version-meta">
                          {{ formatTimestamp(version.installed_at) }} / {{ version.installed_by }}
                        </span>
                        <code v-if="version.content_sha256" class="node-pack-version-meta" :title="version.content_sha256">{{ shortHash(version.content_sha256) }}</code>
                      </td>
                      <td v-if="canWrite">
                        <div class="node-pack-version-actions">
                          <Button v-if="version.download_available" size="sm" variant="ghost" class="ui-button--row-view"
                            :disabled="!!downloadRequest" :loading="downloadRequest?.packId === selectedNodePackRow.id && downloadRequest.version === version.version"
                            :aria-label="t('customNodes.ui.downloadVersionZip', { version: version.version })"
                            @click="downloadVersion(selectedNodePackRow.id, version.version)">
                            <Download :size="14" aria-hidden="true" />{{ t('customNodes.ui.downloadZip') }}
                          </Button>
                          <span v-else class="node-pack-version-meta">{{ t('customNodes.ui.zipUnavailable') }}</span>
                          <Button v-if="!version.active" size="sm" variant="ghost"
                            :disabled="loading || actionKey !== null || operationPending"
                            @click="beginChange({ action: 'rollback', node_pack_id: selectedNodePackRow.id, target_version: version.version, version: selectedNodePackRow.version })">
                            <RotateCcw :size="14" aria-hidden="true" />{{ t('customNodes.actions.rollback') }}
                          </Button>
                        </div>
                      </td>
                    </tr>
                  </tbody>
                </table>
              </div>
              <p v-else class="muted-note">{{ t('customNodes.messages.noVersions') }}</p>
            </template>
          </section>

          <section v-else-if="packTab === 'dependencies'" class="node-detail-panel__section">
            <h3>{{ t('customNodes.ui.requires') }}</h3>
            <div v-if="selectedNodePackDependencies.length" class="resource-table node-pack-dependencies">
              <table>
                <thead><tr><th>{{ t('customNodes.fields.nodePack') }}</th><th>{{ t('customNodes.ui.selectedRange') }}</th><th>{{ t('customNodes.ui.installedVersion') }}</th><th>{{ t('customNodes.columns.status') }}</th></tr></thead>
                <tbody>
                  <tr v-for="dependency in selectedNodePackDependencies" :key="dependency.key">
                    <td><button v-if="packNames[dependency.nodePackId]" type="button" class="resource-table__row-action" :title="packNames[dependency.nodePackId]" @click="selectNodePack(dependency.nodePackId)">{{ packNames[dependency.nodePackId] }}</button><span v-else>{{ dependency.nodePackId }}</span></td>
                    <td>{{ dependency.versionRange }}</td>
                    <td>{{ dependency.version ?? '—' }}</td>
                    <td><StatusBadge :tone="dependency.satisfied ? 'success' : dependency.checked ? 'warning' : 'neutral'">{{ dependencyLabel(dependency) }}</StatusBadge></td>
                  </tr>
                </tbody>
              </table>
            </div>
            <p v-else class="muted-note">{{ t('customNodes.messages.noDependencies') }}</p>
            <h3>{{ t('customNodes.ui.requiredBy') }}</h3>
            <div v-if="reverseDependencies.length" class="resource-table node-pack-dependencies">
              <table>
                <thead><tr><th>{{ t('customNodes.fields.nodePack') }}</th><th>{{ t('customNodes.ui.selectedRange') }}</th><th>{{ t('customNodes.fields.version') }}</th><th>{{ t('customNodes.columns.status') }}</th></tr></thead>
                <tbody><tr v-for="dependency in reverseDependencies" :key="dependency.key">
                  <td><button type="button" class="resource-table__row-action" :title="dependency.pack.displayName" @click="selectNodePack(dependency.pack.id)">{{ dependency.pack.displayName }}</button></td>
                  <td>{{ dependency.range }}</td><td>{{ dependency.pack.version }}</td>
                  <td><StatusBadge :tone="dependency.pack.statusTone">{{ dependency.pack.statusLabel }}</StatusBadge></td>
                </tr></tbody>
              </table>
            </div>
            <p v-else class="muted-note">{{ t('customNodes.ui.noDependents') }}</p>
          </section>

          <NodePackRecords v-else-if="packTab === 'records'" :key="selectedNodePackRow.id" :pack-id="selectedNodePackRow.id" :refresh="checked.packs" />

        </template>
        <template #footer>
          <div v-if="selectedNodePackRow" class="node-pack-actions">
            <Button size="sm" variant="secondary" @click="selectedNodePackId = null">{{ t('common.close') }}</Button>
            <div class="node-pack-actions node-pack-actions--end">
            <Button
              size="sm"
              variant="secondary"
              :disabled="loading || actionKey !== null"
              :loading="actionKey === 'validate:' + selectedNodePackRow.id"
              @click="validateSelectedNodePack(selectedNodePackRow.id)"
            >
              <CircleCheck v-if="actionKey !== 'validate:' + selectedNodePackRow.id" :size="15" />
              {{ t('customNodes.actions.validate') }}
            </Button>
            <Button
              v-if="canWrite && selectedNodePackRow.state !== 'unknown' && !selectedNodePackRow.enabled"
              size="sm"
              variant="primary"
              :disabled="loading || actionKey !== null || operationPending"
              @click="beginChange({ action: 'enable', node_pack_id: selectedNodePackRow.id, version: selectedNodePackRow.version })"
            >
              <Power :size="15" />
              {{ t('customNodes.actions.enable') }}
            </Button>
            <Button
              v-else-if="canWrite && selectedNodePackRow.state !== 'unknown'"
              size="sm"
              variant="secondary"
              :disabled="loading || actionKey !== null || operationPending"
              @click="beginChange({ action: 'disable', node_pack_id: selectedNodePackRow.id, version: selectedNodePackRow.version })"
            >
              <PowerOff :size="15" />
              {{ t('customNodes.actions.disable') }}
            </Button>
            </div>
          </div>
        </template>
      </SideDrawer>
    </section>

    <section v-else class="node-diagnostics-workbench paged-workbench__region">
      <div class="catalog-toolbar">
        <SearchField class="catalog-toolbar__search" v-model="keyword" :aria-label="t('customNodes.fields.keyword')" :placeholder="t('customNodes.ui.searchIssues')" />
        <div class="catalog-toolbar__actions">
          <SelectField :aria-label="t('customNodes.columns.status')" :model-value="issueFilter" :options="severityOptions" @update:model-value="issueFilter = selectValue($event)" />
          <Button v-if="canWrite" variant="secondary" :disabled="loading || actionKey !== null || operationPending" @click="beginChange({ action: 'reload' })"><RefreshCw :size="15" />{{ t('customNodes.actions.reload') }}</Button>
        </div>
      </div>
      <InlineMessage v-if="validation?.origin === 'diagnostics' && !selectedIssue" class="node-pack-validation"
        :tone="validation.tone" :title="validation.title" :message="validation.message" />
      <div class="resource-table node-diagnostics-workbench__table paginated-table" :class="{ 'node-diagnostics-workbench__table--empty': !filteredIssues.length }" :aria-busy="loading">
        <table>
          <thead>
            <tr>
              <th>{{ t('customNodes.columns.status') }}</th>
              <th>{{ t('customNodes.columns.pack') }}</th>
              <th>{{ t('customNodes.columns.issue') }}</th>
              <th class="catalog-secondary">{{ t('customNodes.ui.checkedAt') }}</th><th>{{ t('customNodes.ui.actions') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-if="!filteredIssues.length" class="node-diagnostics-empty-row">
              <td colspan="5">
                <div class="node-diagnostics-empty" role="status">
                  <template v-if="loading">
                    <strong>{{ t('customNodes.ui.loading') }}</strong>
                  </template>
                  <template v-else-if="stale.packs">
                    <strong>{{ t('customNodes.ui.loadFailed') }}</strong>
                    <small>{{ t('customNodes.ui.lastRead', { time: formatTimestamp(checked.packs) }) }}</small>
                  </template>
                  <template v-else-if="diagnosticIssues.length">
                    <strong>{{ t('customNodes.ui.noMatches') }}</strong>
                    <Button size="sm" variant="secondary" @click="search.diagnostics = ''; issueFilter = 'all'">{{ t('customNodes.actions.clearFilters') }}</Button>
                  </template>
                  <template v-else>
                    <span class="node-diagnostics-empty__icon"><Check :size="26" aria-hidden="true" /></span>
                    <strong>{{ t('customNodes.messages.noIssuesTitle') }}</strong>
                    <small>{{ t('customNodes.ui.scanTime') }} <time :datetime="diagnosticsCheckedAt">{{ formatTimestamp(diagnosticsCheckedAt) }}</time></small>
                  </template>
                </div>
              </td>
            </tr>
            <tr v-for="issue in pageIssues" :key="issue.id">
              <td><StatusBadge :tone="issue.tone">{{ issue.level }}</StatusBadge></td>
              <td>{{ packNames[issue.packId] || issue.packId || t('customNodes.ui.unknownIssue') }}</td>
              <td>{{ issue.title }}</td>
              <td class="catalog-secondary">{{ formatTimestamp(issue.observedAt) }}</td>
              <td><Button size="sm" variant="ghost" class="ui-button--row-view" @click="selectedIssue = issue; copyStatus = ''; validation = null">{{ t('customNodes.ui.view') }}</Button></td>
            </tr>
          </tbody>
          <tfoot v-if="!diagnosticIssues.length && !loading && !stale.packs">
            <tr><td colspan="5">{{ t('customNodes.messages.zeroIssues') }}</td></tr>
          </tfoot>
        </table>
      </div>
      <PaginationControls v-if="filteredIssues.length" :offset="offsets.diagnostics" :limit="limits.diagnostics" :item-count="pageIssues.length" :total-count="filteredIssues.length"
        @go="setOffset" @next="setOffset(offsets.diagnostics + limits.diagnostics)" @previous="setOffset(offsets.diagnostics - limits.diagnostics)" @update:limit="setPageSize" />
      <SideDrawer plain :open="!!selectedIssue" :title="t('customNodes.ui.issueDetail')" :close-label="t('common.close')" @close="selectedIssue = null">
        <div v-if="selectedIssue" class="node-issue">
          <div class="node-issue__heading">
            <StatusBadge :tone="selectedIssue.tone">{{ selectedIssue.level }}</StatusBadge>
            <h3>{{ selectedIssue.title }}</h3>
          </div>
          <InlineError :message="errorMessage" />
          <InlineMessage v-if="validation?.origin === 'diagnostics' && validation.packId === selectedIssue.packId"
            :tone="validation.tone" :title="validation.title" :message="validation.message" />
          <dl class="node-pack-facts">
            <div><dt>{{ t('customNodes.ui.problemSource') }}</dt><dd>{{ packNames[selectedIssue.packId] || selectedIssue.packId || t('customNodes.ui.unknownIssue') }}</dd></div>
            <div><dt>{{ t('customNodes.ui.scanTime') }}</dt><dd>{{ formatTimestamp(selectedIssue.observedAt) }}</dd></div>
          </dl>
          <div v-if="issueDependencies.length" class="resource-table node-pack-dependencies">
            <table>
              <thead><tr><th>{{ t('customNodes.fields.nodePack') }}</th><th>{{ t('customNodes.ui.selectedRange') }}</th><th>{{ t('customNodes.ui.installedVersion') }}</th><th>{{ t('customNodes.columns.status') }}</th></tr></thead>
              <tbody><tr v-for="dependency in issueDependencies" :key="dependency.key">
                <td>{{ packNames[dependency.nodePackId] ?? dependency.nodePackId }}</td><td>{{ dependency.versionRange }}</td>
                <td>{{ dependency.version ?? '—' }}</td><td><StatusBadge tone="warning">{{ dependencyLabel(dependency) }}</StatusBadge></td>
              </tr></tbody>
            </table>
          </div>
          <NodePackProblemFacts v-else :details="selectedIssue.details" :pack-names="packNames" />
          <details class="node-catalog-inspector__runtime"><summary>{{ t('customNodes.ui.technical') }}</summary><pre class="json-view">{{ formatJson(selectedIssue.details) }}</pre></details>
          <p v-if="copyStatus" role="status">{{ copyStatus }}</p>
        </div>
        <template #footer>
          <div v-if="selectedIssue" class="node-pack-actions">
            <Button size="sm" variant="secondary" @click="copyIssue">{{ t('customNodes.ui.copy') }}</Button>
            <Button v-if="packNames[selectedIssue.packId]" size="sm" variant="secondary" @click="openIssuePack">{{ t(selectedIssue.dependencyIssue ? 'customNodes.ui.dependencies' : 'customNodes.ui.viewPack') }}</Button>
            <Button size="sm" variant="primary" :disabled="actionKey !== null || loading"
              :loading="actionKey === 'validate:' + selectedIssue.packId" @click="recheckIssue">{{ t('customNodes.ui.refreshDiagnostics') }}</Button>
          </div>
        </template>
      </SideDrawer>
    </section>
    </template>
  </section>
</template>

<script setup lang='ts'>
import { revalidateWorkbenchList } from '@/shared/api/workbench-snapshot'
import PageLoading from '@/shared/ui/feedback/PageLoading.vue'
import { formatSystemDateTime } from '@/shared/formatters/date-time'
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, shallowRef, watch } from 'vue'
import { Check, CircleCheck, Copy, Download, ListFilter, Power, PowerOff, RefreshCw, RotateCcw, Upload } from '@lucide/vue'
import { useI18n } from 'vue-i18n'

import type { SupportedLocale } from '@/platform/i18n'
import { getWorkflowNodeCatalog } from '@/workflows/workflow-editor/services/node-catalog.service'
import {
  resolveNodeDefinitionDescription,
  resolveNodeDefinitionDisplayName,
} from '@/workflows/workflow-editor/node-definition-localization'
import {
  getNodePackStatus,
  getNodePackVersions,
  getNodePackZip,
  validateNodePack,
  type NodePackChange,
  type NodePackStatusItem,
  type NodePackStatusLog,
  type NodePackStatusResponse,
  type NodePackVersion,
} from '../services/node-pack-status.service'
import type {
  NodeDefinition,
  WorkflowNodeCatalogResponse,
  WorkflowNodePackManifest,
} from '@/workflows/workflow-editor/types'
import Button from '@/shared/ui/components/Button.vue'
import SearchField from '@/shared/ui/components/SearchField.vue'
import ButtonLink from '@/shared/ui/components/ButtonLink.vue'
import SelectField from '@/shared/ui/components/Select.vue'
import StatusBadge from '@/shared/ui/data-display/StatusBadge.vue'
import EmptyState from '@/shared/ui/feedback/EmptyState.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import InlineMessage from '@/shared/ui/feedback/InlineMessage.vue'
import TabList from '@/shared/ui/navigation/TabList.vue'
import { useSessionStore } from '@/app/stores/session.store'
import { useFeedbackStore } from '@/app/stores/feedback.store'
import { ApiError } from '@/shared/api/error'
import SideDrawer from '@/shared/ui/components/SideDrawer.vue'
import PaginationControls from '@/shared/ui/components/PaginationControls.vue'
import NodeCatalogDetail from './NodeCatalogDetail.vue'
import NodePackChangeDrawer from './NodePackChangeDrawer.vue'
import NodePackProblemFacts from './NodePackProblemFacts.vue'
import NodePackRecords from './NodePackRecords.vue'
import NodePackRowMenu from './NodePackRowMenu.vue'

type SelectValue = string | number | boolean | null
type CatalogTabId = 'nodes' | 'packs' | 'diagnostics'
type BadgeTone = 'neutral' | 'success' | 'warning' | 'danger' | 'info'

interface NodePackOption {
  id: string
  displayName: string
}

interface NodePackDetailItem {
  key: string
  label: string
  value: string
}

interface NodePackDependency {
  key: string
  nodePackId: string
  versionRange: string
  version: string | null
  checked: boolean
  installed: boolean
  enabled: boolean
  satisfied: boolean
}

interface NodePackStatusRow {
  id: string
  displayName: string
  description: string
  version: string
  category: string
  statusTone: BadgeTone
  statusLabel: string
  state: string
  enabled: boolean
  nodeCount: number
  capabilities: string[]
  sourceDir: string
  manifestPath: string
  catalogPath: string
  loadedAt: string
  manifest: WorkflowNodePackManifest | null
  dependencies: NodePackDependency[]
}

interface CatalogTabItem {
  id: CatalogTabId
  label: string
  count?: number
}

interface DiagnosticIssue {
  id: string
  packId: string
  level: string
  severity: string
  tone: BadgeTone
  title: string
  details: Record<string, unknown>
  observedAt: string
  dependencyIssue: boolean
}

const { t, locale } = useI18n()
const currentLocale = computed(() => (typeof locale.value === 'string' ? locale.value : 'en-US') as SupportedLocale)
const packTab = ref('overview')
const packFilter = ref('all')
const issueFilter = ref('all')
const selectedIssue = ref<DiagnosticIssue | null>(null)
const copyStatus = ref('')
const packDetailError = ref('')
const versionLoading = ref(false)
let versionGeneration = 0
const overviewKeys = ['version', 'enabled', 'node-count', 'python', 'api', 'timeout']
// 目录响应整体替换，避免为全部节点及参数 schema 建立深层响应式代理。
const catalog = shallowRef<WorkflowNodeCatalogResponse | null>(null)
const nodePackStatus = shallowRef<NodePackStatusResponse | null>(null)
const loading = ref(false)
const actionKey = ref<string | null>(null)
const errorMessage = ref<string | null>(null)
const validation = ref<{ packId: string; origin: 'packs' | 'diagnostics'; tone: 'success' | 'warning' | 'danger'; title: string; message: string } | null>(null)
const session = useSessionStore()
const canRead = computed(() => session.hasScopes(['workflows:read']))
const canWrite = computed(() => session.hasScopes(['workflows:write']))
const denied = ref(false)
const search = reactive({ nodes: '', packs: '', diagnostics: '' })
const keyword = computed({ get: () => search[activeTab.value], set: (value) => { search[activeTab.value] = value } })
const offsets = reactive({ nodes: 0, packs: 0, diagnostics: 0 })
const limits = reactive({ nodes: 20, packs: 20, diagnostics: 20 })
const pageSection = ref<HTMLElement | null>(null)
const tabScroll = { nodes: 0, packs: 0, diagnostics: 0 }
const stale = reactive({ nodes: false, packs: false })
const checked = reactive({ nodes: '', packs: '' })
const diagnosticsCheckedAt = computed(() => nodePackStatus.value?.generated_at || checked.packs)
let readGeneration = 0
const readKey = computed(() => activeTab.value === 'nodes' ? 'nodes' : 'packs')
const ready = computed(() => readKey.value === 'nodes' ? !!catalog.value : !!nodePackStatus.value)
function scrollOwner(): Element | null {
  const table = pageSection.value?.querySelector('.custom-node-catalog__table, .node-pack-workbench__table, .node-diagnostics-workbench__table')
  if (table) return table
  let parent = pageSection.value?.parentElement
  while (parent && !/(auto|scroll)/.test(getComputedStyle(parent).overflowY)) parent = parent.parentElement
  return parent ?? document.scrollingElement
}
function setOffset(offset: number): void {
  offsets[activeTab.value] = offset
  scrollOwner()?.scrollTo?.({ top: 0 })
}
function setPageSize(limit: number): void {
  limits[activeTab.value] = limit
  setOffset(0)
}
function categoryLabel(category: string): string {
  return catalog.value?.palette_groups.find((group) => group.category === category)?.display_name
    || category.split('.').filter(Boolean).map((part) => part.replaceAll('-', ' ')).join(' / ') || '—'
}
const runtimeKindFilter = ref('all')
const sourceFilter = ref('all')
const advancedDetails = ref<HTMLDetailsElement | null>(null)
const draftFilters = reactive({ pack: 'all', port: 'all', capability: 'all', runtime: 'all' })
function selectValue(value: SelectValue): string { return typeof value === 'string' ? value : 'all' }
function resetFilterDraft(): void {
  if (advancedDetails.value?.open) Object.assign(draftFilters, { pack: nodePackFilter.value, port: payloadFilter.value, capability: capabilityFilter.value, runtime: runtimeKindFilter.value })
}
function closeAdvanced(): void {
  if (advancedDetails.value) advancedDetails.value.open = false
}
function applyAdvanced(): void {
  nodePackFilter.value = draftFilters.pack
  payloadFilter.value = draftFilters.port
  capabilityFilter.value = draftFilters.capability
  runtimeKindFilter.value = draftFilters.runtime
  closeAdvanced()
}
const categoryFilter = ref('all')
const nodePackFilter = ref('all')
const payloadFilter = ref('all')
const capabilityFilter = ref('all')
const activeTab = ref<CatalogTabId>('nodes')
const selectedNode = ref<NodeDefinition | null>(null)
const selectedNodePackId = ref<string | null>(null)
const selectedNodePackVersions = ref<NodePackVersion[]>([])
const downloadRequest = shallowRef<{ packId: string; version: string; controller: AbortController } | null>(null)
const feedback = useFeedbackStore()
onBeforeUnmount(() => downloadRequest.value?.controller.abort())
type ChangeIntent = NodePackChange & { version?: string }
const changeIntent = ref<ChangeIntent | null>(null)
const changeDrawer = ref<InstanceType<typeof NodePackChangeDrawer> | null>(null)
const operationPending = ref(false)
const operationAvailable = ref(false)
const operationStorageKey = computed(() => session.currentUser?.principal_id ? 'amvision.node-pack-operation.' + session.currentUser.principal_id : '')
const packNames = computed(() => Object.fromEntries(nodePacks.value.map((pack) => [pack.id, pack.displayName])))
function beginChange(intent: ChangeIntent): void {
  if (!canWrite.value || operationPending.value) return
  changeIntent.value = intent
}
async function refreshAfterChange(): Promise<void> {
  await loadCatalog()
}
function showDiagnostics(): void {
  selectedNodePackId.value = null
  void selectTab('diagnostics')
}

const allNodes = computed(() => catalog.value?.node_definitions ?? [])
const runtimeKindOptions = computed(() => {
  const runtimeKinds = Array.from(new Set(allNodes.value.map((node) => node.runtime_kind).filter(Boolean))).sort((left, right) =>
    left.localeCompare(right),
  )
  return [{ label: t('customNodes.runtimeOptions.all'), value: 'all' }, ...runtimeKinds.map((kind) => ({ label: kind, value: kind }))]
})
const sourceOptions = computed(() => [
  { label: t('customNodes.filterOptions.all'), value: 'all' },
  { label: t('customNodes.sourceOptions.core'), value: 'core-node' },
  { label: t('customNodes.sourceOptions.custom'), value: 'custom-node' },
])
const categoryOptions = computed(() => [
  { label: t('customNodes.filterOptions.all'), value: 'all' },
  ...Array.from(new Set(allNodes.value.map((node) => node.category).filter(Boolean)))
    .sort((left, right) => left.localeCompare(right))
    .map((category) => ({ label: categoryLabel(category), value: category })),
])
const payloadTypes = computed(() => catalog.value?.payload_contracts ?? [])
const capabilityTags = computed(() =>
  Array.from(new Set(allNodes.value.flatMap((node) => node.capability_tags))).sort((left, right) => left.localeCompare(right)),
)
const nodePacks = computed<NodePackOption[]>(() => {
  const packMap = new Map<string, NodePackOption>()
  for (const manifest of catalog.value?.node_pack_manifests ?? []) {
    const packId = readStringField(manifest, 'node_pack_id', 'pack_id', 'id', 'name')
    if (!packId) continue
    packMap.set(packId, {
      id: packId,
      displayName: readStringField(manifest, 'display_name', 'displayName', 'name') ?? packId,
    })
  }

  for (const item of nodePackStatus.value?.items ?? []) {
    packMap.set(item.node_pack_id, {
      id: item.node_pack_id,
      displayName: item.display_name || item.node_pack_id,
    })
  }

  for (const packId of allNodes.value
    .map((node) => node.node_pack_id)
    .filter((value): value is string => typeof value === 'string' && value.length > 0)
  ) {
    if (!packMap.has(packId)) {
      packMap.set(packId, { id: packId, displayName: packId })
    }
  }
  return Array.from(packMap.values()).sort((left, right) => left.displayName.localeCompare(right.displayName))
})
const nodePackOptions = computed(() => [
  { label: t('customNodes.filterOptions.all'), value: 'all' },
  ...nodePacks.value.map((pack) => ({ label: pack.displayName, value: pack.id })),
])
const payloadOptions = computed(() => [
  { label: t('customNodes.filterOptions.all'), value: 'all' },
  ...payloadTypes.value.map((payload) => ({ label: payload.display_name || payload.payload_type_id, value: payload.payload_type_id })),
])
const capabilityOptions = computed(() => [
  { label: t('customNodes.filterOptions.all'), value: 'all' },
  ...capabilityTags.value.map((tag) => ({ label: tag, value: tag })),
])
const activeFilterCount = computed(
  () =>
    [nodePackFilter, payloadFilter, capabilityFilter, runtimeKindFilter].filter(
      (filter) => filter.value !== 'all',
    ).length,
)
const appliedFilters = computed(() => [
  { value: nodePackFilter, options: nodePackOptions.value },
  { value: payloadFilter, options: payloadOptions.value },
  { value: capabilityFilter, options: capabilityOptions.value },
  { value: runtimeKindFilter, options: runtimeKindOptions.value },
].filter(({ value }) => value.value !== 'all').map(({ value, options }) => ({
  label: options.find((option) => option.value === value.value)?.label ?? value.value,
  clear: () => { value.value = 'all' },
})))
const nodePackRows = computed<NodePackStatusRow[]>(() =>
  nodePacks.value.map((pack) => buildNodePackStatusRow(pack)).sort((left, right) => left.displayName.localeCompare(right.displayName)),
)
const diagnosticIssues = computed<DiagnosticIssue[]>(() => buildDiagnosticIssues())
const packDetailTabs = computed(() => ['overview', 'versions', 'dependencies', 'records'].map((id) => ({ id, label: t('customNodes.ui.' + id) })))
const packStateOptions = computed(() => [
  { value: 'all', label: t('customNodes.filterOptions.all') },
  ...['loaded', 'disabled', 'failed'].map((value) => ({ value, label: t('customNodes.status.' + value) })),
])
const severityOptions = computed(() => [
  { value: 'all', label: t('customNodes.filterOptions.all') },
  ...['error', 'warning'].map((value) => ({ value, label: t('customNodes.ui.' + value) })),
])
const filteredPacks = computed(() => nodePackRows.value.filter((pack) =>
  (packFilter.value === 'all' || pack.state === packFilter.value) &&
  [pack.displayName, pack.id, pack.description].join(' ').toLowerCase().includes(search.packs.trim().toLowerCase()),
))
const filteredIssues = computed(() => diagnosticIssues.value.filter((issue) =>
  (issueFilter.value === 'all' || issue.severity === issueFilter.value) &&
  [issue.title, issue.packId, packNames.value[issue.packId]].join(' ').toLowerCase().includes(search.diagnostics.trim().toLowerCase()),
))
const pagePacks = computed(() => filteredPacks.value.slice(offsets.packs, offsets.packs + limits.packs))
const pageIssues = computed(() => filteredIssues.value.slice(offsets.diagnostics, offsets.diagnostics + limits.diagnostics))
watch([() => search.packs, packFilter], () => { offsets.packs = 0 })
watch([() => search.diagnostics, issueFilter], () => { offsets.diagnostics = 0 })
watch([filteredPacks, filteredIssues], ([packs, issues]) => {
  offsets.packs = Math.min(offsets.packs, Math.floor(Math.max(0, packs.length - 1) / limits.packs) * limits.packs)
  offsets.diagnostics = Math.min(offsets.diagnostics, Math.floor(Math.max(0, issues.length - 1) / limits.diagnostics) * limits.diagnostics)
})
const reverseDependencies = computed(() => nodePackRows.value.flatMap((pack) =>
  pack.dependencies.filter((dependency) => dependency.nodePackId === selectedNodePackId.value)
    .map((dependency) => ({ key: pack.id + ':' + dependency.key, pack, range: dependency.versionRange })),
))
const issueDependencies = computed(() => {
  const issue = selectedIssue.value
  return issue?.dependencyIssue ? nodePackRows.value.find((pack) => pack.id === issue.packId)?.dependencies.filter((dependency) => !dependency.satisfied) ?? [] : []
})
async function copyIssue(): Promise<void> {
  if (!selectedIssue.value) return
  await copyText([selectedIssue.value.title, formatJson(selectedIssue.value.details)].join('\n'))
}
async function copyText(value: string): Promise<void> {
  try {
    await navigator.clipboard.writeText(value)
    copyStatus.value = t('customNodes.ui.copied')
  } catch { copyStatus.value = t('customNodes.ui.copyFailed') }
}
const tabs = computed<CatalogTabItem[]>(() => [
  { id: 'nodes', label: t('customNodes.tabs.nodes'), count: catalog.value ? allNodes.value.length : undefined },
  { id: 'packs', label: t('customNodes.tabs.packs'), count: nodePackStatus.value ? nodePackRows.value.length : undefined },
  { id: 'diagnostics', label: t('customNodes.tabs.diagnostics'), count: nodePackStatus.value ? diagnosticIssues.value.length : undefined },
])

// 搜索时才构建索引；目录刷新或语言切换自动失效，输入字符不重复解析节点元数据。
const nodeSearchText = computed(() => new Map(allNodes.value.map((node) => [node.node_type_id, [
  node.node_type_id,
  readNodeDisplayName(node),
  categoryLabel(node.category),
  node.category,
  readNodeDescription(node),
  node.node_pack_id ?? '',
  node.node_pack_version ?? '',
  ...node.capability_tags,
  ...node.input_ports.map((port) => port.payload_type_id),
  ...node.output_ports.map((port) => port.payload_type_id),
].join(' ').toLowerCase()])))

const filteredNodes = computed(() => {
  const normalizedKeyword = search.nodes.trim().toLowerCase()
  return allNodes.value.filter((node) => {
    if (runtimeKindFilter.value !== 'all' && node.runtime_kind !== runtimeKindFilter.value) return false
    if (sourceFilter.value !== 'all' && node.implementation_kind !== sourceFilter.value) return false
    if (categoryFilter.value !== 'all' && node.category !== categoryFilter.value) return false
    if (nodePackFilter.value !== 'all' && node.node_pack_id !== nodePackFilter.value) return false
    if (
      payloadFilter.value !== 'all' &&
      ![...node.input_ports, ...node.output_ports].some((port) => port.payload_type_id === payloadFilter.value)
    )
      return false
    if (capabilityFilter.value !== 'all' && !node.capability_tags.includes(capabilityFilter.value)) return false
    if (!normalizedKeyword) return true
    return nodeSearchText.value.get(node.node_type_id)?.includes(normalizedKeyword) ?? false
  })
})

const pageNodes = computed(() => filteredNodes.value.slice(offsets.nodes, offsets.nodes + limits.nodes))
watch([() => search.nodes, sourceFilter, categoryFilter, nodePackFilter, payloadFilter, capabilityFilter, runtimeKindFilter], () => { offsets.nodes = 0 })
watch(filteredNodes, (nodes) => {
  const limit = limits.nodes
  offsets.nodes = Math.min(offsets.nodes, Math.floor(Math.max(0, nodes.length - 1) / limit) * limit)
})
const selectedNodePackRow = computed(() => {
  if (!selectedNodePackId.value) return null
  return nodePackRows.value.find((pack) => pack.id === selectedNodePackId.value) ?? null
})
const selectedNodePackDependencies = computed(() => selectedNodePackRow.value?.dependencies ?? [])
const versionRows = computed(() => {
  const pack = selectedNodePackRow.value
  if (!pack) return []
  const versions = selectedNodePackVersions.value.map((entry) => ({
    ...entry,
    active: pack.version !== '-' ? entry.version === pack.version : entry.active,
    download_available: entry.download_available || (entry.version === pack.version && canDownloadCurrent(pack)),
  }))
  if (pack.version !== '-' && !versions.some((entry) => entry.version === pack.version)) {
    versions.unshift({
      node_pack_id: pack.id, version: pack.version, content_sha256: '', directory_name: '',
      installed_at: '', installed_by: '', source_file_name: null, active: true,
      download_available: canDownloadCurrent(pack),
    })
  }
  return versions.sort((left, right) => Number(right.active) - Number(left.active))
})
const selectedNodePackDetails = computed<NodePackDetailItem[]>(() => {
  const row = selectedNodePackRow.value
  if (!row) return []
  return [
    { key: 'id', label: t('customNodes.fields.nodePackId'), value: row.id },
    { key: 'version', label: t('customNodes.fields.version'), value: row.version },
    { key: 'category', label: t('customNodes.fields.category'), value: row.category },
    { key: 'enabled', label: t('customNodes.ui.enabledState'), value: row.state === 'unknown' ? '—' : t(row.enabled ? 'customNodes.ui.enabled' : 'customNodes.status.disabled') },
    { key: 'node-count', label: t('customNodes.fields.nodeCount'), value: String(row.nodeCount) },
    { key: 'python', label: 'Python', value: compatibilityRange(row.manifest?.compatibility, 'runtime') },
    { key: 'api', label: 'API', value: compatibilityRange(row.manifest?.compatibility, 'api') },
    { key: 'timeout', label: t('customNodes.ui.timeout'), value: formatTimeout(row.manifest?.timeout) },
    { key: 'source-dir', label: t('customNodes.fields.sourceDir'), value: row.sourceDir },
    { key: 'manifest-path', label: t('customNodes.fields.manifestPath'), value: row.manifestPath },
    { key: 'loaded-at', label: t('customNodes.fields.loadedAt'), value: row.loadedAt },
    { key: 'entrypoints', label: t('customNodes.fields.entrypoints'), value: row.manifest ? formatListValue(readManifestValue(row.manifest, 'entrypoints')) : '-' },
    { key: 'catalog-path', label: t('customNodes.fields.catalogPath'), value: row.catalogPath },
  ]
})

onMounted(() => { if (canRead.value) void loadCatalog() })
watch(canRead, (allowed) => {
  if (allowed) { denied.value = false; void loadCatalog() }
  else clearReadAccess()
})
function clearReadAccess(): void {
  readGeneration++
  loading.value = false
  catalog.value = null
  nodePackStatus.value = null
  selectedNode.value = null
  selectedNodePackId.value = null
  selectedIssue.value = null
  changeIntent.value = null
  operationPending.value = false
  operationAvailable.value = false
  validation.value = null
  downloadRequest.value?.controller.abort()
}

watch(filteredNodes, (nodes) => {
  if (selectedNode.value && !nodes.some((node) => node.node_type_id === selectedNode.value?.node_type_id)) {
    selectedNode.value = null
  }
})

watch(runtimeKindOptions, (options) => {
  if (!options.some((option) => option.value === runtimeKindFilter.value)) {
    runtimeKindFilter.value = 'all'
  }
})

watch(nodePackRows, (rows) => {
  if (selectedNodePackId.value && !rows.some((pack) => pack.id === selectedNodePackId.value)) {
    selectedNodePackId.value = null
  }
})

watch(selectedNodePackId, () => {
  versionGeneration++
  packDetailError.value = ''
  versionLoading.value = false
  copyStatus.value = ''
  selectedNodePackVersions.value = []
})
watch([selectedNodePackId, packTab, () => checked.packs], ([packId, tab]) => {
  if (packId && tab === 'versions') void loadSelectedNodePackLifecycle(packId)
})
watch(diagnosticIssues, (issues) => {
  if (selectedIssue.value) selectedIssue.value = issues.find((issue) => issue.id === selectedIssue.value?.id) ?? null
})

async function loadCatalog(): Promise<void> {
  if (!canRead.value) return
  const generation = ++readGeneration
  denied.value = false
  loading.value = true
  errorMessage.value = null
  async function read<T>(key: 'nodes' | 'packs', request: () => Promise<T>, save: (value: T) => void): Promise<void> {
    try {
      const result = await revalidateWorkbenchList(['node-catalog', key], request, save, () => generation === readGeneration && canRead.value, undefined, { share: true })
      if (generation !== readGeneration || !canRead.value) return
      save(result)
      checked[key] = new Date().toISOString()
      stale[key] = false
    } catch (error) {
      if (generation !== readGeneration) return
      if (error instanceof ApiError && [401, 403].includes(error.status)) {
        denied.value = true
        clearReadAccess()
      } else stale[key] = true
    }
  }
  await Promise.all([
    read('nodes', () => getWorkflowNodeCatalog({ resolveParameterUi: false }), (value) => { catalog.value = value }),
    read('packs', getNodePackStatus, (value) => { nodePackStatus.value = value }),
  ])
  if (generation === readGeneration) loading.value = false
}

async function validateSelectedNodePack(packId: string, origin: 'packs' | 'diagnostics' = 'packs'): Promise<void> {
  if (actionKey.value || !canRead.value) return
  actionKey.value = 'validate:' + packId
  validation.value = null
  errorMessage.value = null
  try {
    const response = await validateNodePack(packId)
    if (!canRead.value || denied.value) return
    const item = response.items.find((entry) => entry.node_pack_id === packId)
    if (!item) throw new Error(t('customNodes.messages.actionFailed'))
    const issue = item.issues.find((entry) => entry.severity === 'error') ?? item.issues[0]
    const failed = item.state === 'failed' || issue?.severity === 'error'
    await loadCatalog()
    if (!canRead.value || denied.value) return
    validation.value = {
      packId, origin,
      tone: failed ? 'danger' : issue ? 'warning' : 'success',
      title: t(failed ? 'customNodes.ui.validationFailed' : issue ? 'customNodes.ui.validationIssues' : 'customNodes.ui.validationPassed'),
      message: issue?.message ?? (origin === 'diagnostics' ? item.display_name : ''),
    }
  } catch (error) {
    if (error instanceof ApiError && [401, 403].includes(error.status)) {
      denied.value = true
      clearReadAccess()
    } else if (canRead.value) {
      errorMessage.value = error instanceof Error ? error.message : t('customNodes.messages.actionFailed')
    }
  } finally {
    actionKey.value = null
  }
}

async function recheckIssue(): Promise<void> {
  const packId = selectedIssue.value?.packId
  if (packId && packNames.value[packId]) await validateSelectedNodePack(packId, 'diagnostics')
  else await loadCatalog()
}

function selectNode(node: NodeDefinition): void {
  copyStatus.value = ''
  selectedNode.value = node
}

async function loadSelectedNodePackLifecycle(packId: string): Promise<void> {
  const generation = ++versionGeneration
  packDetailError.value = ''
  versionLoading.value = true
  try {
    const versions = await getNodePackVersions(packId)
    if (generation === versionGeneration) selectedNodePackVersions.value = versions
  } catch (error) {
    if (generation === versionGeneration) packDetailError.value = error instanceof Error ? error.message : t('customNodes.messages.lifecycleLoadFailed')
  } finally {
    if (generation === versionGeneration) versionLoading.value = false
  }
}

function closeNodeDetails(): void {
  selectedNode.value = null
}

async function selectTab(tabId: string): Promise<void> {
  if (tabId !== 'nodes' && tabId !== 'packs' && tabId !== 'diagnostics') return
  tabScroll[activeTab.value] = scrollOwner()?.scrollTop ?? 0
  activeTab.value = tabId
  await nextTick()
  scrollOwner()?.scrollTo?.({ top: tabScroll[tabId] })
}

async function openRelatedPack(packId: string): Promise<void> {
  selectedNode.value = null
  selectedIssue.value = null
  await selectTab('packs')
  if (!packNames.value[packId]) await loadCatalog()
  selectNodePack(packId)
}

async function openIssuePack(): Promise<void> {
  const issue = selectedIssue.value
  if (!issue) return
  await openRelatedPack(issue.packId)
  if (issue.dependencyIssue) {
    await nextTick()
    packTab.value = 'dependencies'
  }
}

function selectNodePack(packId: string, tab = 'overview'): void {
  validation.value = null
  packTab.value = tab
  selectedNodePackId.value = packId
}

async function browsePackNodes(packId: string): Promise<void> {
  selectedNodePackId.value = null
  resetNodeSearch()
  nodePackFilter.value = packId
  offsets.nodes = 0
  await selectTab('nodes')
  scrollOwner()?.scrollTo?.({ top: 0 })
}

function handlePackMenu(pack: NodePackStatusRow, action: 'nodes' | 'versions' | 'validate' | 'enable' | 'disable' | 'download'): void {
  if (action === 'nodes') void browsePackNodes(pack.id)
  else if (action === 'versions') selectNodePack(pack.id, 'versions')
  else if (action === 'download') void downloadVersion(pack.id, pack.version)
  else if (action === 'validate') {
    selectNodePack(pack.id)
    void validateSelectedNodePack(pack.id)
  } else beginChange({ action, node_pack_id: pack.id, version: pack.version })
}

function canDownloadCurrent(pack: NodePackStatusRow): boolean {
  return pack.version !== '-' && pack.state !== 'unknown' && pack.manifest !== null
}

async function downloadVersion(packId: string, version: string): Promise<void> {
  if (!canWrite.value || downloadRequest.value) return
  const controller = new AbortController()
  downloadRequest.value = { packId, version, controller }
  const notice = feedback.info(t('customNodes.ui.preparingZip'))
  errorMessage.value = null
  try {
    const blob = await getNodePackZip(packId, version, controller.signal)
    if (controller.signal.aborted || !canWrite.value) return
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = `${packId}-${version}`.replace(/[^a-zA-Z0-9._+\-]/g, '_') + '.zip'
    link.click()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  } catch (error) {
    if (!controller.signal.aborted) errorMessage.value = error instanceof Error ? error.message : t('customNodes.ui.downloadFailed')
  } finally {
    feedback.dismiss(notice)
    downloadRequest.value = null
  }
}

function setSourceFilter(value: SelectValue): void {
  sourceFilter.value = typeof value === 'string' ? value : 'all'
}

function setCategoryFilter(value: SelectValue): void {
  categoryFilter.value = typeof value === 'string' ? value : 'all'
}




function clearNodeFilters(): void {
  nodePackFilter.value = 'all'
  payloadFilter.value = 'all'
  capabilityFilter.value = 'all'
  runtimeKindFilter.value = 'all'
}
function resetNodeSearch(): void {
  search.nodes = ''
  sourceFilter.value = 'all'
  categoryFilter.value = 'all'
  clearNodeFilters()
}

function readNodeSource(node: NodeDefinition): string {
  if (node.node_pack_id) return nodePacks.value.find((pack) => pack.id === node.node_pack_id)?.displayName ?? node.node_pack_id
  return node.implementation_kind === 'custom-node' ? t('customNodes.sourceOptions.custom') : t('customNodes.sourceOptions.core')
}

function countByPack(packId: string): number {
  return allNodes.value.filter((node) => node.node_pack_id === packId).length
}

function buildNodePackStatusRow(pack: NodePackOption): NodePackStatusRow {
  const statusItem = findNodePackStatus(pack.id)
  const manifest = statusItem?.manifest ?? findNodePackManifest(pack.id)
  const nodeCount = statusItem?.node_count ?? countByPack(pack.id)
  const dependencies = statusItem ? readStatusDependencies(statusItem) : manifest ? readManifestDependencies(manifest) : []
  const statusTone = getNodePackStatusTone(statusItem)
  const statusLabel = getNodePackStatusLabel(statusItem)
  return {
    id: pack.id,
    displayName: statusItem?.display_name || pack.displayName,
    description: manifest ? readManifestText(manifest, 'description') : '-',
    version: statusItem?.version ?? (manifest ? readManifestText(manifest, 'version') : '-'),
    category: manifest ? readManifestText(manifest, 'category') : '-',
    statusTone,
    statusLabel,
    state: statusItem?.state ?? 'unknown',
    enabled: statusItem?.enabled ?? (manifest ? readManifestValue(manifest, 'enabledByDefault', 'enabled_by_default') === true : false),
    nodeCount,
    capabilities: statusItem?.capabilities ?? readStrings(manifest?.capabilities),
    sourceDir: statusItem?.source_dir ?? '-',
    manifestPath: statusItem?.manifest_path ?? '-',
    catalogPath: statusItem?.custom_node_catalog_path ?? (manifest ? readManifestText(manifest, 'customNodeCatalogPath', 'custom_node_catalog_path') : '-'),
    loadedAt: statusItem?.loaded_at ?? '-',
    manifest,
    dependencies,
  }
}

function buildDiagnosticIssues(): DiagnosticIssue[] {
  const issues: DiagnosticIssue[] = []
  const snapshot = nodePackStatus.value
  const packLogs = new Set(snapshot?.items.flatMap((pack) => pack.logs.map(logKey)) ?? [])
  for (const pack of snapshot?.items ?? []) {
    for (const [index, issue] of pack.issues.entries()) {
      issues.push({
        id: pack.source_dir + ':' + issue.code + ':' + index,
        packId: pack.node_pack_id,
        severity: issue.severity,
        level: issue.severity === "error" ? t("customNodes.ui.error") : t("customNodes.ui.warning"),
        tone: issue.severity === 'error' ? 'danger' : issue.severity === 'warning' ? 'warning' : 'neutral',
        title: issue.message,
        details: { ...issue.details, source_dir: pack.source_dir },
        observedAt: pack.logs.find((log) => log.details.code === issue.code && log.message === issue.message)?.created_at ?? snapshot?.generated_at ?? '',
        dependencyIssue: issue.code === 'dependency_unsatisfied',
      })
    }
  }
  for (const [index, log] of (snapshot?.logs ?? []).entries()) {
    if (!['warning', 'error'].includes(log.level) || packLogs.has(logKey(log))) continue
    issues.push({
      id: 'loader:' + index, packId: typeof log.details.node_pack_id === 'string' ? log.details.node_pack_id : '',
      severity: log.level, level: t('customNodes.ui.' + log.level), tone: log.level === 'error' ? 'danger' : 'warning',
      title: log.message, details: log.details,
      observedAt: log.created_at, dependencyIssue: false,
    })
  }
  return issues
}

function logKey(log: NodePackStatusLog): string {
  return JSON.stringify([log.level, log.created_at, log.message, log.details])
}

function findNodePackStatus(packId: string): NodePackStatusItem | null {
  return nodePackStatus.value?.items.find((item) => item.node_pack_id === packId) ?? null
}

function readStatusDependencies(statusItem: NodePackStatusItem): NodePackDependency[] {
  return statusItem.dependencies.map((dependency, index) => ({
    key: `${dependency.node_pack_id}:${index}`,
    nodePackId: dependency.node_pack_id,
    versionRange: dependency.version_range ?? '-',
    version: dependency.version,
    checked: true,
    installed: dependency.installed,
    enabled: dependency.enabled,
    satisfied: dependency.satisfied,
  }))
}
function dependencyLabel(dependency: NodePackDependency): string {
  if (dependency.satisfied) return t('customNodes.status.available')
  const key = !dependency.checked ? 'dependencyUnchecked' : !dependency.installed ? 'missingDependency'
    : !dependency.enabled ? 'dependencyDisabled' : 'dependencyUnavailable'
  return t('customNodes.ui.' + key)
}

function getNodePackStatusTone(statusItem: NodePackStatusItem | null): BadgeTone {
  if (!statusItem) return 'warning'
  if (statusItem.state === 'failed') return 'danger'
  if (statusItem.issues.some((issue) => issue.severity === 'error')) return 'danger'
  if (statusItem.state === 'disabled') return 'neutral'
  if (statusItem.issues.some((issue) => issue.severity === 'warning')) return 'warning'
  return 'success'
}

function getNodePackStatusLabel(statusItem: NodePackStatusItem | null): string {
  if (statusItem?.state === 'failed') return t('customNodes.status.failed')
  if (statusItem?.state === 'disabled') return t('customNodes.status.disabled')
  if (statusItem?.state === 'loaded') return t('customNodes.status.loaded')
  return t('customNodes.ui.unknown')
}

function formatJson(value: unknown): string {
  return JSON.stringify(value ?? {}, null, 2)
}

function formatTimestamp(value: string): string {
  return formatSystemDateTime(value)
}

function shortHash(value: string): string {
  return value.length > 16 ? `${value.slice(0, 16)}…` : value || '-'
}

function readNodeDisplayName(node: NodeDefinition): string {
  return resolveNodeDefinitionDisplayName(node, currentLocale.value)
}

function readNodeDescription(node: NodeDefinition): string {
  return resolveNodeDefinitionDescription(node, currentLocale.value)
}

function readStringField(source: WorkflowNodePackManifest, ...fieldNames: string[]): string | null {
  for (const fieldName of fieldNames) {
    const value = source[fieldName]
    if (typeof value === 'string' && value.length > 0) return value
  }
  return null
}

function findNodePackManifest(packId: string): WorkflowNodePackManifest | null {
  return (
    (catalog.value?.node_pack_manifests ?? []).find((manifest) => readStringField(manifest, 'node_pack_id', 'pack_id', 'id', 'name') === packId) ??
    null
  )
}

function readManifestValue(source: WorkflowNodePackManifest, ...fieldNames: string[]): unknown {
  for (const fieldName of fieldNames) {
    const value = source[fieldName]
    if (value !== undefined && value !== null && value !== '') return value
  }
  return null
}

function readManifestDependencies(source: WorkflowNodePackManifest): NodePackDependency[] {
  const dependencies = readManifestValue(source, 'dependencies')
  if (!Array.isArray(dependencies)) return []
  return dependencies
    .map((item, index) => {
      if (typeof item === 'string') {
        return buildDependency(item, '-', index)
      }
      if (typeof item === 'object' && item !== null) {
        const record = item as Record<string, unknown>
        const nodePackId = stringValue(record.nodePackId ?? record.node_pack_id ?? record.pack_id ?? record.id)
        if (nodePackId === '-') return null
        return buildDependency(nodePackId, stringValue(record.versionRange ?? record.version_range ?? record.version), index)
      }
      return null
    })
    .filter((item): item is NodePackDependency => item !== null)
}

function buildDependency(nodePackId: string, versionRange: string, index: number): NodePackDependency {
  const status = findNodePackStatus(nodePackId)
  return {
    key: `${nodePackId}:${index}`,
    nodePackId,
    versionRange,
    version: status?.version ?? null,
    checked: false,
    installed: status !== null,
    enabled: status?.enabled ?? false,
    satisfied: false,
  }
}

function readManifestText(source: WorkflowNodePackManifest, ...fieldNames: string[]): string {
  return stringValue(readManifestValue(source, ...fieldNames))
}

function stringValue(value: unknown): string {
  if (value === null || value === undefined || value === '') return '-'
  if (typeof value === 'string' || typeof value === 'number' || typeof value === 'boolean') return String(value)
  return formatListValue(value)
}

function formatTimeout(value: unknown): string {
  if (typeof value !== 'object' || value === null) return '—'
  const policy = value as { defaultSeconds?: unknown; maxSeconds?: unknown }
  if (typeof policy.defaultSeconds !== 'number') return '—'
  const result = policy.defaultSeconds + ' s'
  return typeof policy.maxSeconds === 'number' && policy.maxSeconds !== policy.defaultSeconds
    ? result + ' / ≤ ' + policy.maxSeconds + ' s'
    : result
}

function compatibilityRange(value: unknown, key: 'api' | 'runtime'): string {
  return value && typeof value === 'object' ? String((value as Record<string, unknown>)[key] ?? '—') : '—'
}
function readStrings(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string') : []
}

function formatListValue(value: unknown): string {
  if (value === null || value === undefined || value === '') return '-'
  if (Array.isArray(value)) {
    if (value.length === 0) return '-'
    if (value.every((item) => typeof item === 'string')) return value.join(', ')
    return JSON.stringify(value)
  }
  if (typeof value === 'object') {
    if (Object.keys(value).length === 0) return '-'
    return JSON.stringify(value)
  }
  return String(value)
}
</script>

<style scoped>
.custom-node-catalog__navigation {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
}
.custom-node-catalog__navigation :deep(.local-tabs) { align-self: stretch; }
.custom-node-catalog__nav-actions, .catalog-toolbar, .catalog-toolbar__actions, .catalog-toolbar__filter, .node-pack-actions, .catalog-applied-filters {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}
.catalog-toolbar { justify-content: space-between; margin-bottom: 14px; }
.catalog-applied-filters { margin-bottom: 10px; }
.catalog-toolbar__search { flex: 1 1 240px; max-width: 330px; }
.catalog-toolbar__filter { flex-wrap: nowrap; gap: 8px; }
.catalog-toolbar__filter span { white-space: nowrap; color: var(--am-text-muted); }
.catalog-toolbar__filter :deep(button[role="combobox"]) { width: 108px; }
.catalog-filter-menu { position: relative; }
.catalog-filter-menu > summary { list-style: none; cursor: pointer; }
.catalog-filter-menu > summary::-webkit-details-marker { display: none; }
.catalog-filter-menu__panel {
  position: absolute;
  inset: calc(100% + 6px) 0 auto auto;
  z-index: 6;
  width: min(300px, 84vw);
  display: grid;
  gap: 12px;
  padding: 14px;
  background: var(--am-surface-raised);
  border: 1px solid var(--am-border);
  border-radius: 8px;
  box-shadow: var(--am-shadow-floating);
}
.catalog-filter-menu__panel { grid-template-columns: minmax(0, 1fr); }
.custom-node-catalog__table th:first-child, .node-pack-workbench__table th:first-child { width: 44%; }
.custom-node-catalog__table tbody tr { cursor: default; }
.custom-node-catalog__table table, .node-pack-workbench__table table, .node-diagnostics-workbench__table table {
  min-width: 0;
}
.node-diagnostics-workbench__table--empty .node-diagnostics-empty-row:hover {
  background: transparent;
}
.node-diagnostics-empty-row > td {
  height: clamp(180px, 48dvh, 480px);
  vertical-align: middle;
}
.node-diagnostics-empty {
  display: grid;
  justify-items: center;
  gap: 8px;
  text-align: center;
}
.node-diagnostics-empty__icon {
  display: grid;
  place-items: center;
  width: 52px;
  height: 52px;
  margin-bottom: 4px;
  border-radius: 50%;
  background: var(--am-success-surface);
  color: var(--am-success-icon);
}
.node-diagnostics-empty strong {
  color: var(--am-text-strong);
  font-size: 16px;
  font-weight: 600;
}
.node-diagnostics-empty small,
.node-diagnostics-workbench__table tfoot td {
  color: var(--am-text-muted);
  font-size: 13px;
}
.node-diagnostics-workbench__table tfoot td {
  border-top: 1px solid var(--am-border);
}
.catalog-description {
  display: block;
  color: var(--am-text-muted);
  max-width: min(420px, 36vw);
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}
.catalog-link {
  border: 0;
  padding: 4px 0;
  background: transparent;
  color: var(--am-brand-primary);
  font: inherit;
  font-weight: 600;
  cursor: pointer;
  white-space: nowrap;
}
.catalog-link:hover { opacity: .8; }
.node-pack-row-actions { display: flex; align-items: center; gap: 12px; }
.node-pack-actions { justify-content: space-between; }
.node-pack-actions:is(footer > *) { width: 100%; }
.node-pack-actions--end { justify-content: flex-end; }
.node-pack-heading, .node-issue__heading { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; margin-bottom: 10px; }
.node-pack-heading p { width: 100%; margin: 0; overflow-wrap: anywhere; }
.node-pack-validation { margin-block: 10px; }
.node-issue { display: grid; gap: 12px; }
.node-issue h3, .node-issue p { margin: 0; overflow-wrap: anywhere; }
.node-pack-facts { display: grid; gap: 0; margin: 0; }
.node-pack-facts > div { display: grid; grid-template-columns: minmax(100px, 0.65fr) minmax(0, 2fr); align-items: baseline; gap: 10px; padding: 8px 0; }
.node-pack-facts > div + div { border-top: 1px solid var(--am-border); }
.node-pack-facts dt { color: var(--am-text-muted); }
.node-pack-facts dd { margin: 0; overflow-wrap: anywhere; }
.node-pack-facts dd > button { margin-inline-start: 7px; padding-block: 0; }
.node-pack-capabilities { list-style: none; display: flex; flex-wrap: wrap; padding: 0; margin: 8px 0 2px; gap: 6px; }
.node-pack-capabilities li { padding: 3px 8px; border-radius: 4px; background: var(--am-surface-soft); color: var(--am-text-muted); }
.node-pack-dependencies table { width: 100%; min-width: 0; }
.node-pack-dependencies td, .node-pack-dependencies th { padding: 8px 10px; overflow-wrap: anywhere; }
.node-pack-dependencies td:first-child { max-width: 185px; }
.node-detail-panel__section { display: grid; gap: 10px; margin-top: 14px; overflow-wrap: anywhere; }
.node-detail-panel__section h3 { margin: 4px 0; }
.node-pack-versions table { width: 100%; min-width: 0; }
.node-pack-versions :is(td, th) { padding: 10px 12px; }
.node-pack-versions :is(td, th) + :is(td, th) { width: 46%; }
.node-pack-version-label, .node-pack-version-actions { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; }
.node-pack-version-actions { gap: 4px; }
.node-pack-version-meta { display: block; margin-top: 3px; color: var(--am-text-muted); font-size: 12px; overflow-wrap: anywhere; }
.node-catalog-inspector__runtime { border: 1px solid var(--am-border); border-radius: 8px; overflow-wrap: anywhere; }
.node-catalog-inspector__runtime summary {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 10px 12px;
  list-style: none;
  cursor: pointer;
}
.node-catalog-inspector__runtime summary::-webkit-details-marker { display: none; }
.node-catalog-inspector__runtime summary::after {
  content: '';
  flex: none;
  width: 7px;
  height: 7px;
  border-right: 1.5px solid var(--am-text-muted);
  border-bottom: 1.5px solid var(--am-text-muted);
  transform: translateY(-1px) rotate(45deg);
}
.node-catalog-inspector__runtime[open] > summary { background: var(--am-surface-soft); }
.node-catalog-inspector__runtime[open] > summary::after { transform: translateY(2px) rotate(225deg); }
.node-catalog-inspector__runtime summary:hover { background: var(--am-hover-surface); }
.node-catalog-inspector__runtime > :not(summary) { margin: 10px 12px; }
:global(.side-drawer.node-management-drawer) { width: min(620px, 100vw); }
:global(.side-drawer.node-management-drawer > .side-drawer__footer) { padding-block: 12px; }
@media (max-width: 720px) {
  .catalog-secondary { display: none; }
  .custom-node-catalog__navigation { flex-wrap: wrap; }
}
</style>
