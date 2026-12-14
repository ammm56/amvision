<template>
  <section class="settings-workspace">
    <aside class="settings-workspace__sidebar">
      <div class="settings-workspace__sidebar-title">{{ t('settingsDiagnostics.title') }}</div>
      <nav class="settings-workspace-nav" :aria-label="t('settingsDiagnostics.title')">
        <button
          type="button"
          class="settings-workspace-nav__item"
          v-if="canAccessPage(sessionStore.currentUser, 'settings-preferences')"
          :class="{ 'is-active': activeCategory === 'preferences' }"
          :aria-current="activeCategory === 'preferences' ? 'page' : undefined"
          @click="selectCategory('preferences')"
        >
          <Settings2 :size="16" />
          <span>{{ t('settingsDiagnostics.tabs.preferences') }}</span>
        </button>
        <button
          type="button"
          class="settings-workspace-nav__item"
          v-if="canAccessPage(sessionStore.currentUser, 'settings-startup')"
          :class="{ 'is-active': activeCategory === 'startup' }"
          :aria-current="activeCategory === 'startup' ? 'page' : undefined"
          @click="selectCategory('startup')"
        >
          <MonitorPlay :size="16" />
          <span>{{ t('settingsDiagnostics.tabs.startup') }}</span>
        </button>
        <button
          type="button"
          class="settings-workspace-nav__item"
          v-if="canAccessPage(sessionStore.currentUser, 'settings-services')"
          :class="{ 'is-active': activeCategory === 'services' }"
          :aria-current="activeCategory === 'services' ? 'page' : undefined"
          @click="selectCategory('services')"
        >
          <ServerCog :size="16" />
          <span>{{ t('settingsDiagnostics.tabs.services') }}</span>
        </button>

        <section v-if="canAccessPage(sessionStore.currentUser, 'settings-system')" class="settings-workspace-nav__group">
          <div class="settings-workspace-nav__group-title">
            <HardDrive :size="15" />
            <span>{{ t('settingsDiagnostics.tabs.system') }}</span>
          </div>
          <button
            v-for="section in sections"
            :key="section.id"
            type="button"
            class="settings-workspace-nav__item settings-workspace-nav__item--nested"
            :class="{ 'is-active': activeCategory === 'system' && activeSystemSection === section.id }"
            :aria-current="activeCategory === 'system' && activeSystemSection === section.id ? 'page' : undefined"
            @click="selectSystemSection(section.id)"
          >
            <component :is="section.icon" :size="16" />
            <span>{{ section.label }}</span>
          </button>
        </section>

        <section v-if="accessSections.length" class="settings-workspace-nav__group">
          <div class="settings-workspace-nav__group-title">
            <ShieldCheck :size="15" />
            <span>{{ t('settingsDiagnostics.tabs.security') }}</span>
          </div>
          <button
            v-for="section in accessSections"
            :key="section.id"
            type="button"
            class="settings-workspace-nav__item settings-workspace-nav__item--nested"
            :class="{ 'is-active': activeCategory === 'security' && activeAccessSection === section.id }"
            :aria-current="activeCategory === 'security' && activeAccessSection === section.id ? 'page' : undefined"
            @click="selectAccessSection(section.id)"
          >
            <component :is="section.icon" :size="16" />
            <span>{{ section.label }}</span>
          </button>
        </section>
      </nav>
    </aside>

    <div ref="settingsContent" class="settings-workspace__content">
      <PageHeader class="settings-mobile-header" :title="t('settingsDiagnostics.title')" />

      <div class="settings-mobile-navigation">
        <TabList
          class="settings-diagnostics__tabs"
          :model-value="activeCategory"
          :tabs="categoryTabs"
          :label="t('settingsDiagnostics.title')"
          @update:model-value="selectCategory"
        />
        <nav v-if="activeCategory === 'system'" class="settings-mobile-subnav" :aria-label="t('settingsDiagnostics.tabs.system')">
          <button
            v-for="section in sections"
            :key="section.id"
            type="button"
            :class="{ 'is-active': activeSystemSection === section.id }"
            @click="selectSystemSection(section.id)"
          >
            <component :is="section.icon" :size="16" />
            <span>{{ section.label }}</span>
          </button>
        </nav>
        <nav v-else-if="activeCategory === 'security'" class="settings-mobile-subnav" :aria-label="t('settingsDiagnostics.tabs.security')">
          <button
            v-for="section in accessSections"
            :key="section.id"
            type="button"
            :class="{ 'is-active': activeAccessSection === section.id }"
            @click="selectAccessSection(section.id)"
          >
            <component :is="section.icon" :size="16" />
            <span>{{ section.label }}</span>
          </button>
        </nav>
      </div>

      <section class="page-stack settings-page">
        <InlineError :message="preferenceError" />

    <section v-if="activeCategory === 'preferences'" class="settings-panel settings-preferences-panel">
      <header class="settings-panel__heading">
        <h2>{{ t('settingsDiagnostics.sections.preferences') }}</h2>
      </header>
      <div class="settings-preference-list">
        <div class="settings-preference-row">
          <div>
            <strong>{{ t('preferences.language') }}</strong>
          </div>
          <SelectField :aria-label="t('preferences.language')" :model-value="preferencesStore.locale" :options="localeOptions" @update:model-value="setLocale" />
        </div>
        <div class="settings-preference-row">
          <div>
            <strong>{{ t('preferences.theme') }}</strong>
          </div>
          <div class="settings-segmented-control" role="group" :aria-label="t('preferences.theme')">
            <button type="button" :aria-pressed="preferencesStore.theme === 'light'" :class="{ 'is-active': preferencesStore.theme === 'light' }" @click="setTheme('light')">
              <Sun :size="15" />
              {{ t('preferences.light') }}
            </button>
            <button type="button" :aria-pressed="preferencesStore.theme === 'dark'" :class="{ 'is-active': preferencesStore.theme === 'dark' }" @click="setTheme('dark')">
              <Moon :size="15" />
              {{ t('preferences.dark') }}
            </button>
          </div>
        </div>
      </div>
    </section>

    <SettingsStartupPagePanel v-else-if="activeCategory === 'startup'" ref="startupPanel" />

    <section v-else-if="activeCategory === 'services'" class="settings-category-panel">
      <section class="settings-panel settings-services-panel">
        <header class="settings-panel__heading">
          <h2>{{ t('settingsDiagnostics.tabs.services') }}</h2>
          <div class="settings-panel__actions">
            <small class="settings-panel__meta" v-if="diagnostics">{{ t(diagnosticsError ? 'settingsDiagnostics.plan.lastChecked' : 'settingsDiagnostics.plan.checked', { time: formatOptionalDate(diagnostics.generated_at) }) }}</small>
            <Button :loading="diagnosticsLoading || readinessLoading" @click="refreshServices"><RefreshCw :size="15" />{{ t('common.refresh') }}</Button>
          </div>
        </header>
        <div v-if="diagnosticsLoading && !diagnostics" class="settings-service-grid settings-services-overview" role="status" :aria-label="t('settingsDiagnostics.plan.loading')">
          <div v-for="i in 6" :key="i" class="settings-service-placeholder" />
        </div>
        <InlineMessage v-else-if="diagnosticsError" :tone="diagnostics ? 'warning' : 'danger'" :message="diagnostics ? t('settingsDiagnostics.plan.stale') : diagnosticsError" />
        <div v-if="diagnostics" class="settings-service-grid settings-services-overview">
          <article v-for="service in serviceRows" :key="service.name" class="settings-service-item">
            <strong>{{ service.label }}</strong>
            <StatusBadge :status="service.status" :label="service.statusLabel" :tone="service.status === 'configured' ? 'neutral' : undefined" :with-dot="service.status !== 'configured'" />
          </article>
        </div>
        <section class="settings-readiness" :aria-busy="readinessLoading" aria-labelledby="settings-readiness-title">
          <header class="settings-subheading">
            <div class="settings-subheading__title">
              <h3 id="settings-readiness-title">{{ t('settingsDiagnostics.plan.readiness') }}</h3>
              <StatusBadge v-if="readiness || readinessError" :tone="readinessTone" :label="readinessLabel" with-dot />
            </div>
            <small v-if="readiness?.checked_at" class="settings-panel__meta">{{ t(readinessError ? 'settingsDiagnostics.plan.lastChecked' : 'settingsDiagnostics.plan.checked', { time: formatOptionalDate(readiness.checked_at) }) }}</small>
          </header>
          <InlineMessage v-if="readinessError" tone="warning" :message="readiness ? t('settingsDiagnostics.plan.stale') : readinessError" />
          <dl v-if="readiness?.summary" class="settings-readiness__counts">
            <div v-for="kind in readinessKinds" :key="kind">
              <dt>{{ t('settingsDiagnostics.plan.' + kind) }}</dt>
              <dd>{{ formatCount(readiness.summary[kind]) }}</dd>
            </div>
          </dl>
          <small v-if="readinessLoading && !readiness" class="settings-panel__meta" role="status">{{ t('settingsDiagnostics.plan.loading') }}</small>
          <ul v-if="readiness?.blockers.length" class="settings-readiness__blockers">
            <li v-for="blocker in readiness.blockers" :key="blocker.kind + ':' + blocker.code"><Info :size="14" aria-hidden="true" />{{ readinessBlocker(blocker.kind, blocker.code) }}</li>
          </ul>
        </section>
        <section v-if="diagnostics" class="settings-worker-topology">
          <header class="settings-subheading">
            <div class="settings-subheading__title settings-worker-title">
              <h3>{{ t('settingsDiagnostics.sections.workerTopology') }}</h3>
              <span class="settings-panel__meta" v-if="backendWorkerDiagnostics.topologyId">{{ t('settingsDiagnostics.plan.workerCount', { running: backendWorkerDiagnostics.runningCount, total: backendWorkerDiagnostics.workerCount }) }}</span>
            </div>
          </header>
          <div class="resource-table settings-diagnostic-table settings-worker-table">
            <table>
              <thead>
                <tr>
                  <th>{{ t('settingsDiagnostics.columns.profile') }}</th>
                  <th>{{ t('settingsDiagnostics.columns.status') }}</th>
                  <th>{{ t('settingsDiagnostics.columns.consumers') }}</th>
                  <th>{{ t('settingsDiagnostics.columns.concurrency') }}</th>
                  <th>{{ t('settingsDiagnostics.columns.processId') }}</th>
                  <th>{{ t('settingsDiagnostics.columns.heartbeatAge') }}</th>
                  <th>{{ t('settingsDiagnostics.columns.reason') }}</th>
                </tr>
              </thead>
              <tbody>
                <template v-for="profile in backendWorkerDiagnostics.profiles" :key="profile.profileId">
                <tr>
                  <td>
                    <span :title="profile.displayName">{{ workerName(profile.profileId, profile.displayName) }}</span>
                    <small class="settings-worker-profile-id" :title="profile.displayName">{{ profile.profileId }}</small>
                  </td>
                  <td><StatusBadge :status="profile.health" :label="formatServiceStatus(profile.health)" with-dot /></td>
                  <td>
                    <Button v-if="profile.enabledConsumerKinds.length" size="sm" variant="ghost" :aria-expanded="expandedConsumers.has(profile.profileId)" :aria-controls="expandedConsumers.has(profile.profileId) ? 'settings-consumers-' + profile.profileId : undefined" @click="toggleConsumers(profile.profileId)">
                      <ChevronRight :size="13" :class="{ 'settings-chevron-open': expandedConsumers.has(profile.profileId) }" />
                      {{ t('settingsDiagnostics.plan.consumerCount', { count: profile.enabledConsumerKinds.length }) }}
                    </Button>
                    <span v-else>—</span>
                  </td>
                  <td>{{ stringValue(profile.maxConcurrentTasks) }}</td>
                  <td class="settings-mono-value">{{ stringValue(profile.processId) }}</td>
                  <td><span :title="formatOptionalDate(profile.heartbeatAt)">{{ diagnosticsError ? formatSystemDateTime(profile.heartbeatAt, 'step') : formatWorkerHeartbeatAge(profile.heartbeatAgeSeconds) }}</span></td>
                  <td>{{ formatWorkerReason(profile.reason) }}</td>
                </tr>
                <tr v-if="expandedConsumers.has(profile.profileId)" :id="'settings-consumers-' + profile.profileId" class="settings-worker-consumers">
                  <td colspan="7"><ul><li v-for="consumer in profile.enabledConsumerKinds" :key="consumer">{{ consumer }}</li></ul></td>
                </tr>
                </template>
                <tr v-if="backendWorkerDiagnostics.profiles.length === 0">
                  <td colspan="7">{{ t('settingsDiagnostics.emptyWorkerProfiles') }}</td>
                </tr>
              </tbody>
            </table>
          </div>
          <SettingsDetails :label="t('settingsDiagnostics.plan.technical')">
            <dl class="settings-compact-details settings-metadata-grid--runtime">
              <InfoRow :label="t('settingsDiagnostics.fields.topologyId')" :value="backendWorkerDiagnostics.topologyId || '-'" />
              <InfoRow :label="t('settingsDiagnostics.fields.topologyGeneration')" :value="stringValue(backendWorkerDiagnostics.topologyGeneration)" />
              <InfoRow :label="t('settingsDiagnostics.fields.topologyEpoch')" :value="backendWorkerDiagnostics.topologyEpochId || '-'" />
              <InfoRow :label="t('settingsDiagnostics.fields.topologyState')" :value="formatServiceStatus(backendWorkerDiagnostics.topologyState || 'offline')" />
              <InfoRow :label="t('settingsDiagnostics.fields.activatedAt')" :value="formatOptionalDate(backendWorkerDiagnostics.activatedAt)" />
            </dl>
          </SettingsDetails>
        </section>
        <div class="settings-disclosures">
          <SettingsDetails :label="t('settingsDiagnostics.plan.connection')">
            <dl class="settings-compact-details settings-metadata-grid--runtime">
              <InfoRow :label="t('settingsDiagnostics.fields.apiBaseUrl')" :value="runtimeConfig.apiBaseUrl" />
              <InfoRow :label="t('settingsDiagnostics.fields.wsBaseUrl')" :value="runtimeConfig.wsBaseUrl" />
              <InfoRow :label="t('settingsDiagnostics.fields.runMode')" :value="stringValue(about.run_mode)" />
              <InfoRow :label="t('settingsDiagnostics.fields.backendStatus')" :value="formatServiceStatus(serviceStatus)" />
            </dl>
          </SettingsDetails>
          <SettingsDetails :label="t('settingsDiagnostics.sections.capabilities')">
            <dl class="settings-compact-details">
              <InfoRow :label="t('settingsDiagnostics.fields.bearerAuth')" :value="booleanText(sessionStore.bearerAuthEnabled)" />
              <InfoRow :label="t('settingsDiagnostics.fields.websocketQueryToken')" :value="booleanText(sessionStore.websocketQueryTokenEnabled)" />
              <InfoRow :label="t('settingsDiagnostics.fields.projectBootstrapEnabled')" :value="booleanText(platformCapabilities.project_bootstrap_enabled)" />
              <InfoRow :label="t('settingsDiagnostics.fields.datasetExportDefaultFormat')" :value="stringValue(platformCapabilities.dataset_export?.default_format)" />
              <InfoRow :label="t('settingsDiagnostics.fields.datasetExportFormats')" :value="implementedDatasetFormatsText" />
              <InfoRow :label="t('settingsDiagnostics.fields.projectSummaryTopics')" :value="projectSummaryTopicsText" />
              <InfoRow :label="t('settingsDiagnostics.fields.featureFlags')" :value="enabledFeatureFlagsText" />
            </dl>
          </SettingsDetails>
        </div>
      </section>
    </section>

        <section v-else-if="activeCategory === 'system'" class="settings-category-panel">
      <section class="settings-panel settings-diagnostic-content">
        <InlineMessage v-if="diagnosticsError" :tone="diagnostics ? 'warning' : 'danger'" :message="diagnostics ? t('settingsDiagnostics.plan.stale') : diagnosticsError" />
        <Button v-if="diagnosticsError && activeSystemSection !== 'python'" class="settings-retry" :loading="diagnosticsLoading" @click="loadDiagnostics()">{{ t('common.refresh') }}</Button>
        <p v-if="diagnosticsLoading && !diagnostics" class="settings-panel__meta" role="status">{{ t('settingsDiagnostics.plan.loading') }}</p>
        <template v-if="activeSystemSection === 'about'">
          <header class="settings-panel__heading">
            <h2>{{ t('settingsDiagnostics.sections.about') }}</h2>
            <span class="settings-panel__meta">{{ stringValue(about.app_version) }}</span>
          </header>
          <dl class="settings-metadata-grid">
            <div>
              <dt>{{ t('settingsDiagnostics.fields.appName') }}</dt>
              <dd><AnimatedBrand plain /></dd>
            </div>
            <InfoRow :label="t('settingsDiagnostics.fields.edition')" value="Community Edition" />
            <InfoRow :label="t('settingsDiagnostics.fields.frontendVersion')" :value="frontendVersion" />
            <InfoRow :label="t('settingsDiagnostics.fields.backendVersion')" :value="stringValue(about.backend_version)" />
            <InfoRow :label="t('settingsDiagnostics.fields.gitCommit')" :value="stringValue(about.git_commit)" />
            <InfoRow :label="t('settingsDiagnostics.fields.buildTime')" :value="formatOptionalDate(about.build_time)" />
            <InfoRow :label="t('settingsDiagnostics.fields.runMode')" :value="stringValue(about.run_mode)" />
            <InfoRow :label="t('settingsDiagnostics.fields.license')" :value="stringValue(about.license)" />
            <div>
              <dt>{{ t('settingsDiagnostics.fields.amvarWebsite') }}</dt>
              <dd><a href="https://www.amvar.io" target="_blank" rel="noreferrer">amvar.io</a></dd>
            </div>
            <div>
              <dt>{{ t('settingsDiagnostics.fields.githubRepository') }}</dt>
              <dd><a href="https://github.com/ammm56/amvision" target="_blank" rel="noreferrer">github.com/ammm56/amvision</a></dd>
            </div>
          </dl>
          <SettingsDetails v-if="about.license_spdx === 'PolyForm-Noncommercial-1.0.0'" :label="t('settingsDiagnostics.fields.licenseTerms')">
            <TabList v-model="licenseTab" :tabs="licenseTabs" :label="t('settingsDiagnostics.fields.licenseTerms')" variant="underline" />
            <article v-if="licenseHtml" :key="licenseTab" class="settings-license-text" tabindex="0" v-html="licenseHtml" />
            <pre v-else :key="'plain-' + licenseTab" class="settings-license-text" tabindex="0">{{ licenseText }}</pre>
          </SettingsDetails>
        </template>

        <template v-else-if="activeSystemSection === 'host'">
          <header class="settings-panel__heading"><h2>{{ t('settingsDiagnostics.sections.system') }}</h2></header>
          <dl class="settings-metadata-grid">
            <InfoRow :label="t('settingsDiagnostics.fields.os')" :value="stringValue(system.os)" />
            <InfoRow :label="t('settingsDiagnostics.fields.cpu')" :value="formatCpu" />
            <InfoRow :label="t('settingsDiagnostics.fields.memory')" :value="formatMemory(system.memory)" />
            <InfoRow :label="t('settingsDiagnostics.fields.workingDirectory')" :value="stringValue(system.working_directory)" />
            <InfoRow :label="t('settingsDiagnostics.fields.dataRoot')" :value="stringValue(system.data_root_dir)" />
            <InfoRow :label="t('settingsDiagnostics.fields.objectStoreRoot')" :value="stringValue(system.object_store_root_dir)" />
            <InfoRow :label="t('settingsDiagnostics.fields.queueRoot')" :value="stringValue(system.queue_root_dir)" />
            <InfoRow :label="t('settingsDiagnostics.fields.customNodesRoot')" :value="stringValue(system.custom_nodes_root_dir)" />
          </dl>
          <div class="resource-table settings-diagnostic-table">
            <table>
              <thead><tr><th>{{ t('settingsDiagnostics.columns.disk') }}</th><th>{{ t('settingsDiagnostics.columns.path') }}</th><th>{{ t('settingsDiagnostics.columns.free') }}</th><th>{{ t('settingsDiagnostics.columns.total') }}</th></tr></thead>
              <tbody><tr v-for="disk in diskRows" :key="disk.name"><td>{{ disk.label }}</td><td class="settings-mono-value">{{ disk.path }}</td><td>{{ disk.free }}</td><td>{{ disk.total }}</td></tr></tbody>
            </table>
          </div>
        </template>

        <template v-else-if="activeSystemSection === 'python'">
          <header class="settings-panel__heading">
            <h2>{{ t('settingsDiagnostics.sections.python') }}</h2>
            <Button :loading="diagnosticsLoading" @click="loadDiagnostics(true)"><RefreshCw :size="15" />{{ t('settingsDiagnostics.plan.recheck') }}</Button>
          </header>
          <InlineMessage v-if="dependencyRows.some(row => row.tone === 'danger')" tone="danger" :message="t('settingsDiagnostics.plan.dependencyIssue')" />
          <dl class="settings-metadata-grid">
            <InfoRow :label="t('settingsDiagnostics.fields.pythonVersion')" :value="stringValue(pythonRuntime.python_version)" />
            <InfoRow :label="t('settingsDiagnostics.fields.pythonExecutable')" :value="stringValue(pythonRuntime.executable)" />
            <InfoRow :label="t('settingsDiagnostics.fields.condaEnv')" :value="stringValue(pythonRuntime.conda_env)" />
            <InfoRow :label="t('settingsDiagnostics.fields.condaPrefix')" :value="stringValue(pythonRuntime.conda_prefix)" />
            <InfoRow :label="t('settingsDiagnostics.fields.virtualEnv')" :value="stringValue(pythonRuntime.virtual_env)" />
            <InfoRow :label="t('settingsDiagnostics.fields.bundledPython')" :value="booleanText(pythonRuntime.bundled_python)" />
          </dl>
          <div class="resource-table settings-diagnostic-table">
            <table>
              <thead><tr><th>{{ t('settingsDiagnostics.columns.dependency') }}</th><th>{{ t('settingsDiagnostics.columns.status') }}</th><th>{{ t('settingsDiagnostics.columns.version') }}</th><th>{{ t('settingsDiagnostics.columns.importName') }}</th></tr></thead>
              <tbody><tr v-for="dependency in dependencyRows" :key="dependency.package_name"><td>{{ dependency.package_name }}</td><td><StatusBadge :tone="dependency.tone">{{ dependency.label }}</StatusBadge></td><td>{{ dependency.version || '-' }}</td><td class="settings-mono-value">{{ dependency.import_name }}</td></tr></tbody>
            </table>
          </div>
          <details v-if="dependencyRows.some(row => row.error)" class="settings-advanced">
            <summary>{{ t('settingsDiagnostics.plan.technical') }}</summary>
            <dl class="settings-metadata-grid"><template v-for="dependency in dependencyRows" :key="dependency.package_name"><InfoRow v-if="dependency.error" :label="dependency.package_name" :value="dependency.error" /></template></dl>
          </details>
        </template>

        <template v-else>
          <header class="settings-panel__heading"><h2>{{ t('settingsDiagnostics.sections.devices') }}</h2></header>
          <div class="settings-service-grid settings-device-grid">
            <article v-for="runtime in deviceRuntimeRows" :key="runtime.name" class="settings-service-item">
              <strong>{{ runtime.label }}</strong>
              <StatusBadge :tone="runtime.tone" :label="runtime.statusLabel" :with-dot="runtime.tone === 'success'" />
            </article>
          </div>
          <div class="resource-table settings-diagnostic-table">
            <table>
              <thead><tr><th>{{ t('settingsDiagnostics.columns.device') }}</th><th>{{ t('settingsDiagnostics.columns.driver') }}</th><th>{{ t('settingsDiagnostics.columns.memory') }}</th></tr></thead>
              <tbody>
                <tr v-for="device in gpuRows" :key="device.name"><td>{{ device.name }}</td><td>{{ device.driver_version || '-' }}</td><td>{{ formatMiB(device.memory_total_mib) }}</td></tr>
                <tr v-if="gpuRows.length === 0"><td colspan="3">{{ gpuEmptyLabel }}</td></tr>
              </tbody>
            </table>
          </div>
        </template>
      </section>
    </section>

        <section v-else class="settings-category-panel">
        <template v-if="activeAccessSection === 'session'">
          <section class="settings-panel settings-session-panel">
            <header class="settings-panel__heading"><h2>{{ t('settingsDiagnostics.sections.security') }}</h2></header>
            <div class="settings-session-identity">
              <span class="settings-session-identity__icon"><UserRound :size="19" aria-hidden="true" /></span>
              <dl>
                <dt>{{ t('settingsDiagnostics.fields.currentUser') }}</dt>
                <dd>{{ sessionStore.displayName || sessionStore.currentUser?.principal_id || '—' }}</dd>
              </dl>
              <StatusBadge :tone="sessionLoginTone[sessionStore.loginState]" :label="t('settingsDiagnostics.plan.login.' + sessionStore.loginState)" with-dot />
            </div>
            <dl class="settings-session-summary">
              <InfoRow :label="t('settingsDiagnostics.fields.authMode')" :value="formatLocalProvider(sessionStore.authMode)" />
              <InfoRow :label="t('settingsDiagnostics.fields.projectVisibility')" :value="formatProjectVisibility(sessionStore.currentUser?.project_ids)" />
              <InfoRow class="settings-session-scopes" :label="t('settingsDiagnostics.fields.scopes')" :value="sessionStore.currentUser?.scopes?.includes('*') ? t('settingsDiagnostics.fields.allScopes') : sessionStore.currentUser?.scopes?.join(', ') || '-'" />
            </dl>
            <SettingsDetails :label="t('settingsDiagnostics.plan.credentialDetails')">
              <dl class="settings-compact-details">
                <InfoRow :label="t('settingsDiagnostics.fields.credentialKind')" :value="credentialLabel" />
                <InfoRow :label="t('settingsDiagnostics.fields.authProviderId')" :value="sessionStore.currentUser?.auth_provider_id || '-'" />
                <InfoRow :label="t('settingsDiagnostics.fields.authProviderKind')" :value="formatLocalProvider(sessionStore.currentUser?.auth_provider_kind)" />
                <InfoRow :label="t('settingsDiagnostics.fields.authCredentialId')" :value="sessionStore.currentUser?.auth_credential_id || '-'" />
                <InfoRow :label="t('settingsDiagnostics.fields.authSessionId')" :value="sessionStore.currentUser?.auth_session_id || '-'" />
                <InfoRow :label="t('settingsDiagnostics.fields.authTokenId')" :value="sessionStore.currentUser?.auth_token_id || '-'" />
                <InfoRow :label="t('settingsDiagnostics.fields.authTokenName')" :value="sessionStore.currentUser?.auth_token_name || '-'" />
                <InfoRow :label="t('settingsDiagnostics.fields.sessionStorage')" :value="runtimeConfig.storage.sessionTokenStorage" />
                <InfoRow :label="t('settingsDiagnostics.fields.manualLoginStorage')" :value="runtimeConfig.storage.manualLoginStorage" />
              </dl>
            </SettingsDetails>
          </section>

          <section class="settings-panel settings-table-panel settings-session-table-panel">
            <header class="settings-panel__heading"><h2>{{ t('settingsDiagnostics.sections.projects') }}</h2></header>
            <div class="resource-table settings-diagnostic-table">
              <table>
                <thead><tr><th>{{ t('settingsDiagnostics.columns.project') }}</th><th>{{ t('settingsDiagnostics.columns.projectId') }}</th><th>{{ t('settingsDiagnostics.columns.projectSource') }}</th><th>{{ t('settingsDiagnostics.columns.selected') }}</th></tr></thead>
                <tbody>
                  <tr v-for="project in visibleProjects" :key="project.project_id"><td><strong>{{ project.display_name || project.project_id }}</strong></td><td class="settings-mono-value">{{ project.project_id }}</td><td>{{ formatProjectSource(project.project_source) }}</td><td><StatusBadge v-if="project.project_id === projectStore.selectedProjectId" tone="success" :label="t('settingsDiagnostics.columns.selected')" with-dot /><span v-else>—</span></td></tr>
                  <tr v-if="visibleProjects.length === 0"><td colspan="4">{{ t('settingsDiagnostics.emptyVisibleProjects') }}</td></tr>
                </tbody>
              </table>
            </div>
          </section>

          <section class="settings-panel settings-table-panel settings-session-table-panel">
            <header class="settings-panel__heading"><h2>{{ t('settingsDiagnostics.sections.providers') }}</h2></header>
            <div class="resource-table settings-diagnostic-table settings-provider-table">
              <table>
                <thead><tr><th>{{ t('settingsDiagnostics.columns.provider') }}</th><th>{{ t('settingsDiagnostics.columns.type') }}</th><th>{{ t('settingsDiagnostics.columns.mode') }}</th><th>{{ t('settingsDiagnostics.columns.capabilities') }}</th><th>{{ t('settingsDiagnostics.columns.enabled') }}</th></tr></thead>
                <tbody>
                  <tr v-for="provider in bootstrapProviders" :key="provider.provider_id"><td>{{ provider.display_name }}</td><td>{{ formatLocalProvider(provider.provider_kind) }}</td><td>{{ provider.login_mode === 'password' ? t('settingsDiagnostics.plan.passwordMode') : provider.login_mode }}</td><td>{{ formatProviderCapabilities(provider) }}</td><td><StatusBadge :status="provider.enabled ? 'enabled' : 'disabled'" :label="provider.enabled ? t('settingsDiagnostics.status.enabled') : t('settingsDiagnostics.status.disabled')" /></td></tr>
                  <tr v-if="bootstrapProviders.length === 0"><td colspan="5">{{ t('settingsDiagnostics.emptyProviders') }}</td></tr>
                </tbody>
              </table>
            </div>
          </section>
        </template>

          <SettingsAccountsPanel v-else-if="canAccessPage(sessionStore.currentUser, 'settings-accounts')" />
        </section>
      </section>
    </div>
  </section>
  <ConfirmDialog v-if="leaveDecision" :title="t('settingsDiagnostics.plan.leaveTitle')" :message="t('settingsDiagnostics.plan.leaveBody')" :confirm-label="t('settingsDiagnostics.plan.discard')" :cancel-label="t('settingsDiagnostics.plan.keepEditing')" confirm-variant="primary" @confirm="finishLeave(true)" @cancel="finishLeave(false)" />
</template>

<script setup lang='ts'>
import { computed, defineAsyncComponent, defineComponent, h, onBeforeUnmount, ref, watch } from 'vue'
import DOMPurify from 'dompurify'
import { marked } from 'marked'
import AnimatedBrand from '@/shared/ui/components/AnimatedBrand.vue'
import { ChevronRight, Cpu, HardDrive, Info, MonitorPlay, Moon, RefreshCw, ServerCog, Settings2, ShieldCheck, Sun, UserRound, UsersRound, Wrench } from '@lucide/vue'
import { useI18n } from 'vue-i18n'
import { onBeforeRouteLeave, onBeforeRouteUpdate, useRoute, useRouter } from 'vue-router'

import { usePreferencesStore, type ThemeMode } from '@/app/stores/preferences.store'
import { useProjectStore } from '@/app/stores/project.store'
import { canAccessPage, firstAccessiblePath } from '@/platform/auth/page-access'
import { useSessionStore } from '@/app/stores/session.store'
import { supportedLocaleOptions, type SupportedLocale } from '@/platform/i18n'
import { getRuntimeConfig } from '@/platform/runtime/runtime-config'
import type { AuthProvider, ProjectCatalogItem, SystemCapabilities } from '@/shared/contracts'
import SelectField from '@/shared/ui/components/Select.vue'
import Button from '@/shared/ui/components/Button.vue'
import ConfirmDialog from '@/shared/ui/components/ConfirmDialog.vue'
import StatusBadge from '@/shared/ui/data-display/StatusBadge.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import InlineMessage from '@/shared/ui/feedback/InlineMessage.vue'
import PageHeader from '@/shared/ui/layout/PageHeader.vue'
import TabList from '@/shared/ui/navigation/TabList.vue'
import { formatSystemDateTime } from '@/shared/formatters/date-time'
import SettingsDetails from '../components/SettingsDetails.vue'
import licenseNotice from '../../../../../../NOTICE?raw'
import commercialLicense from '../../../../../../COMMERCIAL_LICENSE.md?raw'
import licenseTranslation from '../../../../../../LICENSE.zh-CN?raw'
import originalLicense from '../../../../../../LICENSE?raw'
import { parseBackendWorkerDiagnostics } from '../backend-worker-diagnostics'
import { getServiceReadiness, getSystemDiagnostics, readinessKinds, type ServiceReadiness, type SystemDiagnosticsResponse } from '../services/settings-diagnostics.service'

// 运行状态和系统信息不提前加载账号表单及启动页面配置。
const SettingsAccountsPanel = defineAsyncComponent(() => import('../components/SettingsAccountsPanel.vue'))
const SettingsStartupPagePanel = defineAsyncComponent(() => import('../components/SettingsStartupPagePanel.vue'))

interface DependencyRow {
  package_name: string
  import_name: string
  version: string | null
  label: string
  tone: 'neutral' | 'success' | 'warning' | 'danger'
  error: string | null
}

interface GpuRow {
  name: string
  driver_version?: string | null
  memory_total_mib?: number | null
}

type SystemSectionId = 'about' | 'host' | 'python' | 'devices'
type AccessSectionId = 'session' | 'accounts'

interface SectionItem {
  id: SystemSectionId
  label: string
  icon: object
}

type SelectValue = string | number | boolean | null
type SettingsCategoryId = 'preferences' | 'startup' | 'services' | 'system' | 'security'

interface SettingsCategoryTab {
  id: SettingsCategoryId
  label: string
  icon: object
}

const InfoRow = defineComponent({
  props: {
    label: { type: String, required: true },
    value: { type: String, required: true },
  },
  setup(props) {
    return () => h('div', [h('dt', props.label), h('dd', props.value)])
  },
})

const { t, te } = useI18n()
const route = useRoute()
const router = useRouter()
const preferencesStore = usePreferencesStore()
const sessionStore = useSessionStore()
const projectStore = useProjectStore()
const runtimeConfig = getRuntimeConfig()
const frontendVersion = __AMVISION_FRONTEND_VERSION__

const diagnostics = ref<SystemDiagnosticsResponse | null>(null)
const deviceDiagnostics = ref<SystemDiagnosticsResponse['devices'] | null>(null)
const diagnosticsLoading = ref(false)
const diagnosticsError = ref<string | null>(null)
let diagnosticsRequest: { controller: AbortController; includeDevices: boolean } | null = null
let diagnosticsPrincipal: string | undefined
const readiness = ref<ServiceReadiness | null>(null)
const readinessLoading = ref(false)
const readinessError = ref<string | null>(null)
const readinessLabel = computed(() => readinessError.value ? t('settingsDiagnostics.plan.unconfirmed')
  : readiness.value?.ready ? t('settingsDiagnostics.plan.ready')
  : readiness.value?.state === 'starting' && readiness.value.blockers.length ? t('settingsDiagnostics.plan.notReady')
  : readiness.value ? formatServiceStatus(readiness.value.state) : '—')
const readinessTone = computed(() => readinessError.value ? 'warning' : readiness.value?.ready ? 'success'
  : readiness.value?.state === 'unavailable' ? 'danger' : readiness.value?.blockers.length || readiness.value?.state === 'degraded' ? 'warning' : 'neutral')
const sessionLoginTone = {
  'auto-authenticated': 'success', authenticated: 'success', checking: 'neutral', offline: 'warning',
  failed: 'danger', 'manual-login-required': 'warning',
} as const
const credentialLabel = computed(() => {
  const kind = sessionStore.credentialKind
  const key = `settingsDiagnostics.plan.credential.${kind}`
  return te(key) ? t(key) : kind || '—'
})
const preferenceError = ref<string | null>(null)
const expandedConsumers = ref(new Set<string>())
const settingsContent = ref<HTMLElement | null>(null)
const startupPanel = ref<InstanceType<typeof SettingsStartupPagePanel> | null>(null)
const leaveDecision = ref<((allow: boolean) => void) | null>(null)
const activeCategory = ref<SettingsCategoryId>((route.query.category as SettingsCategoryId) || 'system')
const activeSystemSection = ref<SystemSectionId>('about')
const licenseTab = ref('notice')
const licenseTabs = computed(() => [
  { id: 'notice', label: t('settingsDiagnostics.fields.licenseNotice'), text: licenseNotice },
  { id: 'commercial', label: t('settingsDiagnostics.fields.commercialLicense'), text: commercialLicense },
  { id: 'translation', label: t('settingsDiagnostics.fields.licenseTranslation'), text: licenseTranslation },
  { id: 'original', label: t('settingsDiagnostics.fields.licenseOriginal'), text: originalLicense },
])
const licenseText = computed(() => licenseTabs.value.find(tab => tab.id === licenseTab.value)?.text ?? '')
const licenseHtml = computed(() => {
  if (licenseTab.value !== 'commercial' && licenseTab.value !== 'original') return ''
  // 仅展示排版，避免仓库内的相对链接在离线工作台中跳转到错误路由。
  return DOMPurify.sanitize(marked.parse(licenseText.value, { async: false }), {
    ALLOWED_TAGS: ['h1', 'h2', 'p', 'ul', 'li', 'blockquote', 'strong', 'em', 'code'],
    ALLOWED_ATTR: [],
  })
})
const activeAccessSection = ref<AccessSectionId>('session')

const localeOptions = supportedLocaleOptions.map((item) => ({ label: item.label, value: item.locale }))
const categoryTabs = computed<SettingsCategoryTab[]>(() => ([
  { id: 'preferences', label: t('settingsDiagnostics.tabs.preferences'), icon: Settings2 },
  { id: 'startup', label: t('settingsDiagnostics.tabs.startup'), icon: MonitorPlay },
  { id: 'services', label: t('settingsDiagnostics.tabs.services'), icon: ServerCog },
  { id: 'system', label: t('settingsDiagnostics.tabs.system'), icon: HardDrive },
  { id: 'security', label: t('settingsDiagnostics.tabs.security'), icon: ShieldCheck },
] satisfies SettingsCategoryTab[]).filter((tab) => tab.id === 'security' ? accessSections.value.length > 0 : canAccessPage(sessionStore.currentUser, `settings-${tab.id}`)))

const sections = computed<SectionItem[]>(() => [
  { id: 'about', label: t('settingsDiagnostics.sections.about'), icon: Info },
  { id: 'host', label: t('settingsDiagnostics.sections.system'), icon: HardDrive },
  { id: 'python', label: t('settingsDiagnostics.sections.python'), icon: Wrench },
  { id: 'devices', label: t('settingsDiagnostics.sections.devices'), icon: Cpu },
])
const accessSections = computed(() => [
  { id: 'session', label: t('settingsDiagnostics.sections.security'), icon: ShieldCheck },
  { id: 'accounts', label: t('settingsDiagnostics.sections.accounts'), icon: UsersRound },
].filter((section) => canAccessPage(sessionStore.currentUser, `settings-${section.id}`)))
const about = computed(() => diagnostics.value?.about ?? {})
const system = computed(() => diagnostics.value?.system ?? {})
const pythonRuntime = computed(() => diagnostics.value?.python_runtime ?? {})
const devices = computed(() => deviceDiagnostics.value ?? {})
const services = computed(() => diagnostics.value?.services ?? {})
const bootstrapProviders = computed<AuthProvider[]>(() => sessionStore.bootstrap?.providers ?? [])
const visibleProjects = computed<ProjectCatalogItem[]>(() => sessionStore.bootstrap?.visible_projects ?? [])
const platformCapabilities = computed<SystemCapabilities>(() => sessionStore.bootstrap?.capabilities ?? {})
const serviceStatus = computed(() => stringValue(recordValue(services.value, 'backend_service', 'status')))
const backendWorkerDiagnostics = computed(() => parseBackendWorkerDiagnostics(services.value.backend_worker))
const formatCpu = computed(() =>
  [stringValue(system.value.processor), stringValue(system.value.cpu_count)].filter((value) => value !== '-').join(' / ') || '-',
)
const implementedDatasetFormatsText = computed(() => formatStringList(platformCapabilities.value.dataset_export?.implemented_formats))
const projectSummaryTopicsText = computed(() => formatStringList(platformCapabilities.value.project_summary_topics))
const enabledFeatureFlagsText = computed(() => formatEnabledFeatureFlags(runtimeConfig.features))
const diskRows = computed(() => {
  const disk = recordValue(system.value, 'disk')
  const diskRecord = isRecord(disk) ? disk : {}
  const rows = [
    buildDiskRow('working_directory', t('settingsDiagnostics.disk.workingDirectory'), diskRecord.working_directory),
    buildDiskRow('data_root', t('settingsDiagnostics.disk.dataRoot'), diskRecord.data_root),
    buildDiskRow('object_store_root', t('settingsDiagnostics.disk.objectStoreRoot'), diskRecord.object_store_root),
  ]
  return rows.filter((row, index) => row.path === '-' || rows.findIndex(other => other.path === row.path) === index)
})
const dependencyRows = computed<DependencyRow[]>(() => {
  const dependencies = pythonRuntime.value.dependencies
  if (!Array.isArray(dependencies)) return []
  return dependencies.filter(isRecord).map((item) => {
    const failed = item.import_status === 'failed'
    const missing = item.installed === false
    const label = failed ? 'plan.importFailed'
      : missing ? 'status.missing'
      : item.import_status === 'passed' ? 'plan.importPassed'
      : item.import_status === 'timeout' ? 'plan.probeTimeout'
      : item.import_status === 'busy' ? 'plan.probeBusy'
      : item.installed === true ? 'status.installed' : 'status.notProbed'
    return {
      package_name: stringValue(item.package_name), import_name: stringValue(item.import_name),
      version: typeof item.version === 'string' ? item.version : null,
      error: typeof item.import_error === 'string' ? item.import_error : typeof item.error === 'string' ? item.error : null,
      label: t('settingsDiagnostics.' + label),
      tone: failed || (missing && item.required === true) ? 'danger'
        : item.import_status === 'passed' ? 'success'
        : item.import_status === 'timeout' ? 'warning' : 'neutral',
    }
  })
})
const gpuRows = computed<GpuRow[]>(() => {
  const gpu = recordValue(devices.value, 'gpu')
  const rows = isRecord(gpu) && Array.isArray(gpu.devices) ? gpu.devices : []
  return rows.filter(isRecord).map((item) => ({
    name: stringValue(item.name),
    driver_version: typeof item.driver_version === 'string' ? item.driver_version : null,
    memory_total_mib: typeof item.memory_total_mib === 'number' ? item.memory_total_mib : null,
  }))
})
const deviceRuntimeRows = computed(() => [
  buildDeviceRow('cuda', 'CUDA', recordValue(devices.value, 'cuda'), 'available'),
  buildDeviceRow('openvino', 'OpenVINO', recordValue(devices.value, 'openvino'), 'installed'),
  buildDeviceRow('tensorrt', 'TensorRT', recordValue(devices.value, 'tensorrt'), 'installed'),
  buildDeviceRow('onnxruntime', 'ONNX Runtime', recordValue(devices.value, 'onnxruntime'), 'installed'),
  buildDeviceRow('npu', 'NPU', recordValue(devices.value, 'npu_runtime'), 'available'),
])
const gpuEmptyLabel = computed(() => {
  const state = recordValue(devices.value, 'gpu', 'probe_state')
  return t(state === 'failed' ? 'settingsDiagnostics.plan.probeFailed'
    : !diagnostics.value || state === 'not_probed' ? 'settingsDiagnostics.status.notProbed'
    : 'settingsDiagnostics.emptyGpu')
})
const serviceRows = computed(() => [
  buildStatusRow('backend_service', t('settingsDiagnostics.plan.backendService'), recordValue(services.value, 'backend_service', 'status')),
  buildStatusRow('worker', t('settingsDiagnostics.sections.workerTopology'), recordValue(services.value, 'backend_worker', 'health')),
  buildStatusRow('websocket', 'WebSocket', recordValue(services.value, 'websocket', 'status')),
  buildStatusRow('zeromq', 'ZeroMQ', recordValue(services.value, 'zeromq', 'status')),
  buildStatusRow('database', t('settingsDiagnostics.plan.database'), recordValue(services.value, 'database', 'database')),
  buildStatusRow('local_buffer_broker', 'LocalBufferBroker', recordValue(services.value, 'local_buffer_broker', 'state')),
])

function selectCategory(categoryId: string): void {
  if (categoryId === 'preferences' || categoryId === 'startup' || categoryId === 'services' || categoryId === 'system' || categoryId === 'security') {
    void replaceSettingsLocation(categoryId)
  }
}

watch(
  [
    () => route.query.category,
    () => route.query.section,
    () => JSON.stringify([
      sessionStore.currentUser?.principal_id,
      sessionStore.currentUser?.scopes,
      sessionStore.currentUser?.allowed_pages,
    ]),
  ],
  () => {
    restoreSettingsLocation()
    const principal = sessionStore.currentUser?.principal_id
    if (principal !== diagnosticsPrincipal || !sessionStore.hasScopes(['auth:read'])) {
      diagnosticsPrincipal = principal
      diagnosticsRequest?.controller.abort()
      diagnosticsRequest = null
      diagnosticsLoading.value = false
      diagnostics.value = null
      deviceDiagnostics.value = null
      diagnosticsError.value = null
      expandedConsumers.value.clear()
    }
    const page = activeCategory.value === 'security' ? 'settings-' + activeAccessSection.value : 'settings-' + activeCategory.value
    if (sessionStore.currentUser && !canAccessPage(sessionStore.currentUser, page)) {
      void router.replace(firstAccessiblePath(sessionStore.currentUser))
      return
    }
    preferenceError.value = null
    if (activeCategory.value === 'services') refreshServices()
    else if (activeCategory.value === 'system' && (
      !diagnostics.value || (activeSystemSection.value === 'devices' && !deviceDiagnostics.value)
    )) void loadDiagnostics()
  },
  { immediate: true },
)

watch([activeCategory, activeSystemSection, activeAccessSection], () => {
  if (settingsContent.value) settingsContent.value.scrollTop = 0
}, { flush: 'post' })

function selectSystemSection(sectionId: SystemSectionId): void {
  void replaceSettingsLocation('system', sectionId)
}

function selectAccessSection(sectionId: string): void {
  if (sectionId !== 'session' && sectionId !== 'accounts') return
  void replaceSettingsLocation('security', sectionId)
}

function restoreSettingsLocation(): void {
  const category = typeof route.query.category === 'string' ? route.query.category : ''
  activeCategory.value = category === 'preferences' || category === 'startup' || category === 'services' || category === 'security' ? category : 'system'

  const section = typeof route.query.section === 'string' ? route.query.section : ''
  if (section === 'about' || section === 'python' || section === 'devices') {
    activeSystemSection.value = section
  } else if (section === 'host' || section === 'system') {
    activeSystemSection.value = 'host'
  } else if (section === 'session' || section === 'accounts') {
    activeAccessSection.value = section
  } else if (activeCategory.value === 'system') {
    activeSystemSection.value = 'about'
  } else if (activeCategory.value === 'security') {
    activeAccessSection.value = 'session'
  }
}

async function replaceSettingsLocation(category: SettingsCategoryId, section = category === 'system' ? activeSystemSection.value : category === 'security' ? activeAccessSection.value : undefined): Promise<void> {
  await router.replace({
    query: { ...route.query, category, section },
    hash: '',
  })
}

function confirmLeave(): boolean | Promise<boolean> {
  if (!startupPanel.value?.isDirty || !canAccessPage(sessionStore.currentUser, 'settings-startup')) return true
  if (startupPanel.value.saving || leaveDecision.value) return false
  return new Promise(resolve => { leaveDecision.value = resolve })
}
function finishLeave(allow: boolean): void {
  const resolve = leaveDecision.value
  leaveDecision.value = null
  resolve?.(allow)
}
onBeforeRouteLeave(confirmLeave)
onBeforeRouteUpdate(to => to.query.category === 'startup' || confirmLeave())
onBeforeUnmount(() => {
  const request = diagnosticsRequest
  diagnosticsRequest = null
  request?.controller.abort()
  finishLeave(false)
})

async function setLocale(value: SelectValue): Promise<void> {
  if (typeof value !== 'string' || !localeOptions.some(option => option.value === value)) return
  preferenceError.value = null
  try { await preferencesStore.setLocale(value as SupportedLocale) }
  catch { preferenceError.value = t('settingsDiagnostics.plan.storageFailed') }
}

function setTheme(theme: ThemeMode): void {
  preferenceError.value = null
  try { preferencesStore.setTheme(theme) }
  catch { preferenceError.value = t('settingsDiagnostics.plan.storageFailed') }
}

async function loadDiagnostics(probeImports = false): Promise<void> {
  if (!sessionStore.hasScopes(['auth:read'])) return
  const includeDevices = activeCategory.value === 'system' && activeSystemSection.value === 'devices'
  if (diagnosticsRequest?.includeDevices === includeDevices) return
  diagnosticsRequest?.controller.abort()
  const controller = new AbortController()
  const request = { controller, includeDevices }
  diagnosticsRequest = request
  diagnosticsLoading.value = true
  try {
    const result = await getSystemDiagnostics({ probeImports, includeDevices, signal: controller.signal })
    if (request !== diagnosticsRequest) return
    diagnostics.value = result
    if (includeDevices) deviceDiagnostics.value = result.devices
    diagnosticsError.value = null
  } catch {
    if (request === diagnosticsRequest) diagnosticsError.value = t('settingsDiagnostics.messages.loadFailed')
  } finally {
    if (request === diagnosticsRequest) {
      diagnosticsRequest = null
      diagnosticsLoading.value = false
    }
  }
}

async function loadReadiness(): Promise<void> {
  if (readinessLoading.value) return
  readinessLoading.value = true
  try {
    readiness.value = await getServiceReadiness()
    readinessError.value = null
  } catch {
    readinessError.value = t('settingsDiagnostics.plan.readinessFailed')
  } finally { readinessLoading.value = false }
}

function refreshServices(): void {
  void loadDiagnostics()
  void loadReadiness()
}

function toggleConsumers(id: string): void {
  const expanded = expandedConsumers.value
  if (expanded.has(id)) expanded.delete(id)
  else expanded.add(id)
}

const workerKinds = ['dataset-import', 'dataset-export', 'training', 'conversion', 'evaluation', 'inference']
function workerName(id: string, fallback: string): string {
  return workerKinds.includes(id) ? t('settingsDiagnostics.plan.worker.' + id) : fallback
}

function formatCount(count: { ready?: number; expected?: number } | undefined): string {
  return Number.isInteger(count?.ready) && Number.isInteger(count?.expected) ? `${count?.ready} / ${count?.expected}` : '—'
}

function readinessBlocker(kind: string, code: string): string {
  const label = 'settingsDiagnostics.plan.' + kind
  const reason = 'settingsDiagnostics.plan.blocker.' + code
  return `${te(label) ? t(label) : kind} · ${te(reason) ? t(reason) : code}`
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function recordValue(record: Record<string, unknown>, key: string, nestedKey?: string): unknown {
  const value = record[key]
  if (!nestedKey) return value
  return isRecord(value) ? value[nestedKey] : undefined
}

function stringValue(value: unknown): string {
  if (value === null || value === undefined || value === '') return '-'
  if (typeof value === 'string' || typeof value === 'number' || typeof value === 'boolean') return String(value)
  return formatJson(value)
}

function booleanText(value: unknown): string {
  if (value === true) return t('settingsDiagnostics.status.yes')
  if (value === false) return t('settingsDiagnostics.status.no')
  return '-'
}

function formatJson(value: unknown): string {
  return JSON.stringify(value ?? {}, null, 2)
}

function formatStringList(value: unknown): string {
  if (!Array.isArray(value)) return '-'
  const items = value.filter((item): item is string => typeof item === 'string' && item.length > 0)
  return items.length > 0 ? items.join(', ') : '-'
}

function formatEnabledFeatureFlags(value: object): string {
  const enabledFlags = Object.entries(value)
    .filter(([, enabled]) => enabled === true)
    .map(([name]) => name)
  return enabledFlags.length > 0 ? enabledFlags.join(', ') : '-'
}

function formatOptionalDate(value: unknown): string {
  return typeof value === 'string' && value ? formatSystemDateTime(value) : '-'
}

function formatBytes(value: unknown): string {
  if (typeof value !== 'number' || Number.isNaN(value)) return '-'
  const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB']
  let size = value
  let unitIndex = 0
  while (size >= 1024 && unitIndex < units.length - 1) {
    size /= 1024
    unitIndex += 1
  }
  return `${size.toFixed(unitIndex === 0 ? 0 : 1)} ${units[unitIndex]}`
}

function formatMiB(value: unknown): string {
  return typeof value === 'number' ? `${value} MiB` : '-'
}

function formatMemory(value: unknown): string {
  if (!isRecord(value)) return '-'
  const total = formatBytes(value.total_bytes)
  const available = formatBytes(value.available_bytes)
  if (total === '-' && available === '-') return stringValue(value.status)
  return `${available} / ${total}`
}

function buildDiskRow(name: string, label: string, value: unknown): { name: string; label: string; path: string; free: string; total: string } {
  const record = isRecord(value) ? value : {}
  return {
    name,
    label,
    path: stringValue(record.path),
    free: formatBytes(record.free_bytes),
    total: formatBytes(record.total_bytes),
  }
}

function buildDeviceRow(name: string, label: string, value: unknown, field: 'available' | 'installed') {
  const details = isRecord(value) ? value : {}
  const positive = details[field] === true
  const verified = name === 'cuda' && details.probe_state === 'available'
    || name === 'openvino' && Array.isArray(details.available_devices) && details.available_devices.length > 0
  const failed = Boolean(details.error) || details.probe_state === 'failed'
  const blocked = details.required === true && (failed || details.probe_state === 'not_detected' || details.installed === false)
  const status = failed ? 'plan.probeFailed' : verified ? 'status.available'
    : blocked ? 'status.unavailable'
    : positive && field === 'installed' ? 'status.installed'
    : positive ? 'status.configured'
    : details[field] === false && details.probe_state !== 'not_probed' ? 'status.notConfigured' : 'status.notProbed'
  const tone = blocked ? 'danger' as const : failed ? 'warning' as const : verified ? 'success' as const : 'neutral' as const
  return { name, label, tone, statusLabel: t('settingsDiagnostics.' + status) }
}

function buildStatusRow(name: string, label: string, value: unknown): { name: string; label: string; status: string; statusLabel: string } {
  const status = stringValue(value)
  return {
    name,
    label,
    status,
    statusLabel: formatServiceStatus(status),
  }
}

function formatProjectSource(value: ProjectCatalogItem['project_source']): string {
  if (value === 'configured') return t('settingsDiagnostics.projectSources.configured')
  if (value === 'local_disk') return t('settingsDiagnostics.projectSources.localDisk')
  return '-'
}

function formatProjectVisibility(value: string[] | undefined): string {
  if (!Array.isArray(value)) return '—'
  return value.length > 0 ? value.map(id => visibleProjects.value.find(project => project.project_id === id)?.display_name || id).join(', ')
    : t('settingsDiagnostics.fields.allProjects')
}

function formatLocalProvider(value: string | null | undefined): string {
  return value === 'local' ? t('settingsDiagnostics.plan.local') : value || '—'
}

function formatServiceStatus(value: string): string {
  const normalized = value.toLowerCase().trim()
  if (normalized === 'missing') return t('settingsDiagnostics.status.missing')
  if (normalized === 'available') return t('settingsDiagnostics.status.available')
  if (normalized === 'unavailable') return t('settingsDiagnostics.status.unavailable')
  if (normalized === 'enabled') return t('settingsDiagnostics.status.enabled')
  if (normalized === 'disabled') return t('settingsDiagnostics.status.disabled')
  if (normalized === 'degraded') return t('settingsDiagnostics.status.degraded')
  if (normalized === 'not_configured') return t('settingsDiagnostics.status.notConfigured')
  if (normalized === 'misconfigured') return t('settingsDiagnostics.status.misconfigured')
  if (normalized === 'ok') return t('settingsDiagnostics.status.ok')
  if (normalized === 'healthy') return t('settingsDiagnostics.status.ok')
  if (normalized === 'error') return t('settingsDiagnostics.status.error')
  if (normalized === 'configured') return t('settingsDiagnostics.status.configured')
  if (normalized === 'reachable') return t('settingsDiagnostics.status.reachable')
  if (normalized === 'unreachable') return t('settingsDiagnostics.status.unreachable')
  if (normalized === 'running') return t('settingsDiagnostics.status.running')
  if (normalized === 'starting') return t('settingsDiagnostics.status.starting')
  if (normalized === 'stopping') return t('settingsDiagnostics.status.stopping')
  if (normalized === 'failed') return t('settingsDiagnostics.status.failed')
  if (normalized === 'stale') return t('settingsDiagnostics.status.stale')
  if (normalized === 'offline') return t('settingsDiagnostics.status.offline')
  if (normalized === 'stopped') return t('settingsDiagnostics.status.stopped')
  if (normalized === 'not_probed') return t('settingsDiagnostics.status.notProbed')
  if (normalized === 'unknown') return t('tasks.status.unknown')
  return value.replace(/[_-]+/g, ' ')
}

function formatWorkerHeartbeatAge(value: number | null): string {
  return value === null ? '-' : t('settingsDiagnostics.workerHeartbeatAge', { seconds: value.toFixed(1) })
}

function formatWorkerReason(value: string | null): string {
  if (!value) return '-'
  if (value === 'heartbeat_missing') return t('settingsDiagnostics.workerReasons.heartbeatMissing')
  if (value === 'heartbeat_invalid') return t('settingsDiagnostics.workerReasons.heartbeatInvalid')
  if (value === 'heartbeat_identity_mismatch') return t('settingsDiagnostics.workerReasons.identityMismatch')
  if (value === 'heartbeat_stale') return t('settingsDiagnostics.workerReasons.heartbeatStale')
  return value.replace(/[_-]+/g, ' ')
}

function formatProviderCapabilities(provider: AuthProvider): string {
  const capabilities: string[] = []
  if (provider.supports_password_login) capabilities.push(t('settingsDiagnostics.providerCapabilities.passwordLogin'))
  if (provider.supports_refresh) capabilities.push(t('settingsDiagnostics.providerCapabilities.refresh'))
  if (provider.supports_bootstrap_admin) capabilities.push(t('settingsDiagnostics.providerCapabilities.bootstrapAdmin'))
  if (provider.supports_user_management) capabilities.push(t('settingsDiagnostics.providerCapabilities.userManagement'))
  if (provider.supports_long_lived_tokens) capabilities.push(t('settingsDiagnostics.providerCapabilities.longLivedTokens'))
  return capabilities.length > 0 ? capabilities.join(', ') : '-'
}
</script>
