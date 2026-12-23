<template>
  <section class="trigger-wizard" :class="{ 'trigger-wizard--edit': editing }" :aria-label="editing ? e('title') : w('title')" @input="draftChanged = true">
    <header class="trigger-wizard__header">
      <Button size="sm" variant="ghost" :disabled="saving" @click="leave"><ChevronLeft :size="16" />{{ t(boundEntry ? 'common.back' : 'triggerSources.workspace.backToList') }}</Button>
      <h1>{{ editing ? e('title') : w('title') }}</h1>
    </header>
    <PageLoading v-if="loading && (editing ? !original : !capabilities)" />

    <ol v-if="!editing" class="trigger-wizard__steps" :aria-label="w('title')">
      <li v-for="(stage, index) in stages" :key="stage" :class="{ 'is-current': step === index, 'is-complete': step > index || saved }" :aria-current="step === index ? 'step' : undefined">
        <span class="trigger-wizard__step-dot"><Check v-if="step > index || saved" :size="15" aria-hidden="true" /><template v-else>{{ index + 1 }}</template></span>
        <span>{{ w(stage) }}</span>
      </li>
    </ol>

    <div ref="body" class="trigger-wizard__body">
      <InlineError :message="errorMessage" />
      <InlineMessage v-if="editing && contextNotice" tone="warning" :message="contextNotice" />
      <section v-if="editing && editPending" class="trigger-wizard__pending" role="status">
        <TriangleAlert :size="21" />
        <div><strong>{{ e('resultPending') }}</strong><p>{{ recoveryMessage || e('checkOriginal') }}</p></div>
      </section>
      <section v-if="editing && configurationConflict" class="trigger-wizard__pending" role="status">
        <TriangleAlert :size="21" />
        <div><strong>{{ e('configurationConflict') }}</strong><p>{{ e('draftKept') }}</p></div>
        <Button size="sm" :loading="checking" @click="viewLatestConfiguration">{{ e('viewLatest') }}</Button>
      </section>
      <section v-if="editing && loading" class="trigger-wizard__section" role="status">{{ common('loading') }}</section>
      <section v-else-if="editing && !original" class="trigger-wizard__section">
        <Button @click="loadEdit()"><RefreshCw :size="14" />{{ t('common.refresh') }}</Button>
      </section>
      <section v-else-if="saved" class="trigger-wizard__outcome" aria-live="polite">
        <CircleCheck :size="34" />
        <h2>{{ creationCheckedAt ? a('creationFound') : w('saved') }}</h2>
        <p>{{ saved.display_name }} · {{ saved.enabled ? common('running') : common('disabled') }}</p>
        <p>{{ [common(saved.trigger_kind), saved.runtime_summary?.display_name || checkedCreation?.draft?.runtimeName || runtime?.display_name, checkedCreation?.draft?.versionLabel || version?.display_version].filter(Boolean).join(' · ') }}</p>
        <p v-if="creationCheckedAt">{{ a('verifiedAt', { time: formatSystemDateTime(creationCheckedAt) }) }}</p>
      </section>
      <template v-else>
        <section v-if="pending && !saving" class="trigger-wizard__pending" role="status">
          <TriangleAlert :size="21" />
          <div><strong>{{ w('pending') }}</strong><p>{{ recoveryMessage || w('pendingHelp') }}</p></div>
        </section>
        <InlineMessage v-if="creationNotFound && step === 4" :title="a(creationRemoved ? 'creationRemoved' : 'creationAbsent')" :message="a(creationRemoved ? 'verifiedAt' : 'creationAbsentHint', { time: formatSystemDateTime(creationNotFound) })" />

        <section v-if="isRebinding" class="trigger-wizard__section" :inert="Boolean(editPending) || saving || !confirmedStopped">
          <h2>{{ a('rebind') }}</h2>
          <div class="trigger-wizard__grid">
            <label class="field"><span>{{ w('application') }}</span><SelectField :model-value="applicationId" :options="applicationOptions" :disabled="loading" :aria-label="w('application')" @update:model-value="requestTargetChange('application', $event)" /></label>
            <label class="field"><span>{{ w('runtime') }}</span><SelectField :model-value="runtimeId" :options="runtimeOptions" :disabled="loading || !applicationId" :aria-label="w('runtime')" @update:model-value="requestTargetChange('runtime', $event)" /></label>
          </div>
          <p v-if="applicationId && !loading && !runtimesFailed && !runtimes.length">{{ w('noRuntime') }}</p>
        </section>

        <div v-if="!pending && (editing || step > 0) && version" class="trigger-wizard__summary">
          <strong :title="instanceTitle">{{ instanceTitle }}</strong>
          <span>{{ version.display_version }}</span>
          <StatusBadge :tone="!editing && runtime?.observed_state === 'running' ? 'success' : 'neutral'" with-dot>{{ editing ? common('disabled') : runtimeState }}</StatusBadge>
          <span>{{ w('ioCounts', { inputs: inputs.length, outputs: outputs.length }) }}</span>
        </div>

        <div v-if="editing && version" class="trigger-wizard__edit-tab-list" role="group" :aria-label="e('title')" :inert="Boolean(editPending) || saving || !confirmedStopped">
          <button v-for="tab in (['connection', 'mapping', 'results'] as const)" :key="tab" type="button" :aria-pressed="editTab === tab" @click="editTab = tab">{{ tab === 'connection' ? e('configuration') : w(tab) }}</button>
        </div>

        <section v-if="!editing && step === 0" class="trigger-wizard__section">
          <div class="trigger-wizard__section-heading">
            <h2>{{ w('basic') }}</h2>
            <Button size="sm" :loading="loading || versionLoading" @click="refreshContext()"><RefreshCw :size="14" />{{ t('common.refresh') }}</Button>
          </div>
          <div class="trigger-wizard__grid">
            <label class="field"><span>{{ w('bindingName') }}</span>
              <input v-model.trim="name" :maxlength="maxNameLength" :placeholder="w('namePlaceholder')" required /></label>
            <label class="field"><span>{{ w('application') }}</span><SelectField :model-value="applicationId" :options="applicationOptions" :disabled="!!boundEntry || loading || applicationsFailed" :aria-label="w('application')" @update:model-value="requestTargetChange('application', $event)" /></label>
            <label class="field"><span>{{ w('runtime') }}</span><SelectField :model-value="runtimeId" :options="runtimeOptions" :disabled="!!boundEntry || loading || applicationsFailed || runtimesFailed || !applicationId" :aria-label="w('runtime')" @update:model-value="requestTargetChange('runtime', $event)" /></label>
            <label v-if="entryOptions" class="field"><span>{{ w('targetEntry') }}</span>
              <SelectField :model-value="entryId" :aria-label="w('targetEntry')" :options="entryOptions" :disabled="!!boundEntry"
                @update:model-value="chooseEntry(String($event))" /></label>
            <div class="trigger-wizard__instance">
              <span>{{ w('instanceInfo') }}</span>
              <div v-if="versionLoading">{{ w('loadingVersion') }}</div>
              <div v-else-if="version">
                <strong>{{ version.display_version }}</strong>
                <StatusBadge :tone="runtime?.observed_state === 'running' ? 'success' : 'neutral'" with-dot>{{ runtimeState }}</StatusBadge>
                <span>{{ w('ioCounts', { inputs: inputs.length, outputs: outputs.length }) }}</span>
              </div>
              <div v-else-if="runtimeId && !loading">{{ w('versionUnavailable') }}</div>
              <div v-else>—</div>
            </div>
          </div>
          <template v-if="entryOptions && !entryOptions.length">
            <InlineMessage tone="warning" :message="w('missingEntry')" />
            <ButtonLink size="sm" :to="appPath">{{ w('viewApplication') }}</ButtonLink>
          </template>
          <InlineMessage v-if="contextNotice" tone="warning" :message="contextNotice" />
          <div v-if="!loading && !applicationsFailed && !runtimesFailed && applicationId && !runtimes.length">
            <p>{{ w('noRuntime') }}</p>
            <ButtonLink size="sm" :to="appPath">{{ w('viewApplication') }}</ButtonLink>
          </div>
          <div v-else-if="!loading && !applicationsFailed && !applications.length">
            <p>{{ w('noApplications') }}</p>
            <ButtonLink size="sm" to="/workflows/apps">{{ w('viewApplication') }}</ButtonLink>
          </div>

          <fieldset class="trigger-wizard__protocols">
            <legend>{{ w('chooseProtocol') }}</legend>
            <p v-if="loading && !capabilities" role="status">{{ common('loading') }}</p>
            <p v-else-if="!capabilitiesFailed && capabilities && !availableProtocols.length">{{ w('noProtocols') }}</p>
            <div v-if="capabilities" class="trigger-wizard__protocol-grid">
              <label v-for="item in (boundEntry?.protocol ? availableProtocols : offeredProtocols)" :key="item" class="trigger-wizard__protocol" :class="{ 'is-selected': protocol === item, 'is-unavailable': capabilitiesFailed || !availableProtocols.includes(item) }">
                <input v-model="protocol" type="radio" name="trigger-protocol" :value="item" :disabled="loading || capabilitiesFailed || !availableProtocols.includes(item)" />
                <component :is="protocolIcons[item]" :size="20" aria-hidden="true" />
                <span><strong>{{ common(item) }}</strong><small>{{ availableProtocols.includes(item) ? protocolDescription(item) : a('adapterNotRegistered') }}</small></span>
              </label>
            </div>
            <IntegrationDisclosure v-if="capabilities" :title="a('optionalProtocols')" class="trigger-wizard__protocol-extensions">
              <dl class="trigger-wizard__review">
                <div v-for="kind in ['webhook', 'mqtt-topic']" :key="kind"><dt>{{ common(kind) }}</dt><dd>{{ a(capabilities.trigger_kinds.includes(kind) ? 'extensionNoForm' : 'adapterNotRegistered') }}</dd></div>
              </dl>
              <ButtonLink v-if="canViewExtensions" size="sm" to="/custom-nodes">{{ a('viewExtensions') }}</ButtonLink>
            </IntegrationDisclosure>
          </fieldset>
        </section>

        <section v-if="(editing ? editTab === 'connection' : step === 1) && protocol" class="trigger-wizard__section" :inert="editing && (Boolean(editPending) || saving || !confirmedStopped)">
          <h2>{{ editing ? e('configuration') : w('protocol') }} · {{ common(protocol) }}</h2>
          <div v-if="editing" class="trigger-wizard__grid">
            <label class="field"><span>{{ w('bindingName') }}</span>
              <input v-model.trim="name" :maxlength="maxNameLength" required /></label>
            <label v-if="entryOptions" class="field"><span>{{ w('targetEntry') }}</span>
              <SelectField :model-value="entryId" :aria-label="w('targetEntry')" :options="entryOptions" :disabled="!!boundEntry"
                @update:model-value="chooseEntry(String($event))" /></label>
            <InlineMessage v-if="entryOptions && !entryOptions.length" tone="warning" :message="w('missingEntry')" />
          </div>
          <p v-else class="trigger-wizard__hint">{{ protocolDescription(protocol) }}</p>
          <div v-if="isPlc" class="trigger-wizard__grid">
            <label class="field"><span>{{ w('plcReader') }}</span>
              <SelectField v-model="plc.node" :options="plcReaders" :aria-label="w('plcReader')" />
              <small v-if="!plcReaders.length">{{ w('plcMissing') }}</small>
            </label>
            <label class="field"><span>{{ w('plcType') }}</span>
              <SelectField v-model="plc.type" :options="plcTypes" :aria-label="w('plcType')" />
            </label>
            <label class="field"><span>{{ w('plcPoll') }}</span><input v-model.number="plc.interval" type="number" min="1" required /></label>
            <label class="field"><span>{{ w('plcRule') }}</span><textarea v-model.trim="plc.rule" rows="3" spellcheck="false" /></label>
          </div>
          <div v-else-if="!isDirectory" class="trigger-wizard__grid">
            <label v-if="protocol === 'zeromq-topic'" class="field"><span>{{ w('endpoint') }}</span><input v-model.trim="endpoint" placeholder="tcp://127.0.0.1:5555" required /></label>
            <label class="field"><span>{{ w('timeout') }}</span><input v-model.number="timeout" type="number" min="1" step="1" required /></label>
            <label v-if="imageInputOptions.length" class="field">
              <span>{{ w('defaultImageInput') }}</span>
              <SelectField :model-value="defaultImageInput" :options="imageInputOptions" :aria-label="w('defaultImageInput')" @update:model-value="imageInput = String($event ?? '')" />
            </label>
          </div>
          <div v-else class="trigger-wizard__grid">
            <div class="trigger-wizard__directory-check">
              <label class="field"><span>{{ w('directory') }}</span><input v-model.trim="directory.path" :placeholder="w('directoryPlaceholder')" :aria-invalid="Boolean(directoryIssue)" :aria-describedby="directoryIssue ? 'trigger-directory-status' : undefined" required /></label>
              <Button size="sm" :loading="directoryChecking" :disabled="!directory.path" @click="verifyDirectory()">{{ a(directoryCheck ? 'checkDirectoryAgain' : 'checkDirectory') }}</Button>
              <small v-if="directoryIssue" id="trigger-directory-status" class="trigger-wizard__field-error" role="alert">{{ directoryIssue }}</small>
              <small v-else-if="directoryCheck?.path === directory.path">{{ a('directoryAvailable') }}</small>
            </div>
            <label class="field"><span>{{ w('pattern') }}</span><input v-model.trim="directory.pattern" required /></label>
            <label class="field"><span>{{ w('extensions') }}</span><input v-model.trim="directory.extensions" placeholder=".jpg, .png" /></label>
            <div class="trigger-wizard__checkboxes">
              <label><input v-model="directory.recursive" type="checkbox" />{{ w('recursive') }}</label>
              <label><input v-model="directory.hidden" type="checkbox" />{{ w('hidden') }}</label>
            </div>
            <template v-if="protocol === 'directory-watch'">
              <label class="field"><span>{{ w('events') }}</span><MultiSelect v-model="watchOptions.events" :options="eventOptions" :aria-label="w('events')" /></label>
              <label class="field"><span>{{ w('watchInterval') }}</span><input v-model.number="watchOptions.interval" type="number" min="1" max="3600" step="any" required /></label>
              <label class="field"><span>{{ w('eventSamples') }}</span><input v-model.number="watchOptions.samples" type="number" min="0" max="100" step="1" required /></label>
            </template>
            <template v-else>
              <label class="field"><span>{{ w('scanInterval') }}</span><input v-model.number="poll.interval" type="number" min="0.01" step="any" required /></label>
              <label class="field"><span>{{ w('stableAge') }}</span><input v-model.number="poll.stable" type="number" min="0" step="any" required /></label>
              <label class="field"><span>{{ w('batchSize') }}</span><input v-model.number="poll.batch" type="number" min="1" step="1" required /></label>
              <label class="field"><span>{{ w('sortBy') }}</span><SelectField v-model="poll.sort" :options="sortOptions" :aria-label="w('sortBy')" /></label>
              <label class="field"><span>{{ w('order') }}</span><SelectField v-model="poll.descending" :options="orderOptions" :aria-label="w('order')" /></label>
              <label class="field"><span>{{ w('dedupeBy') }}</span><SelectField v-model="poll.dedupe" :options="dedupeOptions" :aria-label="w('dedupeBy')" /></label>
              <label class="trigger-wizard__checkboxes"><input v-model="poll.checkpoint" type="checkbox" />{{ w('checkpoint') }}</label>
            </template>
          </div>
          <IntegrationDisclosure v-if="protocol === 'directory-watch'" :title="w('advancedOptions')">
            <div class="trigger-wizard__grid">
              <label class="field"><span>{{ w('watchMethod') }}</span><SelectField v-model="watchOptions.method" :options="watchMethodOptions" :aria-label="w('watchMethod')" /></label>
              <label v-if="watchOptions.method !== 'native'" class="field"><span>{{ w('pollDelay') }}</span><input v-model.number="watchOptions.delay" type="number" min="50" max="60000" step="1" required /></label>
              <label class="trigger-wizard__checkboxes"><input v-model="watchOptions.ignorePermissionDenied" type="checkbox" />{{ w('ignorePermissionDenied') }}</label>
            </div>
          </IntegrationDisclosure>
        </section>

        <section v-if="editing ? version && editTab === 'mapping' : step === 2" class="trigger-wizard__section" :inert="editing && (Boolean(editPending) || saving || !confirmedStopped)">
          <div class="trigger-wizard__section-heading">
            <h2>{{ w('mapping') }}</h2>
            <Button v-if="inputs.length" size="sm" :disabled="!rows.some(row => row.supported && !row.manual)" @click="reinfer"><RefreshCw :size="14" />{{ w('reinfer') }}</Button>
          </div>
          <p v-if="!inputs.length" class="trigger-wizard__hint">{{ w('noInputs') }}</p>
          <ResourceTable v-else :label="w('mapping')" class="trigger-wizard__mapping">
            <thead><tr><th scope="col">{{ w('targetInput') }}</th><th scope="col">{{ w('mappingType') }}</th><th scope="col">{{ w('mappingMode') }}</th><th scope="col">{{ w('mappingValue') }}</th></tr></thead>
            <tbody>
              <tr v-for="row in rows" :key="row.binding.id">
                <td><strong>{{ row.binding.name }}</strong><small v-if="row.binding.name !== row.binding.id">{{ row.binding.id }}</small></td>
                <td>{{ payloadLabel(row.binding.type) }}<small>{{ w(row.binding.required ? 'required' : 'optional') }}</small></td>
                <td><SelectField v-if="row.supported" v-model="row.draft.mode" :options="mappingOptions(row.binding)" :aria-label="w('mappingFor', { name: row.binding.name })" @update:model-value="draftChanged = true" /><span v-else>{{ w('unsupported') }}</span><small v-if="row.supported && row.manual">{{ w('manualMapping') }}</small></td>
                <td>
                  <input v-if="row.supported && row.draft.mode === 'source'" v-model="row.draft.source" :aria-label="w('sourceFor', { name: row.binding.name })" placeholder="payload.request_json" :aria-invalid="Boolean(row.issue)" />
                  <input v-else-if="row.supported && row.draft.mode === 'static'" v-model="row.draft.value" :aria-label="w('valueFor', { name: row.binding.name })" :placeholder="row.binding.type === 'value.v1' ? 'JSON' : undefined" :aria-invalid="Boolean(row.issue)" />
                  <span v-else class="trigger-wizard__hint">—</span>
                  <small v-if="row.issue" class="trigger-wizard__field-error">{{ row.issue === 'server' ? a('mappingReview') : w(row.issue) }}</small>
                </td>
              </tr>
            </tbody>
          </ResourceTable>
        </section>

        <section v-if="editing ? version && editTab === 'results' : step === 3" class="trigger-wizard__section" :inert="editing && (Boolean(editPending) || saving || !confirmedStopped)">
          <h2>{{ w('results') }}</h2>
          <div class="trigger-wizard__grid">
            <label v-if="protocol === 'directory-poll'" class="field"><span>{{ w('delivery') }}</span><SelectField v-model="pollDelivery" :options="deliveryOptions" :aria-label="w('delivery')" /></label>
            <div v-else class="trigger-wizard__instance"><span>{{ w('delivery') }}</span><div>{{ w(isDirectory || isPlc ? 'eventsOnly' : 'reply') }}</div></div>
            <label class="field"><span>{{ w('records') }}</span><SelectField v-model="recordMode" :options="recordOptions" :aria-label="w('records')" /></label>
            <label v-if="!isDirectory && !isPlc" class="trigger-wizard__checkboxes"><input v-model="returnDiagnostics" type="checkbox" />{{ w('returnDiagnostics') }}</label>
          </div>
          <fieldset v-if="resultMode !== 'event-only'" class="trigger-wizard__outputs">
            <legend>{{ w('selectOutputs') }}</legend>
            <p v-if="!outputs.length" class="trigger-wizard__hint">{{ w('noOutputs') }}</p>
            <label v-for="item in outputs" :key="item.id">
              <input v-model="selectedOutputs" type="checkbox" :value="item.id" />
              <span><strong>{{ item.name }}</strong><small v-if="item.name !== item.id">{{ item.id }}</small></span>
              <span>{{ payloadLabel(item.type) }}</span>
            </label>
          </fieldset>
          <p v-else class="trigger-wizard__hint">{{ w('eventOutputHelp') }}</p>
        </section>

        <section v-if="!editing && step === 4" class="trigger-wizard__section">
          <h2>{{ w('review') }}</h2>
          <dl class="trigger-wizard__review">
            <div><dt>{{ common('name') }}</dt><dd>{{ pending?.name || name }}</dd></div>
            <div v-if="pending?.entryId || entryId"><dt>{{ w('targetEntry') }}</dt><dd>{{ pending?.entryId || entryId }}</dd></div>
            <div v-if="appName || pending?.draft?.applicationName"><dt>{{ w('application') }}</dt><dd>{{ appName || pending?.draft?.applicationName }}</dd></div>
            <div v-if="runtime || pending?.draft?.runtimeName"><dt>{{ w('runtime') }}</dt><dd>{{ runtime?.display_name || pending?.draft?.runtimeName }}</dd></div>
            <div v-if="version || pending?.draft?.versionLabel"><dt>{{ common('version') }}</dt><dd>{{ version?.display_version || pending?.draft?.versionLabel }}</dd></div>
            <div v-if="reviewProtocol"><dt>{{ w('protocol') }}</dt><dd>{{ common(reviewProtocol) }}</dd></div>
            <div v-if="reviewProtocol === 'plc-register'"><dt>{{ w('plcReader') }}</dt><dd>{{ pending?.draft?.transport.read_node_id ?? plc.node }}</dd></div>
            <div v-else-if="reviewProtocol && reviewProtocol !== 'local-shared-memory' && reviewAddress"><dt>{{ reviewProtocol === 'zeromq-topic' ? w('endpoint') : w('directory') }}</dt><dd>{{ reviewAddress }}</dd></div>
            <div v-if="reviewProtocol && reviewProtocol !== 'plc-register' && !isDirectoryProtocol(reviewProtocol)"><dt>{{ w('timeout') }}</dt><dd>{{ pending?.draft?.timeout ?? timeout }}</dd></div>
            <div v-if="reviewProtocol === 'directory-poll'"><dt>{{ w('delivery') }}</dt><dd>{{ w((pending?.draft?.pollDelivery ?? pollDelivery) === 'event-only' ? 'eventsOnly' : 'queryRecords') }}</dd></div>
            <div v-if="version || pending?.draft"><dt>{{ w('mapping') }}</dt><dd>{{ w('mappedCount', { count: pending?.draft?.mappedCount ?? mappedInputs.length }) }}</dd></div>
            <div v-if="version || pending?.draft"><dt>{{ w('results') }}</dt><dd>{{ (pending?.draft?.outputNames ?? chosenOutputs.map(item => item.name)).join(' · ') || common('none') }}</dd></div>
            <div v-if="version || pending?.draft"><dt>{{ w('records') }}</dt><dd>{{ w(pending?.draft?.recordMode ?? recordMode) }}</dd></div>
            <div v-if="reviewProtocol && reviewProtocol !== 'plc-register' && !isDirectoryProtocol(reviewProtocol)"><dt>{{ w('returnDiagnostics') }}</dt><dd>{{ a((pending?.draft?.returnDiagnostics ?? returnDiagnostics) ? 'yes' : 'no') }}</dd></div>
            <div><dt>{{ w('statusAfterSave') }}</dt><dd><StatusBadge tone="neutral" with-dot>{{ common('disabled') }}</StatusBadge></dd></div>
            <div v-if="pending"><dt>{{ w('submittedAt') }}</dt><dd>{{ formatSystemDateTime(pending.submittedAt) }}</dd></div>
          </dl>
          <IntegrationDisclosure v-if="version && mappedInputs.length" :title="w('mapping')" :count="mappedInputs.length">
            <dl class="trigger-wizard__review">
              <div v-for="row in mappedInputs" :key="row.binding.id">
                <dt>{{ row.binding.name }}</dt><dd>{{ row.draft.mode === 'source' ? row.draft.source : row.draft.value }}</dd>
              </div>
            </dl>
          </IntegrationDisclosure>
          <IntegrationDisclosure v-if="pending" :title="common('technical')"><code>{{ pending.id }}</code></IntegrationDisclosure>
        </section>
      </template>
    </div>

    <footer class="trigger-wizard__footer">
      <Button :disabled="saving" @click="leave">{{ saved || pending ? t(boundEntry ? 'common.back' : 'triggerSources.workspace.backToList') : t('common.cancel') }}</Button>
      <Button v-if="!editing && step > 0 && !pending && !saved" :disabled="saving" @click="goTo(step - 1)">{{ w('previous') }}</Button>
      <Button v-if="saved" variant="primary" @click="emit('viewSource', saved)">{{ common('viewSource') }}</Button>
      <Button v-else-if="editing && editPending" variant="primary" :loading="saving || checking" @click="checkEdit">{{ w('checkResult') }}</Button>
      <Button v-else-if="editing" variant="primary" :loading="saving" :disabled="loading || versionLoading || directoryChecking || !canSelectInstance || !confirmedStopped || configurationConflict" @click="saveEdit(false)">{{ e('save') }}</Button>
      <Button v-else-if="pending && !saving" variant="primary" :loading="checking" @click="checkCreation">{{ w('checkResult') }}</Button>
      <Button v-else variant="primary" :loading="saving" :disabled="loading || versionLoading || directoryChecking || (step === 0 && !canSelectInstance) || (step === 1 && Boolean(directoryIssue))" @click="advance">{{ w(step === 4 ? 'save' : 'next') }}</Button>
    </footer>

    <Teleport to="body">
      <ConfirmDialog v-if="targetChange" :title="w('changeTarget')" :message="w('changeTargetHelp')" :cancel-label="t('common.cancel')" :confirm-label="w('changeTarget')" confirm-variant="primary" @cancel="targetChange = null" @confirm="confirmTargetChange" />
      <ConfirmDialog v-if="discardOpen" :title="w('discardDraft')" :message="w('discardDraftHelp')" :cancel-label="t('common.cancel')" :confirm-label="w('discardDraft')" @cancel="resolveDiscard(false)" @confirm="resolveDiscard(true)" />
      <ConfirmDialog
        v-if="ruleConflict" :title="e('rulesChanged')" :message="e('rulesCannotReuse')" size="medium" scroll-body
        :cancel-label="t('common.cancel')" :confirm-label="e(ruleChoice === 'keep' ? 'keepRules' : 'save')" confirm-variant="primary"
        @cancel="ruleConflict = null" @confirm="confirmRules"
      >
        <dl class="trigger-wizard__rule-diff">
          <div v-for="(change, key) in ruleConflict.changes" :key="key">
            <dt>{{ e(key) }}</dt><dd><span>{{ ruleValue(change.before) }}</span><span aria-hidden="true">→</span><strong>{{ ruleValue(change.after) }}</strong></dd>
          </div>
          <div><dt>{{ e('recordedCount') }}</dt><dd>{{ ruleConflict.recorded_count ?? '—' }}</dd></div>
        </dl>
        <div class="trigger-wizard__choices">
          <label><input v-model="ruleChoice" type="radio" name="scan-rule-choice" value="keep" />{{ e('keepRules') }}</label>
          <label><input v-model="ruleChoice" type="radio" name="scan-rule-choice" value="rescan" />{{ e('rescanWithRules') }}</label>
        </div>
        <InlineMessage v-if="ruleChoice === 'rescan'" tone="warning" :message="e('rescanWarning')" />
      </ConfirmDialog>
      <ConfirmDialog
        v-if="latestConfiguration" :title="e('viewLatest')" :message="e('loadLatestWarning')" size="medium" scroll-body
        :cancel-label="e('keepDraft')" :confirm-label="e('loadLatest')" confirm-variant="primary"
        @cancel="latestConfiguration = null" @confirm="loadLatestConfiguration"
      >
        <p class="trigger-wizard__hint">{{ t('workflowEditor.appDetail.fields.updatedAt') }} · {{ formatSystemDateTime(latestConfiguration.updated_at) }}</p>
        <ResourceTable :label="e('configuration')" class="trigger-wizard__comparison">
          <thead><tr><th scope="col">{{ e('configuration') }}</th><th scope="col">{{ w('currentDraft') }}</th><th scope="col">{{ w('latestSaved') }}</th></tr></thead>
          <tbody><tr v-for="field in configurationComparison" :key="field.label">
            <th scope="row">{{ field.label }}</th><td>{{ field.draft }}</td><td :class="{ 'is-changed': field.draft !== field.latest }">{{ field.latest }}</td>
          </tr></tbody>
        </ResourceTable>
        <IntegrationDisclosure :title="common('technical')">
          <pre class="trigger-wizard__config-json">{{ latestConfigurationJson }}</pre>
        </IntegrationDisclosure>
      </ConfirmDialog>
    </Teleport>
  </section>
</template>

<script setup lang='ts'>
import PageLoading from '@/shared/ui/feedback/PageLoading.vue'
import { computed, nextTick, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { Check, ChevronLeft, CircleCheck, FolderOpen, FolderSearch, Link2, Monitor, RefreshCw, TriangleAlert } from '@lucide/vue'
import { useI18n } from 'vue-i18n'
import { onBeforeRouteLeave, onBeforeRouteUpdate } from 'vue-router'

import { useProjectStore } from '@/app/stores/project.store'
import { useSessionStore } from '@/app/stores/session.store'
import { getRuntimeConfig } from '@/platform/runtime/runtime-config'
import { readStorageValue, removeStorageValue, writeStorageValue } from '@/platform/storage/browser-storage'
import { ApiError } from '@/shared/api/error'
import type { PaginatedResult } from '@/shared/api/pagination'
import { formatSystemDateTime } from '@/shared/formatters/date-time'
import Button from '@/shared/ui/components/Button.vue'
import ButtonLink from '@/shared/ui/components/ButtonLink.vue'
import ConfirmDialog from '@/shared/ui/components/ConfirmDialog.vue'
import MultiSelect from '@/shared/ui/components/MultiSelect.vue'
import SelectField from '@/shared/ui/components/Select.vue'
import ResourceTable from '@/shared/ui/data-display/ResourceTable.vue'
import StatusBadge from '@/shared/ui/data-display/StatusBadge.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import InlineMessage from '@/shared/ui/feedback/InlineMessage.vue'
import { getWorkflowAppVersion, listWorkflowApplications } from '@/workflows/workflow-editor/services/workflow-application.service'
import { getWorkflowAppRuntime, getWorkflowRuntimeRevision, listWorkflowAppRuntimes } from '@/workflows/workflow-editor/services/workflow-runtime.service'
import type { WorkflowApplicationSummary, WorkflowAppRuntime, WorkflowAppVersionDetail, WorkflowJsonObject } from '@/workflows/workflow-editor/types'
import IntegrationDisclosure from '../components/IntegrationDisclosure.vue'
import {
  checkTriggerDirectory, createWorkflowTriggerSource, getWorkflowTriggerCapabilities, getWorkflowTriggerSource, getWorkflowTriggerSourceHealth, listWorkflowTriggerSources, resolveTriggerCreation, updateTriggerConfiguration,
  type InputBindingMappingItem, type TriggerDirectoryState, type WorkflowTriggerCapabilities, type WorkflowTriggerSource,
} from '../services/trigger-source.service'
import {
  allowsStaticValue, buildWizardMapping, inferInput, isDirectoryProtocol, mappingIssue, matchesPendingTrigger,
  readPublishedBindings, supportsWizardInput, wizardProtocols,
  type MappingDraft, type PendingTriggerSave, type PublishedBinding, type WizardProtocol,
} from '../trigger-create-draft'

const props = defineProps<{ runtimeId: string; applicationId: string; editId?: string; boundEntry?: { id: string; protocol: string; readers?: string[] } }>()
const emit = defineEmits<{ cancel: []; created: [source: WorkflowTriggerSource]; viewSource: [source: WorkflowTriggerSource] }>()
const { t } = useI18n()
const projectStore = useProjectStore()
const sessionStore = useSessionStore()
const canViewExtensions = computed(() => getRuntimeConfig().features.customNodeManagement && sessionStore.hasScopes(['workflows:read']))
const project = computed(() => projectStore.selectedProjectId)
const editing = computed(() => Boolean(props.editId))
const original = ref<WorkflowTriggerSource | null>(null)
const isRebinding = computed(() => original.value?.runtime_reference_state === 'missing')
const confirmedStopped = ref(false)
const editTab = ref<'connection' | 'mapping' | 'results'>('connection')
const configurationConflict = ref(false)
const latestConfiguration = ref<WorkflowTriggerSource | null>(null)
const editPending = ref<string | null>(null)
const ruleConflict = ref<{ changes: Record<string, { before: unknown; after: unknown }>; recorded_count?: number } | null>(null)
const ruleChoice = ref<'keep' | 'rescan'>('keep')
const originalMappings = new Map<string, { item: InputBindingMappingItem; draft: MappingDraft }>()
const latestConfigurationJson = computed(() => {
  const source = latestConfiguration.value
  return source ? JSON.stringify({
    transport_config: source.transport_config, input_binding_mapping: source.input_binding_mapping,
    result_mapping: source.result_mapping, default_execution_metadata: source.default_execution_metadata,
  }, null, 2) : ''
})
const configurationComparison = computed(() => {
  const latest = latestConfiguration.value
  if (!latest) return []
  const text = (value: unknown) => value === undefined || value === null || value === '' ? '—' : String(value)
  const primaryField = latest.trigger_kind === 'plc-register'
    ? { label: w('plcReader'), draft: plc.node, latest: text(latest.transport_config.read_node_id) }
    : latest.trigger_kind === 'zeromq-topic'
    ? { label: w('endpoint'), draft: endpoint.value, latest: text(latest.transport_config.bind_endpoint) }
    : { label: w('directory'), draft: directory.path, latest: text(latest.transport_config.directory_path) }
  return [
    { label: common('name'), draft: name.value, latest: latest.display_name },
    ...(latest.trigger_kind === 'local-shared-memory' ? [] : [primaryField]),
    ...(isDirectory.value || isPlc.value ? [] : [{ label: w('timeout'), draft: text(timeout.value), latest: text(latest.reply_timeout_seconds) }]),
    { label: w('mapping'), draft: String(mappedInputs.value.length), latest: String(Object.keys(latest.input_binding_mapping).length) },
    { label: w('results'), draft: String(chosenOutputs.value.length), latest: String(latest.result_mapping.result_bindings.length) },
  ]
})
const pendingKey = computed(() => `amvision.trigger-create.${encodeURIComponent(sessionStore.currentUser?.principal_id || '')}.${encodeURIComponent(project.value)}${props.boundEntry ? '.' + [props.applicationId, props.runtimeId, props.boundEntry.id, props.boundEntry.protocol].map(encodeURIComponent).join('/') : ''}`)
const editPendingKey = computed(() => `${pendingKey.value}.edit.${encodeURIComponent(props.editId || '')}`)

const stages = ['associate', 'protocol', 'mapping', 'results', 'confirm'] as const
const protocolIcons = { 'plc-register': Link2, 'zeromq-topic': Link2, 'local-shared-memory': Monitor, 'directory-watch': FolderOpen, 'directory-poll': FolderSearch }
const step = ref(0)
const body = ref<HTMLElement>()
const loading = ref(false)
const versionLoading = ref(false)
const saving = ref(false)
const checking = ref(false)
const targetChange = ref<{ field: 'application' | 'runtime'; value: string } | null>(null)
const draftChanged = ref(false)
const discardOpen = ref(false)
let discardDecision: ((approved: boolean) => void) | undefined
const errorMessage = ref<string | null>(null)
const contextNotice = ref('')
const recoveryMessage = ref('')
const saved = ref<WorkflowTriggerSource | null>(null)
const pending = ref<PendingTriggerSave | null>(null)
const checkedCreation = ref<PendingTriggerSave | null>(null)
const creationCheckedAt = ref('')
const creationNotFound = ref('')
const creationRemoved = ref(false)
let contextLoad = 0
let versionLoad = 0

const applications = ref<WorkflowApplicationSummary[]>([])
const runtimes = ref<WorkflowAppRuntime[]>([])
const applicationId = ref('')
const runtimeId = ref('')
const revisionId = ref('')
const version = ref<WorkflowAppVersionDetail | null>(null)
const capabilities = ref<WorkflowTriggerCapabilities | null>(null)
const applicationsFailed = ref(false)
const capabilitiesFailed = ref(false)
const runtimesFailed = ref(false)
const offeredProtocols = computed(() => wizardProtocols.filter(kind => kind !== 'plc-register' || props.boundEntry))
const availableProtocols = computed(() => offeredProtocols.value.filter(kind => capabilities.value?.trigger_kinds.includes(kind)
  && (!props.boundEntry?.protocol || props.boundEntry.protocol === kind)))
const protocol = ref<WizardProtocol | null>(null)
const maxNameLength = 120
const nameSuffix = ' trigger'
const nameOverride = ref<string | null>(null)
const endpoint = ref('tcp://127.0.0.1:5555')
const timeout = ref(30)
const imageInput = ref('')
const directory = reactive({ path: '', pattern: '*', extensions: '', recursive: false, hidden: false })
const directoryChecking = ref(false)
const directoryCheck = ref<{ path: string; state: TriggerDirectoryState } | null>(null)
const directoryIssue = computed(() => {
  const result = directoryCheck.value
  return result && result.path === directory.path && result.state !== 'available' ? a(`directory_${result.state}`) : ''
})
const watchOptions = reactive({
  events: ['created', 'modified', 'deleted'], interval: 3, samples: 10,
  method: 'auto', delay: 300, ignorePermissionDenied: false,
})
const poll = reactive({ interval: 1, stable: 1, batch: 1, sort: 'modified_time', descending: false, dedupe: 'path', checkpoint: true })
const pollDelivery = ref<'event-only' | 'accepted-then-query'>('event-only')
const recordMode = ref<'none' | 'minimal' | 'full'>('none')
const originalRecordMode = ref(recordMode.value)
const returnDiagnostics = ref(false)
const originalReturnDiagnostics = ref(false)
const mappingDrafts = reactive(new Map<string, MappingDraft>())
const automaticMappings = new Map<string, MappingDraft>()
const rejectedMappings = ref<Record<string, string>>({})
const selectedOutputs = ref<string[]>([])
const runtime = computed(() => runtimes.value.find(item => item.workflow_runtime_id === runtimeId.value))
const appName = computed(() => applications.value.find(item => item.application_id === applicationId.value)?.display_name
  ?? (isRebinding.value ? '' : original.value?.application_summary?.display_name) ?? '')
const name = computed({
  get() {
    if (nameOverride.value !== null) return nameOverride.value
    if (editing.value || !applicationId.value) return ''
    const applicationName = appName.value.trim() || applicationId.value
    const prefix = applicationName.slice(0, maxNameLength - nameSuffix.length).replace(/[\uD800-\uDBFF]$/, '').trimEnd()
    return prefix + nameSuffix
  },
  set(value: string) { nameOverride.value = value },
})
const appPath = computed(() => applicationId.value ? `/workflows/apps/${encodeURIComponent(applicationId.value)}` : '/workflows/apps')
const instanceTitle = computed(() => [appName.value, runtime.value?.display_name, protocol.value && common(protocol.value)].filter(Boolean).join(' · '))
const runtimeState = computed(() => {
  const state = runtime.value?.observed_state
  return state ? common(state) : common('unavailable')
})
const plc = reactive({ node: '', type: 'uint16', interval: 200, rule: '{"operator":"eq","expected_value":1}' })
const plcTypes = ['bool', 'int16', 'uint16', 'int32', 'uint32', 'float32', 'float64'].map(value => ({ value, label: value }))
const plcReaders = computed(() => {
  const nodes = version.value?.template?.nodes
  if (!Array.isArray(nodes)) return []
  return nodes.flatMap(n => {
    if (!n || typeof n !== 'object' || Array.isArray(n) || n.enabled === false || typeof n.node_id !== 'string'
      || !props.boundEntry?.readers?.includes(n.node_id)) return []
    return [{ value: n.node_id, label: n.node_id }]
  })
})
const isPlc = computed(() => protocol.value === 'plc-register')
const isDirectory = computed(() => Boolean(protocol.value && isDirectoryProtocol(protocol.value)))
const resultMode = computed(() => isPlc.value ? 'event-only' : !isDirectory.value ? 'sync-reply' : protocol.value === 'directory-watch' ? 'event-only' : pollDelivery.value)
const applicationOptions = computed(() => applications.value.map(item => ({ value: item.application_id, label: item.display_name || item.application_id })))
const runtimeOptions = computed(() => runtimes.value.map(item => ({ value: item.workflow_runtime_id, label: item.display_name || item.workflow_runtime_id })))
const entryId = ref('')
const entryOptions = computed(() => {
  const routes = version.value?.contract.entry_routes_v2
  if (!Array.isArray(routes)) return props.boundEntry ? [] : null
  return routes.flatMap(route => {
    if (!route || typeof route !== 'object' || Array.isArray(route)
      || typeof route.entry_id !== 'string' || route.kind !== 'trigger'
      || (props.boundEntry && route.entry_id !== props.boundEntry.id)
      || (route.protocol && route.protocol !== protocol.value)) return []
    const value = route.entry_id
    const label = [route.display_name || value, route.group_name, route.display_name !== value && value]
      .filter(Boolean).join(' · ')
    return [{ value, label }]
  })
})
function chooseEntry(value: string) {
  if (entryId.value === value) return
  entryId.value = value
  imageInput.value = ''
  selectedOutputs.value = []
  rejectedMappings.value = {}
  draftChanged.value = true
}
const inputs = computed(() => version.value ? readPublishedBindings(version.value, 'inputs', entryId.value) : [])
const outputs = computed(() => version.value ? readPublishedBindings(version.value, 'outputs', entryId.value) : [])
const imageInputOptions = computed(() => {
  const kind = protocol.value
  const options = kind ? inputs.value.filter(binding => binding.type === 'image-ref.v1' && supportsWizardInput(kind, binding, capabilities.value))
    .map(binding => ({ value: binding.id, label: binding.name, disabled: false })) : []
  const previous = imageInput.value
  if (editing.value && !isRebinding.value && options.length && previous && !options.some(option => option.value === previous)) {
    options.push({ value: previous, label: previous, disabled: true })
  }
  return options
})
const defaultImageInput = computed(() => imageInputOptions.value.find(option => option.value === imageInput.value)?.value
  ?? imageInputOptions.value.find(option => option.value === 'request_image_ref')?.value
  ?? imageInputOptions.value[0]?.value ?? '')
const canSelectInstance = computed(() => !applicationsFailed.value && !capabilitiesFailed.value && !runtimesFailed.value
  && (!props.boundEntry || (entryId.value === props.boundEntry.id && runtimeId.value === props.runtimeId
    && applicationId.value === props.applicationId && runtime.value?.application_id === props.applicationId))
  && (!entryOptions.value || entryOptions.value.some(item => item.value === entryId.value))
  && Boolean(runtime.value && version.value && protocol.value && availableProtocols.value.includes(protocol.value)))
const chosenOutputs = computed(() => resultMode.value === 'event-only' ? [] : outputs.value.filter(item => selectedOutputs.value.includes(item.id)))
const reviewProtocol = computed(() => pending.value?.kind || protocol.value)
const reviewAddress = computed(() => reviewProtocol.value === 'zeromq-topic'
  ? pending.value?.draft?.transport.bind_endpoint ?? endpoint.value
  : pending.value?.draft?.transport.directory_path ?? directory.path)
const rows = computed(() => {
  const kind = protocol.value
  if (!kind) return []
  return inputs.value.map(binding => {
    const key = draftKey(kind, binding)
    const draft = mappingDrafts.get(key) ?? inferInput(kind, binding)
    const supported = supportsWizardInput(kind, binding, capabilities.value)
    const rejected = rejectedMappings.value[binding.id] === JSON.stringify(draft)
    return { binding, draft, supported, manual: isManualMapping(key, draft), issue: mappingIssue(binding, draft, supported) || (rejected ? 'server' : null) }
  })
})
const mappedInputs = computed(() => rows.value.filter(row => row.supported && !row.issue && row.draft.mode !== 'skip'))
const hasDraft = computed(() => !saved.value && !pending.value && !editPending.value && draftChanged.value)

const eventOptions = computed(() => ['created', 'modified', 'deleted'].map(value => ({ value, label: w(value) })))
const watchMethodOptions = computed(() => ['auto', 'native', 'polling'].map(value => ({ value, label: w(`watchMethod_${value}`) })))
const sortOptions = computed(() => [{ value: 'modified_time', label: w('modifiedTime') }, { value: 'name', label: w('fileName') }])
const orderOptions = computed(() => [{ value: false, label: w('ascending') }, { value: true, label: w('descending') }])
const dedupeOptions = computed(() => [{ value: 'path', label: w('filePath') }, { value: 'file_name', label: w('fileName') }, { value: 'file_name_and_size', label: w('fileNameSize') }])
const deliveryOptions = computed(() => [{ value: 'event-only', label: w('eventsOnly') }, { value: 'accepted-then-query', label: w('queryRecords') }])
const recordOptions = computed(() => ['none', 'minimal', 'full'].map(value => ({ value, label: w(value), disabled: value === 'none' && resultMode.value === 'accepted-then-query' })))

function w(key: string, values: Record<string, string | number> = {}): string {
  return t(`triggerSources.wizard.${key}`, values)
}

function e(key: string): string {
  return t(`triggerSources.configuration.${key}`)
}

function a(key: string, values: Record<string, string> = {}): string {
  return t(`triggerSources.aftercare.${key}`, values)
}

async function verifyDirectory(): Promise<boolean> {
  const path = directory.path
  const projectId = project.value
  if (!path || !projectId || directoryChecking.value) return false
  directoryChecking.value = true
  try {
    const result = await checkTriggerDirectory(projectId, path, AbortSignal.timeout(10000))
    if (path === directory.path && project.value === projectId) {
      directoryCheck.value = { path, state: result.state }
      return result.state === 'available'
    }
  } catch {
    if (path === directory.path && project.value === projectId) directoryCheck.value = { path, state: 'unavailable' }
  } finally {
    directoryChecking.value = false
  }
  return false
}

function ruleValue(value: unknown): string {
  if (typeof value === 'boolean') return e(value ? 'yes' : 'no')
  if (Array.isArray(value)) return value.join(', ') || e('anyExtension')
  if (value === 'path' || value === 'file_name' || value === 'file_name_and_size') {
    return w({ path: 'filePath', file_name: 'fileName', file_name_and_size: 'fileNameSize' }[value])
  }
  return value == null ? '—' : String(value)
}

function showRejectedMappings(issues: { binding_id?: string }[]): void {
  const ids = new Set(issues.map(issue => issue.binding_id).filter(Boolean))
  rejectedMappings.value = Object.fromEntries(rows.value
    .filter(row => ids.has(row.binding.id))
    .map(row => [row.binding.id, JSON.stringify(row.draft)]))
  if (editing.value) editTab.value = 'mapping'
  else goTo(2)
  errorMessage.value = w('mappingRejected', { bindings: [...ids].join(' · ') })
  void nextTick(() => body.value?.querySelector<HTMLElement>('input[aria-invalid="true"]')?.focus())
}

function common(key: string | null): string {
  return key ? t(`triggerSources.workspace.${key}`) : '—'
}

function payloadLabel(type: string): string {
  const key = { 'image-ref.v1': 'imageRef', 'value.v1': 'jsonValue', 'text.v1': 'textValue' }[type]
  return key ? w(key) : type
}

function protocolDescription(kind: WizardProtocol): string {
  if (kind === 'plc-register') return w('plcHelp')
  if (kind === 'zeromq-topic') return w(capabilities.value?.zeromq_image_ref ? 'zeromqHelp' : 'zeromqDataHelp')
  return w({ 'local-shared-memory': 'sharedHelp', 'directory-watch': 'watchHelp', 'directory-poll': 'pollHelp' }[kind])
}

function draftKey(kind: WizardProtocol, binding: PublishedBinding): string {
  return JSON.stringify([applicationId.value, entryId.value, kind, binding.id, binding.type])
}

function mappingOptions(binding: PublishedBinding) {
  return [
    { value: 'source', label: w('source') },
    ...(allowsStaticValue(binding) ? [{ value: 'static', label: w('fixedValue') }] : []),
    ...(!binding.required ? [{ value: 'skip', label: w('skip') }] : []),
  ]
}

function syncDrafts(): void {
  const kind = protocol.value
  if (!kind) return
  for (const binding of inputs.value) {
    const key = draftKey(kind, binding)
    const existing = mappingDrafts.get(key)
    if (!existing || !isManualMapping(key, existing)) setAutomaticMapping(key, inferInput(kind, binding))
  }
}

function setAutomaticMapping(key: string, draft: MappingDraft): void {
  automaticMappings.set(key, draft)
  mappingDrafts.set(key, { ...draft })
}

function isManualMapping(key: string, draft: MappingDraft): boolean {
  const automatic = automaticMappings.get(key)
  return !automatic || automatic.mode !== draft.mode || automatic.source !== draft.source || automatic.value !== draft.value
}

function savedMappingDraft(binding: PublishedBinding, item: InputBindingMappingItem): MappingDraft {
  if (typeof item.source === 'string' && item.source.trim()) return { mode: 'source', source: item.source, value: '' }
  const value = item.value
  if (value !== undefined) {
    const key = binding.type === 'text.v1' ? 'text' : 'value'
    const raw = value && typeof value === 'object' && key in value ? (value as Record<string, unknown>)[key] : value
    return { mode: 'static', source: '', value: key === 'text' ? String(raw ?? '') : JSON.stringify(raw) ?? '' }
  }
  return { mode: 'skip', source: '', value: '' }
}

function stoppedForEdit(source: WorkflowTriggerSource, health: Awaited<ReturnType<typeof getWorkflowTriggerSourceHealth>>): boolean {
  return !source.enabled && !health.enabled && health.desired_state === 'stopped' && health.observed_state === 'stopped'
    && health.health_summary.adapter_running === false && health.health_summary.supervisor.managed !== true
}

function loadTransportForm(config: WorkflowJsonObject): void {
  const strings = (value: unknown): string[] => Array.isArray(value) ? value.filter(item => typeof item === 'string') : []
  const number = (value: unknown, fallback: number): number => typeof value === 'number' ? value : fallback
  const string = (value: unknown, fallback: string): string => typeof value === 'string' ? value : fallback
  if (config.read_node_id) {
    plc.node = string(config.read_node_id, '')
    plc.type = string(config.data_type, 'uint16')
    plc.interval = number(config.poll_interval_ms, 200)
  }
  endpoint.value = string(config.bind_endpoint, '')
  imageInput.value = string(config.default_input_binding, editing.value && !isRebinding.value ? 'request_image_ref' : '')
  Object.assign(directory, {
    path: string(config.directory_path, ''), pattern: string(config.glob_pattern, '*'),
    extensions: strings(config.extensions).join(', '), recursive: config.recursive === true, hidden: config.include_hidden === true,
  })
  Object.assign(watchOptions, {
    events: config.event_types === undefined ? ['created', 'modified', 'deleted'] : strings(config.event_types),
    interval: number(config.min_trigger_interval_seconds, 3), samples: number(config.event_sample_limit, 10),
    method: config.force_polling === true ? 'polling' : config.force_polling === false ? 'native' : 'auto',
    delay: number(config.poll_delay_ms, 300), ignorePermissionDenied: config.ignore_permission_denied === true,
  })
  Object.assign(poll, {
    interval: number(config.scan_interval_seconds, 1), stable: number(config.min_stable_age_seconds, 1),
    batch: number(config.batch_size, 1), sort: string(config.sort_by, 'modified_time'), descending: config.descending === true,
    dedupe: string(config.dedupe_by, 'path'), checkpoint: config.persist_checkpoint !== false,
  })
}

async function loadEdit(): Promise<void> {
  const id = props.editId
  const projectId = project.value
  if (!id || !projectId) return
  const ticket = ++contextLoad
  loading.value = true
  errorMessage.value = null
  contextNotice.value = ''
  confirmedStopped.value = false
  try {
    const [source, health, available] = await Promise.all([
      getWorkflowTriggerSource(id, AbortSignal.timeout(10000)),
      getWorkflowTriggerSourceHealth(id, AbortSignal.timeout(10000)),
      getWorkflowTriggerCapabilities(projectId),
    ])
    if (ticket !== contextLoad || project.value !== projectId) return
    if (source.project_id !== projectId || (props.boundEntry && (source.workflow_runtime_id !== props.runtimeId
      || source.entry_id !== props.boundEntry.id))) throw new Error(e('loadFailed'))
    if (!wizardProtocols.includes(source.trigger_kind as WizardProtocol)) throw new Error(w('protocolChanged'))
    const missingRuntime = source.runtime_reference_state === 'missing'
    const selectedRuntime = missingRuntime ? null : await getWorkflowAppRuntime(source.workflow_runtime_id)
    if (ticket !== contextLoad || project.value !== projectId) return
    if (selectedRuntime && selectedRuntime.project_id !== projectId) throw new Error(e('loadFailed'))
    capabilities.value = available
    original.value = source
    editTab.value = 'connection'
    confirmedStopped.value = stoppedForEdit(source, health)
    configurationConflict.value = false
    rejectedMappings.value = {}
    name.value = source.display_name
    entryId.value = source.entry_id || ''
    runtimeId.value = selectedRuntime?.workflow_runtime_id ?? ''
    applicationId.value = selectedRuntime?.application_id ?? ''
    runtimes.value = selectedRuntime ? [selectedRuntime] : []
    protocol.value = source.trigger_kind as WizardProtocol
    timeout.value = source.reply_timeout_seconds ?? 30
    loadTransportForm(source.transport_config)
    if (isPlc.value) plc.rule = JSON.stringify(source.match_rule)
    pollDelivery.value = source.result_mode === 'accepted-then-query' ? 'accepted-then-query' : 'event-only'
    const record = source.default_execution_metadata.workflow_run_record_mode
    recordMode.value = record === 'full' || record === 'minimal' ? record : pollDelivery.value === 'accepted-then-query' ? 'minimal' : 'none'
    originalRecordMode.value = recordMode.value
    returnDiagnostics.value = source.default_execution_metadata.return_timing_metadata_enabled === true
      || source.default_execution_metadata.return_node_timings_enabled === true
    originalReturnDiagnostics.value = returnDiagnostics.value
    selectedOutputs.value = [...source.result_mapping.result_bindings]
    mappingDrafts.clear()
    automaticMappings.clear()
    originalMappings.clear()
    if (missingRuntime) {
      const candidates = await readAll(offset => listWorkflowApplications(projectId, { offset, limit: 100 }), () => ticket === contextLoad)
      if (ticket !== contextLoad || project.value !== projectId) return
      applications.value = candidates
      contextNotice.value = a('runtimeMissingHint')
      draftChanged.value = false
      return
    }
    await loadVersion()
    if (ticket !== contextLoad || project.value !== projectId) return
    for (const binding of inputs.value) {
      const key = draftKey(protocol.value, binding)
      const item = source.input_binding_mapping[binding.id]
      if (item) {
        const draft = savedMappingDraft(binding, item)
        originalMappings.set(key, { item, draft })
        automaticMappings.delete(key)
        mappingDrafts.set(key, { ...draft })
      } else if (!binding.required) {
        automaticMappings.delete(key)
        mappingDrafts.set(key, { mode: 'skip', source: '', value: '' })
      }
    }
    if (!confirmedStopped.value) contextNotice.value = e('stopFirst')
    else if (!availableProtocols.value.includes(protocol.value)) contextNotice.value = w('protocolChanged')
    else if (source.metadata.validated_workflow_runtime_revision_id && revisionId.value
      && source.metadata.validated_workflow_runtime_revision_id !== revisionId.value) contextNotice.value = w('versionChanged')
    draftChanged.value = false
  } catch (error) {
    if (ticket === contextLoad) errorMessage.value = error instanceof ApiError ? error.message : e('loadFailed')
  } finally {
    if (ticket === contextLoad) loading.value = false
  }
}

async function viewLatestConfiguration(): Promise<void> {
  if (!original.value || checking.value) return
  checking.value = true
  try {
    const latest = await getWorkflowTriggerSource(original.value.trigger_source_id, AbortSignal.timeout(10000))
    if (latest.project_id === project.value) latestConfiguration.value = latest
  } catch {
    errorMessage.value = e('loadFailed')
  } finally {
    checking.value = false
  }
}

function loadLatestConfiguration(): void {
  latestConfiguration.value = null
  void loadEdit()
}

function setEditPending(value: string | null, key = editPendingKey.value): void {
  if (key === editPendingKey.value) editPending.value = value
  try {
    if (value) writeStorageValue(key, value, 'sessionStorage')
    else removeStorageValue(key, 'sessionStorage')
  } catch {
    // 当前页仍可回查原请求。
  }
}

function confirmRules(): void {
  ruleConflict.value = null
  if (ruleChoice.value === 'rescan') void saveEdit(true)
  else if (original.value) {
    draftChanged.value = false
    emit('viewSource', original.value)
  }
}

function editTransport(kind: WizardProtocol, source: WorkflowTriggerSource): WorkflowJsonObject {
  return { ...source.transport_config, ...buildTransport(kind) }
}

function diagnosticsMetadata(enabled: boolean): WorkflowJsonObject {
  return { return_timing_metadata_enabled: enabled, return_node_timings_enabled: enabled }
}

async function saveEdit(rescan: boolean): Promise<void> {
  const source = original.value
  const kind = protocol.value
  if (!source || !kind || !revisionId.value || !canSelectInstance.value || !confirmedStopped.value || directoryChecking.value
    || configurationConflict.value || editPending.value || saving.value || !sessionStore.hasScopes(['workflows:write'])) return
  const issue = protocolIssue()
  if (!name.value || issue || rows.value.some(row => row.issue)) {
    editTab.value = name.value && !issue ? 'mapping' : 'connection'
    errorMessage.value = !name.value ? e('nameRequired') : w(issue || 'fixMappings')
    body.value?.scrollTo({ top: 0 })
    return
  }
  if (isDirectory.value && directory.path !== source.transport_config.directory_path
    && (directoryCheck.value?.path !== directory.path || directoryCheck.value.state !== 'available') && !await verifyDirectory()) {
    editTab.value = 'connection'
    return
  }
  const id = crypto.randomUUID()
  const key = editPendingKey.value
  const mappings = Object.fromEntries(mappedInputs.value.map(row => {
    const previous = originalMappings.get(draftKey(kind, row.binding))
    const unchanged = previous && (!previous.item.payload_type_id || previous.item.payload_type_id === row.binding.type)
      && previous.draft.mode === row.draft.mode && previous.draft.source === row.draft.source && previous.draft.value === row.draft.value
    return [row.binding.id, unchanged ? previous.item : buildWizardMapping(row.binding, row.draft)]
  }))
  saving.value = true
  errorMessage.value = null
  contextNotice.value = ''
  recoveryMessage.value = ''
  setEditPending(id)
  try {
    const updated = await updateTriggerConfiguration(source.trigger_source_id, {
      expected_updated_at: source.updated_at, expected_runtime_revision_id: revisionId.value, operation_id: id,
      ...(isRebinding.value ? { workflow_runtime_id: runtimeId.value } : {}),
      display_name: name.value, entry_id: entryId.value || null, transport_config: editTransport(kind, source), input_binding_mapping: mappings,
      result_mapping: { ...source.result_mapping, result_bindings: chosenOutputs.value.map(item => item.id) },
      default_execution_metadata: {
        ...source.default_execution_metadata,
        ...(recordMode.value === originalRecordMode.value ? {} : { workflow_run_record_mode: recordMode.value }),
        ...(returnDiagnostics.value === originalReturnDiagnostics.value ? {} : diagnosticsMetadata(returnDiagnostics.value)),
      },
      ...(isPlc.value ? { match_rule: JSON.parse(plc.rule) } : {}),
      result_mode: resultMode.value, reply_timeout_seconds: isDirectory.value || isPlc.value ? null : timeout.value,
      rescan_confirmed: rescan,
    }, AbortSignal.timeout(15000))
    if (updated.metadata.configuration_operation_id === id) {
      setEditPending(null, key)
      if (key === editPendingKey.value) {
        draftChanged.value = false
        emit('viewSource', updated)
      }
    }
  } catch (error) {
    if (!(error instanceof ApiError) || error.status < 400 || error.status >= 500 || [408, 429].includes(error.status)) return
    setEditPending(null, key)
    if (key !== editPendingKey.value) return
    const details = error.details as ({ reason?: string; mapping_issues?: { binding_id?: string }[] } & NonNullable<typeof ruleConflict.value>) | undefined
    if (details?.reason === 'directory_poll_rules_changed' && details.changes) {
      ruleChoice.value = 'keep'
      ruleConflict.value = details
    } else if (details?.reason === 'trigger_configuration_changed') {
      configurationConflict.value = true
      body.value?.scrollTo({ top: 0 })
    } else if (details?.reason === 'trigger_runtime_revision_changed') {
      await loadVersion()
      if (version.value) {
        editTab.value = 'mapping'
        contextNotice.value = w('versionChanged')
      }
    } else if (details?.mapping_issues?.length) {
      showRejectedMappings(details.mapping_issues)
    } else {
      if (details?.reason === 'trigger_source_not_confirmed_stopped') confirmedStopped.value = false
      errorMessage.value = error.message.replaceAll('契约', '输入输出定义') || w('saveFailed')
      body.value?.scrollTo({ top: 0 })
    }
  } finally {
    if (key === editPendingKey.value) saving.value = false
  }
}

async function checkEdit(): Promise<void> {
  const id = props.editId
  const operation = editPending.value
  const key = editPendingKey.value
  if (!id || !operation || checking.value) return
  checking.value = true
  try {
    const source = await getWorkflowTriggerSource(id, AbortSignal.timeout(10000))
    if (key !== editPendingKey.value) return
    if (source.metadata.configuration_operation_id === operation) {
      setEditPending(null, key)
      draftChanged.value = false
      emit('viewSource', source)
    } else {
      recoveryMessage.value = e('resultUnconfirmed')
    }
  } catch {
    if (key === editPendingKey.value) recoveryMessage.value = w('queryFailed')
  } finally {
    if (key === editPendingKey.value) checking.value = false
  }
}

function reinfer(): void {
  const kind = protocol.value
  if (!kind) return
  for (const { binding, supported, manual } of rows.value) {
    if (supported && !manual) setAutomaticMapping(draftKey(kind, binding), inferInput(kind, binding))
  }
  errorMessage.value = null
}

async function readAll<T>(load: (offset: number) => Promise<PaginatedResult<T>>, current: () => boolean): Promise<T[]> {
  const items: T[] = []
  let offset = 0
  while (current()) {
    const page = await load(offset)
    items.push(...page.items)
    const next = page.pagination.nextOffset
    if (!page.pagination.hasMore || next === null || next <= offset) break
    offset = next
  }
  return items
}

async function loadRuntimes(appId: string, preferredId: string, ticket: number): Promise<void> {
  const projectId = project.value
  const result = appId
    ? await readAll(offset => listWorkflowAppRuntimes({ projectId, applicationId: appId, offset, limit: 100 }), () => ticket === contextLoad)
    : []
  if (ticket !== contextLoad) return
  runtimes.value = result
  runtimeId.value = preferredId
    ? result.find(item => item.workflow_runtime_id === preferredId)?.workflow_runtime_id ?? ''
    : isRebinding.value ? '' : result[0]?.workflow_runtime_id ?? ''
  if (preferredId && !runtimeId.value) contextNotice.value = w('linkedRuntimeUnavailable')
  await loadVersion()
}

async function refreshContext(initial = false): Promise<void> {
  if (!project.value || pending.value || saved.value || saving.value) return
  const projectId = project.value
  const previousRevision = revisionId.value
  const ticket = ++contextLoad
  loading.value = true
  errorMessage.value = null
  contextNotice.value = ''
  try {
    const [available, apps] = await Promise.allSettled([
      getWorkflowTriggerCapabilities(projectId),
      readAll(offset => listWorkflowApplications(projectId, { offset, limit: 100 }), () => ticket === contextLoad),
    ])
    if (ticket !== contextLoad) return
    capabilitiesFailed.value = available.status === 'rejected'
    applicationsFailed.value = apps.status === 'rejected'
    if (available.status === 'fulfilled') {
      capabilities.value = available.value
      if (!protocol.value || !availableProtocols.value.includes(protocol.value)) protocol.value = availableProtocols.value[0] ?? null
    }
    if (apps.status === 'rejected') {
      errorMessage.value = w(capabilitiesFailed.value ? 'contextFailed' : 'applicationsFailed')
      return
    }
    if (capabilitiesFailed.value) errorMessage.value = w('capabilitiesFailed')
    applications.value = apps.value
    let preferredApp = initial ? props.applicationId : applicationId.value
    const preferredRuntime = initial ? props.runtimeId : runtimeId.value
    if (preferredRuntime && !preferredApp) {
      try {
        const linkedRuntime = await getWorkflowAppRuntime(preferredRuntime)
        if (linkedRuntime.project_id === projectId) preferredApp = linkedRuntime.application_id
      } catch {
        // 实例已不可读取时在关联步骤提示，保留用户从应用进入的上下文。
      }
    }
    if (ticket !== contextLoad) return
    if (preferredApp && !apps.value.some(item => item.application_id === preferredApp)) {
      contextNotice.value = w('linkedApplicationUnavailable')
      applicationId.value = ''
    } else {
      applicationId.value = preferredApp || (preferredRuntime ? '' : apps.value[0]?.application_id ?? '')
      if (preferredRuntime && !applicationId.value) contextNotice.value = w('linkedRuntimeUnavailable')
    }
    await loadRuntimes(applicationId.value, preferredRuntime, ticket)
    if (ticket === contextLoad) runtimesFailed.value = false
    if (ticket === contextLoad && previousRevision && revisionId.value && previousRevision !== revisionId.value) {
      contextNotice.value = w('versionChanged')
    }
  } catch {
    if (ticket === contextLoad) {
      runtimesFailed.value = true
      errorMessage.value ||= w('runtimesFailed')
    }
  } finally {
    if (ticket === contextLoad) loading.value = false
  }
}

function requestTargetChange(field: 'application' | 'runtime', value: unknown): void {
  const id = typeof value === 'string' ? value : ''
  if (id === (field === 'application' ? applicationId.value : runtimeId.value)) return
  if (rows.value.some(row => row.manual) || selectedOutputs.value.length) {
    targetChange.value = { field, value: id }
  } else if (field === 'application') void changeApplication(id)
  else void changeRuntime(id)
}

function confirmTargetChange(): void {
  const change = targetChange.value
  targetChange.value = null
  if (change?.field === 'application') void changeApplication(change.value)
  else if (change) void changeRuntime(change.value)
}

async function changeApplication(nextApp: string): Promise<void> {
  draftChanged.value = true
  selectedOutputs.value = []
  applicationId.value = nextApp
  runtimeId.value = ''
  runtimes.value = []
  version.value = null
  revisionId.value = ''
  const ticket = ++contextLoad
  ++versionLoad
  versionLoading.value = false
  runtimesFailed.value = false
  loading.value = true
  errorMessage.value = capabilitiesFailed.value ? w('capabilitiesFailed') : null
  contextNotice.value = ''
  try {
    await loadRuntimes(applicationId.value, '', ticket)
  } catch {
    if (ticket === contextLoad) {
      runtimesFailed.value = true
      errorMessage.value ||= w('runtimesFailed')
    }
  } finally {
    if (ticket === contextLoad) loading.value = false
  }
}

async function changeRuntime(selectedId: string): Promise<void> {
  draftChanged.value = true
  runtimeId.value = selectedId
  contextNotice.value = ''
  errorMessage.value = capabilitiesFailed.value ? w('capabilitiesFailed') : null
  await loadVersion()
  const source = original.value
  const kind = protocol.value
  if (selectedId === runtimeId.value && isRebinding.value && source && kind && version.value) {
    for (const binding of inputs.value) {
      const item = source.input_binding_mapping[binding.id]
      if (!item || (item.payload_type_id && item.payload_type_id !== binding.type)) continue
      const key = draftKey(kind, binding)
      if (originalMappings.has(key)) continue
      const draft = savedMappingDraft(binding, item)
      originalMappings.set(key, { item, draft })
      automaticMappings.delete(key)
      mappingDrafts.set(key, { ...draft })
    }
    selectedOutputs.value = outputs.value.filter(item => source.result_mapping.result_bindings.includes(item.id)).map(item => item.id)
    editTab.value = 'mapping'
    contextNotice.value = a('runtimeRebindReview')
  }
}

async function loadVersion(): Promise<void> {
  const ticket = ++versionLoad
  const projectId = project.value
  const id = runtimeId.value
  const appId = applicationId.value
  const previousId = revisionId.value
  const previousOutputs = outputs.value
  version.value = null
  revisionId.value = ''
  versionLoading.value = Boolean(id)
  if (!id) return
  try {
    const selected = await getWorkflowAppRuntime(id)
    if (ticket !== versionLoad || projectId !== project.value) return
    if (selected.project_id !== projectId || selected.application_id !== appId) throw new Error()
    const index = runtimes.value.findIndex(item => item.workflow_runtime_id === id)
    if (index >= 0) runtimes.value.splice(index, 1, selected)
    const target = selected.desired_revision_id || selected.active_revision_id
    if (!target || selected.revision_generation <= 0) {
      contextNotice.value = w('missingPublishedVersion')
      return
    }
    const revision = await getWorkflowRuntimeRevision(id, target)
    if (revision.generation !== selected.revision_generation || !['staged', 'active'].includes(revision.state)) {
      if (ticket === versionLoad) contextNotice.value = w('missingPublishedVersion')
      return
    }
    const detail = await getWorkflowAppVersion(projectId, appId, revision.workflow_app_version_id)
    if (ticket !== versionLoad || projectId !== project.value) return
    if (!['published', 'archived'].includes(detail.state) || !detail.contract) {
      contextNotice.value = w('missingPublishedVersion')
      return
    }
    version.value = detail
    if (!editing.value && !plc.node && plcReaders.value.length === 1) plc.node = plcReaders.value[0].value
    if (!entryOptions.value) entryId.value = ''
    else if (!entryOptions.value.some(item => item.value === entryId.value)) {
      entryId.value = !editing.value && entryOptions.value.length === 1 ? entryOptions.value[0].value : ''
    }
    revisionId.value = target
    if (previousOutputs.length) {
      selectedOutputs.value = selectedOutputs.value.filter(selected => outputs.value.some(output =>
        output.id === selected && previousOutputs.some(previous => previous.id === selected && previous.type === output.type)))
    }
    rejectedMappings.value = {}
    if (previousId && previousId !== target) contextNotice.value = w('versionChanged')
  } catch {
    if (ticket === versionLoad) contextNotice.value = w('versionFailed')
  } finally {
    if (ticket === versionLoad) versionLoading.value = false
  }
}

async function suggestEndpoint(): Promise<void> {
  const projectId = project.value
  const defaultEndpoint = 'tcp://127.0.0.1:5555'
  if (!projectId || endpoint.value !== defaultEndpoint) return
  try {
    const items = await readAll(offset => listWorkflowTriggerSources({
      projectId, triggerKind: 'zeromq-topic', includeReferences: false, offset, limit: 100,
    }), () => project.value === projectId)
    if (project.value !== projectId || endpoint.value !== defaultEndpoint) return
    const usedPorts = new Set(items.flatMap(item => {
      const bind = item.transport_config.bind_endpoint
      const port = typeof bind === 'string' && /^tcp:\/\/(?:127\.0\.0\.1|localhost|\*|0\.0\.0\.0|\[::\])\s*:(\d+)$/i.exec(bind)?.[1]
      return port ? [Number(port)] : []
    }))
    let port = 5555
    while (usedPorts.has(port) && port < 65535) port += 1
    endpoint.value = `tcp://127.0.0.1:${port}`
  } catch {
    // 地址仍可手动输入，重复绑定由服务校验。
  }
}

function goTo(next: number): void {
  step.value = next
  errorMessage.value = null
  void nextTick(() => {
    if (body.value) body.value.scrollTop = 0
  })
}

function protocolIssue(): string | null {
  if (isPlc.value) {
    if (!plcReaders.value.some(reader => reader.value === plc.node)) return 'plcMissing'
    if (!Number.isSafeInteger(plc.interval) || plc.interval < 1) return 'plcInvalid'
    try {
      const rule = JSON.parse(plc.rule)
      return rule?.expected_value == null ? 'plcInvalid' : null
    } catch { return 'plcInvalid' }
  }
  if (!isDirectory.value) {
    if (!Number.isSafeInteger(timeout.value) || timeout.value <= 0) return 'invalidTimeout'
    if (protocol.value !== 'zeromq-topic') return null
    if (/^(ipc|inproc):\/\/\S+$/i.test(endpoint.value)) return null
    const match = /^tcp:\/\/(?:\[[^\]]+\]|[^:\s]+):(\d+)$/i.exec(endpoint.value)
    if (!match || Number(match[1]) < 1 || Number(match[1]) > 65535) return 'invalidEndpoint'
    return null
  }
  if (!directory.path || !directory.pattern) return 'missingDirectory'
  if (protocol.value === 'directory-watch') {
    if (!watchOptions.events.length || !Number.isFinite(watchOptions.interval) || watchOptions.interval < 1 || watchOptions.interval > 3600
      || !Number.isInteger(watchOptions.samples) || watchOptions.samples < 0 || watchOptions.samples > 100) return 'invalidWatch'
    if (watchOptions.method !== 'native' && (!Number.isInteger(watchOptions.delay) || watchOptions.delay < 50 || watchOptions.delay > 60000)) return 'invalidPollDelay'
  } else if (!Number.isFinite(poll.interval) || poll.interval <= 0 || !Number.isFinite(poll.stable) || poll.stable < 0
    || !Number.isSafeInteger(poll.batch) || poll.batch < 1) return 'invalidPoll'
  return null
}

async function advance(): Promise<void> {
  if (loading.value || versionLoading.value || pending.value || saving.value || saved.value) return
  let issue: string | null = null
  if (step.value === 0 && (!name.value || !canSelectInstance.value)) issue = 'missingBasics'
  if (step.value === 1) issue = protocolIssue()
  if (step.value === 2 && rows.value.some(row => row.issue)) issue = 'fixMappings'
  if (issue) errorMessage.value = w(issue)
  else if (step.value < 4) {
    if (step.value === 1 && isDirectory.value
      && (directoryCheck.value?.path !== directory.path || directoryCheck.value.state !== 'available') && !await verifyDirectory()) return
    goTo(step.value + 1)
  }
  else void save()
}

function buildTransport(kind: WizardProtocol): WorkflowJsonObject {
  if (kind === 'plc-register') return { read_node_id: plc.node, data_type: plc.type, poll_interval_ms: plc.interval }
  const image = imageInputOptions.value.find(option => option.value === defaultImageInput.value && !option.disabled)
  const existingImage = original.value?.transport_config.default_input_binding ?? 'request_image_ref'
  const imageBinding = image && (!editing.value || isRebinding.value || image.value !== existingImage)
    ? { default_input_binding: image.value } : {}
  if (kind === 'zeromq-topic') return {
    bind_endpoint: endpoint.value.trim(), ...imageBinding,
    ...(!editing.value ? { content_transport: 'local-buffer' } : {}),
  }
  if (kind === 'local-shared-memory') return imageBinding
  const commonDirectory = {
    directory_path: directory.path, recursive: directory.recursive, include_hidden: directory.hidden,
    glob_pattern: directory.pattern,
    extensions: [...new Set(directory.extensions.split(/[,，\s]+/).map(item => item.replace(/^\./, '').toLowerCase()).filter(Boolean))],
  }
  if (kind === 'directory-watch') return {
    ...commonDirectory, event_types: [...watchOptions.events],
    min_trigger_interval_seconds: watchOptions.interval, event_sample_limit: watchOptions.samples,
    force_polling: watchOptions.method === 'auto' ? null : watchOptions.method === 'polling',
    ...(watchOptions.method === 'native' ? {} : { poll_delay_ms: watchOptions.delay }),
    ignore_permission_denied: watchOptions.ignorePermissionDenied,
  }
  return {
    ...commonDirectory, sort_by: poll.sort, descending: poll.descending, dedupe_by: poll.dedupe,
    batch_size: poll.batch, scan_interval_seconds: poll.interval, min_stable_age_seconds: poll.stable, persist_checkpoint: poll.checkpoint,
  }
}

function setPending(value: PendingTriggerSave | null, key = pendingKey.value): void {
  if (pendingKey.value === key) pending.value = value
  try {
    if (value) writeStorageValue(key, JSON.stringify(value), 'sessionStorage')
    else removeStorageValue(key, 'sessionStorage')
  } catch {
    // 存储受限时仍允许在本页查询原请求。
  }
}

function readPending(): PendingTriggerSave | null {
  try {
    const raw = readStorageValue(pendingKey.value, 'sessionStorage')
    if (!raw) return null
    const value = JSON.parse(raw) as PendingTriggerSave
    return value.projectId === project.value && typeof value.id === 'string' && typeof value.requestId === 'string'
      && wizardProtocols.includes(value.kind) ? value : null
  } catch {
    return null
  }
}

function acceptCreated(source: WorkflowTriggerSource, key: string): void {
  if (pendingKey.value === key) saved.value = source
  setPending(null, key)
}

async function save(): Promise<void> {
  const selected = runtime.value
  const kind = protocol.value
  if (!selected || !kind || !version.value || !revisionId.value || !canSelectInstance.value
    || !sessionStore.hasScopes(['workflows:write'])) return
  const protocolProblem = protocolIssue()
  if (protocolProblem || rows.value.some(row => row.issue)) {
    goTo(protocolProblem ? 1 : 2)
    errorMessage.value = w(protocolProblem || 'fixMappings')
    return
  }
  const requestId = crypto.randomUUID()
  const attempt: PendingTriggerSave = {
    id: `${kind}-${requestId}`,
    entryId: entryId.value || null,
    requestId, projectId: project.value, runtimeId: selected.workflow_runtime_id,
    revisionId: revisionId.value, kind, name: name.value, submittedAt: new Date().toISOString(),
    draft: {
      ...(isPlc.value ? { matchRule: JSON.parse(plc.rule) } : {}),
      applicationId: selected.application_id, transport: buildTransport(kind), timeout: timeout.value,
      applicationName: appName.value, runtimeName: selected.display_name, versionLabel: version.value.display_version,
      mappedCount: mappedInputs.value.length, outputNames: chosenOutputs.value.map(item => item.name),
      recordMode: recordMode.value, pollDelivery: pollDelivery.value,
      returnDiagnostics: returnDiagnostics.value,
      outputIds: [...selectedOutputs.value], mappings: [...mappingDrafts.entries()].map(([key, draft]) => [key, { ...draft }]),
      automaticMappings: [...automaticMappings.entries()],
    },
  }
  const key = pendingKey.value
  const inputBindingMapping = Object.fromEntries(mappedInputs.value.map(row => [row.binding.id, buildWizardMapping(row.binding, row.draft)]))
  const asynchronous = isDirectoryProtocol(kind) || kind === 'plc-register'
  saving.value = true
  creationNotFound.value = ''
  errorMessage.value = null
  recoveryMessage.value = ''
  setPending(attempt)
  try {
    const source = await createWorkflowTriggerSource({
      projectId: attempt.projectId, triggerSourceId: attempt.id, displayName: attempt.name, triggerKind: kind,
      workflowRuntimeId: attempt.runtimeId, entryId: attempt.entryId, expectedRuntimeRevisionId: attempt.revisionId,
      submitMode: asynchronous ? 'async' : 'sync', enabled: false, transportConfig: attempt.draft?.transport,
      ...(isPlc.value ? { matchRule: attempt.draft?.matchRule } : {}),
      inputBindingMapping, resultMapping: { result_bindings: chosenOutputs.value.map(item => item.id) },
      defaultExecutionMetadata: {
        workflow_run_record_mode: recordMode.value,
        trace_level: 'none',
        ...(asynchronous ? {} : { ...diagnosticsMetadata(returnDiagnostics.value), retain_input_payload_enabled: false, retain_outputs_enabled: false }),
      },
      ackPolicy: asynchronous ? 'ack-after-run-created' : 'ack-after-run-finished', resultMode: resultMode.value,
      replyTimeoutSeconds: asynchronous ? null : timeout.value,
      idempotencyKeyPath: kind === 'directory-poll' ? 'payload.batch_id' : kind === 'directory-watch' ? 'payload.directory_event_value.value.event_id' : null,
      metadata: { source: 'web-ui-trigger-source-wizard', application_id: selected.application_id, creation_request_id: requestId },
    }, AbortSignal.timeout(15000))
    if (matchesPendingTrigger(source, attempt)) acceptCreated(source, key)
  } catch (error) {
    if (error instanceof ApiError && error.status >= 400 && error.status < 500 && ![408, 429].includes(error.status)) {
      setPending(null, key)
      if (pendingKey.value !== key) return
      const details = error.details as { reason?: string; mapping_issues?: { binding_id?: string }[] } | undefined
      if (details?.reason === 'trigger_runtime_revision_changed' || details?.reason === 'trigger_protocol_unavailable') {
        goTo(0)
        await refreshContextAfterConflict(details.reason)
      } else if (details?.mapping_issues?.length) {
        showRejectedMappings(details.mapping_issues)
      } else {
        errorMessage.value = error.message.replaceAll('契约', '输入输出定义') || w('saveFailed')
      }
    }
  } finally {
    saving.value = false
  }
}

async function refreshContextAfterConflict(reason: string): Promise<void> {
  saving.value = false
  await refreshContext()
  contextNotice.value = w(reason === 'trigger_runtime_revision_changed' ? 'versionChanged' : 'protocolChanged')
}

async function restoreCreationDraft(attempt: PendingTriggerSave): Promise<void> {
  draftChanged.value = true
  name.value = attempt.name
  entryId.value = attempt.entryId || ''
  protocol.value = attempt.kind
  runtimeId.value = attempt.runtimeId
  const draft = attempt.draft
  if (draft) {
    applicationId.value = draft.applicationId
    loadTransportForm(draft.transport)
    if (draft.matchRule) plc.rule = JSON.stringify(draft.matchRule)
    timeout.value = draft.timeout
    pollDelivery.value = draft.pollDelivery
    recordMode.value = draft.recordMode
    returnDiagnostics.value = draft.returnDiagnostics ?? false
    selectedOutputs.value = draft.outputIds
    automaticMappings.clear()
    for (const [key, mapping] of draft.automaticMappings ?? []) automaticMappings.set(key, mapping)
    for (const [key, mapping] of draft.mappings) mappingDrafts.set(key, mapping)
  }
  await refreshContext()
  if (!version.value || !draft || revisionId.value !== attempt.revisionId || protocol.value !== attempt.kind) {
    goTo(version.value && draft ? 2 : 0)
    contextNotice.value ||= a(creationRemoved.value ? 'creationRemoved' : 'creationAbsent')
  }
}

async function checkCreation(): Promise<void> {
  const attempt = pending.value
  if (!attempt || checking.value) return
  const key = pendingKey.value
  checking.value = true
  try {
    const result = await resolveTriggerCreation(attempt.projectId, attempt.id, attempt.requestId, AbortSignal.timeout(10000))
    if (pendingKey.value !== key) return
    if (result.state === 'created' && result.source && matchesPendingTrigger(result.source, attempt)) {
      creationCheckedAt.value = result.checked_at
      checkedCreation.value = attempt
      acceptCreated(result.source, key)
    } else if (result.state === 'not_created' || result.state === 'removed') {
      setPending(null, key)
      creationNotFound.value = result.checked_at
      creationRemoved.value = result.state === 'removed'
      if (!version.value) await restoreCreationDraft(attempt)
    } else {
      recoveryMessage.value = w('resultMismatch')
    }
  } catch (error) {
    if (pendingKey.value === key) recoveryMessage.value = error instanceof ApiError && error.status === 409 ? a('originalInFlight') : w('queryFailed')
  } finally {
    checking.value = false
  }
}

function resolveDiscard(approved: boolean): void {
  discardOpen.value = false
  if (approved) draftChanged.value = false
  discardDecision?.(approved)
  discardDecision = undefined
}

function confirmDiscard(): Promise<boolean> {
  if (discardOpen.value) return Promise.resolve(false)
  discardOpen.value = true
  return new Promise(resolve => { discardDecision = resolve })
}

async function leave(): Promise<void> {
  if (saving.value) return
  if (hasDraft.value && !await confirmDiscard()) return
  if (saved.value) emit('created', saved.value)
  else emit('cancel')
}

function guardNavigation(): boolean | Promise<boolean> {
  if (saving.value) return false
  return !hasDraft.value || confirmDiscard()
}

defineExpose({ leave })
onBeforeRouteLeave(guardNavigation)
onBeforeRouteUpdate((to, from) => {
  if (['mode', 'runtime_id', 'application_id', 'trigger_source_id'].some(key => to.query[key] !== from.query[key])) return guardNavigation()
})
onBeforeUnmount(() => resolveDiscard(false))

watch([recordMode, pollDelivery, imageInput, () => watchOptions.method, () => watchOptions.events, () => poll.sort, () => poll.descending, () => poll.dedupe], () => {
  if (!loading.value && !pending.value) draftChanged.value = true
})

watch([inputs, protocol], syncDrafts, { immediate: true, flush: 'sync' })
watch(protocol, kind => {
  if (!editing.value && kind === 'zeromq-topic') void suggestEndpoint()
  const options = entryOptions.value
  if (!editing.value && options && !options.some(o => o.value === entryId.value)) {
    chooseEntry(options.length === 1 ? options[0].value : '')
  }
})
watch(resultMode, mode => { if (mode === 'accepted-then-query' && recordMode.value === 'none') recordMode.value = 'minimal' })
watch([project, () => props.applicationId, () => props.runtimeId, () => props.editId], ([projectId], previous) => {
  ++contextLoad
  ++versionLoad
  if (previous?.[0] && projectId !== previous[0]) {
    nameOverride.value = null
    mappingDrafts.clear()
    automaticMappings.clear()
    selectedOutputs.value = []
    directory.path = ''
    endpoint.value = 'tcp://127.0.0.1:5555'
    capabilities.value = null
    applications.value = []
    runtimes.value = []
    applicationId.value = ''
    runtimeId.value = ''
  }
  saving.value = false
  saved.value = null
  checkedCreation.value = null
  creationNotFound.value = ''
  creationRemoved.value = false
  creationCheckedAt.value = ''
  directoryCheck.value = null
  targetChange.value = null
  draftChanged.value = false
  applicationsFailed.value = false
  capabilitiesFailed.value = false
  runtimesFailed.value = false
  version.value = null
  revisionId.value = ''
  versionLoading.value = false
  if (editing.value) {
    original.value = null
    try {
      editPending.value = readStorageValue(editPendingKey.value, 'sessionStorage')
    } catch {
      editPending.value = null
    }
    void loadEdit()
    return
  }
  pending.value = readPending()
  goTo(pending.value ? 4 : 0)
  if (!pending.value) void refreshContext(true)
}, { immediate: true })
</script>

<style scoped>
.trigger-wizard {
  display: grid;
  grid-template-rows: auto auto minmax(0, 1fr) auto;
  height: calc(100dvh - 2 * clamp(var(--am-space-xl), 2vw, var(--am-space-3xl)));
  min-height: 380px;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-md);
  background: var(--am-surface);
}
.trigger-wizard__header { display: grid; gap: 5px; justify-items: start; padding: 14px 20px 4px; }
.trigger-wizard__header h1 { margin: 0; font-size: 24px; color: var(--am-text-strong); }
.trigger-wizard--edit { grid-template-rows: auto minmax(0, 1fr) auto; }
.trigger-wizard--edit .trigger-wizard__header { padding-bottom: 12px; }
.trigger-wizard__edit-name { max-width: 460px; }
.trigger-wizard__directory-check { display: grid; grid-template-columns: minmax(0, 1fr) auto; align-items: end; gap: 5px 8px; min-width: 0; }
.trigger-wizard__directory-check > small { grid-column: 1 / -1; }
.trigger-wizard__directory-check > .trigger-wizard__field-error { color: var(--am-danger-text); }
.trigger-wizard__directory-check input[aria-invalid='true'] { border-color: var(--am-danger-icon); }
.trigger-wizard__directory-check + .field { align-self: start; }
.trigger-wizard__protocol.is-unavailable { cursor: default; color: var(--am-text-muted); }
.trigger-wizard__edit-tab-list { display: flex; gap: 4px; border-bottom: 1px solid var(--am-border); }
.trigger-wizard__edit-tab-list + .trigger-wizard__section { margin-top: 8px; }
.trigger-wizard__edit-tab-list button { border: 0; border-bottom: 2px solid transparent; background: transparent; color: var(--am-text-muted); padding: 8px 12px; }
.trigger-wizard__edit-tab-list button[aria-pressed='true'] { color: var(--am-text-strong); border-bottom-color: var(--am-brand-primary); font-weight: 600; }
.trigger-wizard__rule-diff { display: grid; gap: 10px; margin: 0 0 14px; }
.trigger-wizard__rule-diff > div { display: grid; grid-template-columns: minmax(100px, 1fr) minmax(0, 3fr); gap: 10px; }
.trigger-wizard__rule-diff dt { color: var(--am-text-muted); }
.trigger-wizard__rule-diff dd { display: flex; flex-wrap: wrap; gap: 6px; margin: 0; overflow-wrap: anywhere; }
.trigger-wizard__choices { display: grid; gap: 8px; margin-bottom: 8px; }
.trigger-wizard__choices label { display: flex; gap: 8px; align-items: center; }
.trigger-wizard__config-json { margin: 0; white-space: pre-wrap; overflow-wrap: anywhere; }
.trigger-wizard__steps { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); padding: 8px 20px 14px; margin: 0; list-style: none; }
.trigger-wizard__steps li { position: relative; display: grid; justify-items: center; gap: 4px; color: var(--am-text-muted); text-align: center; }
.trigger-wizard__steps li:not(:last-child)::after { content: ''; position: absolute; inset-block-start: 13px; inset-inline-start: calc(50% + 20px); width: calc(100% - 40px); border-top: 1px solid var(--am-border-strong); }
.trigger-wizard__steps li.is-complete::after { border-color: var(--am-brand-primary); }
.trigger-wizard__steps li.is-current { color: var(--am-text-strong); font-weight: 600; }
.trigger-wizard__step-dot { display: grid; place-items: center; width: 28px; height: 28px; border-radius: 50%; background: var(--am-surface-soft); border: 1px solid var(--am-border); }
.is-complete .trigger-wizard__step-dot, .is-current .trigger-wizard__step-dot { background: var(--am-brand-primary); color: var(--am-brand-on-primary); border-color: var(--am-brand-primary); }
.trigger-wizard__body { min-height: 0; min-width: 0; overflow: auto; padding: 0 20px 16px; scrollbar-gutter: stable; }
.trigger-wizard__section { display: grid; gap: 12px; padding: 16px; border: 1px solid var(--am-border); border-radius: var(--am-radius-md); }
.trigger-wizard__section h2, .trigger-wizard__outcome h2 { margin: 0; font-size: 17px; }
.trigger-wizard__section-heading { display: flex; align-items: center; justify-content: space-between; gap: 10px; }
.trigger-wizard__grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px 16px; }
.trigger-wizard__grid .field { min-width: 0; }
.trigger-wizard__instance { display: grid; align-content: start; gap: 6px; min-width: 0; }
.trigger-wizard__instance > div, .trigger-wizard__summary { display: flex; align-items: center; flex-wrap: wrap; gap: 8px 14px; min-height: 36px; padding: 6px 10px; border-radius: var(--am-radius-sm); background: var(--am-surface-soft); }
.trigger-wizard__summary { margin: 0 0 12px; padding: 9px 12px; }
.trigger-wizard__summary > strong { flex: 1; min-width: 90px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.trigger-wizard__protocols, .trigger-wizard__outputs { min-width: 0; margin: 0; padding: 0; border: 0; }
.trigger-wizard__protocols legend, .trigger-wizard__outputs legend { padding: 0; margin-bottom: 8px; font-weight: 600; }
.trigger-wizard__protocol-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; }
.trigger-wizard__protocol { display: flex; align-items: center; gap: 9px; min-width: 0; padding: 9px 12px; border: 1px solid var(--am-border); border-radius: var(--am-radius-sm); cursor: pointer; }
.trigger-wizard__protocol.is-selected { border-color: var(--am-brand-primary); background: color-mix(in srgb, var(--am-brand-primary) 8%, var(--am-surface)); }
.trigger-wizard__protocol svg { flex: none; }
.trigger-wizard__protocol small, .trigger-wizard__mapping small, .trigger-wizard__outputs small { display: block; color: var(--am-text-muted); overflow-wrap: anywhere; }
.trigger-wizard__protocol input, .trigger-wizard__checkboxes input, .trigger-wizard__outputs input { accent-color: var(--am-brand-primary); flex: none; }
.trigger-wizard__checkboxes { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 16px; padding-block: 8px; }
.trigger-wizard__checkboxes label { display: inline-flex; align-items: center; gap: 6px; }
.trigger-wizard__mapping :deep(table) { table-layout: fixed; min-width: 590px; }
.trigger-wizard__mapping th:nth-child(1) { width: 24%; }
.trigger-wizard__mapping th:nth-child(2) { width: 18%; }
.trigger-wizard__mapping th:nth-child(3) { width: 22%; }
.trigger-wizard__mapping :deep(td) { overflow-wrap: anywhere; }
.trigger-wizard__mapping td input { width: 100%; min-height: 34px; padding: 6px 8px; border: 1px solid var(--am-border-strong); border-radius: var(--am-radius-sm); background: var(--am-input); color: var(--am-text); }
.trigger-wizard__mapping td input[aria-invalid="true"] { border-color: var(--am-danger-icon); }
.trigger-wizard__mapping .trigger-wizard__field-error { margin-top: 4px; color: var(--am-danger-icon); }
.trigger-wizard__comparison :deep(table) { min-width: 0; table-layout: fixed; }
.trigger-wizard__comparison :deep(th), .trigger-wizard__comparison :deep(td) { white-space: normal; overflow-wrap: anywhere; }
.trigger-wizard__comparison :deep(th:first-child) { width: 30%; }
.trigger-wizard__comparison .is-changed { font-weight: 600; }
.trigger-wizard__outputs > label { display: grid; grid-template-columns: auto minmax(0, 1fr) auto; align-items: center; gap: 12px; padding: 8px 10px; border-bottom: 1px solid var(--am-border); }
.trigger-wizard__review { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; margin: 0; }
.trigger-wizard__review > div { display: grid; grid-template-columns: minmax(90px, 32%) minmax(0, 1fr); gap: 8px; align-items: baseline; padding: 9px 10px; border: 1px solid var(--am-border); border-radius: var(--am-radius-sm); }
.trigger-wizard__review dt, .trigger-wizard__hint { color: var(--am-text-muted); }
.trigger-wizard__review dd { margin: 0; overflow-wrap: anywhere; }
.trigger-wizard__hint, .trigger-wizard__section p { margin: 0; }
.trigger-wizard__pending { display: flex; align-items: flex-start; gap: 10px; padding: 12px; margin-bottom: 12px; background: color-mix(in srgb, var(--am-warning-text) 9%, var(--am-surface)); border-radius: var(--am-radius-sm); color: var(--am-warning-text); }
.trigger-wizard__pending > svg { flex: none; }
.trigger-wizard__pending p { margin: 3px 0 0; color: var(--am-text-muted); }
.trigger-wizard__protocol-extensions { margin-block-start: 10px; }
.trigger-wizard__outcome { display: grid; justify-items: center; align-content: center; min-height: 270px; gap: 9px; }
.trigger-wizard__outcome > svg { color: var(--am-brand-primary); }
.trigger-wizard__outcome > p { margin: 0; }
.trigger-wizard__footer { display: flex; justify-content: flex-end; flex-wrap: wrap; gap: 8px; padding: 12px 20px; border-top: 1px solid var(--am-border); }
@media (max-width: 760px) {
  .trigger-wizard__section, .trigger-wizard__header, .trigger-wizard__footer { padding-inline: 12px; }
  .trigger-wizard__body { padding-inline: 12px; }
}
@media (max-width: 1023px) {
  .trigger-wizard { height: calc(100dvh - 2 * var(--am-space-xl)); }
}
@media (max-width: 767px) {
  .trigger-wizard { height: calc(100dvh - 2 * var(--am-space-md)); }
}
@media (max-width: 525px) {
  .trigger-wizard__grid, .trigger-wizard__protocol-grid, .trigger-wizard__review { grid-template-columns: 1fr; }
}
</style>
