<template>
  <section class="workflow-graph-workbench" :class="[`workflow-graph-workbench--${graphTheme}`, { 'workflow-graph-workbench--history-open': history.open.value, 'workflow-graph-workbench--side-panel-open': history.open.value || !inspectorCollapsed }]">
    <div
      ref="canvasRef"
      class="workflow-graph-stage"
      :data-node-count="graphNodes.length"
      :aria-busy="documentBusy"
      @mousedown.capture="boxSelection.start"
      @click.capture="handleStageSelectionClick"
      @mousedown="handleStageMouseDown"
      @dragstart.prevent
      @wheel="handleStageWheel"
      @contextmenu.prevent="openStageContextMenu"
      @mousemove="trackClipboardPointer"
      @mouseleave="clipboardPointer = null"
    >
      <WorkflowGraphToolbar
        ref="toolbarRef"
        :editor-title="editorTitle"
        :title-draft="editorTitleDraft"
        :title-editing="editorTitleEditing"
        :title-saving="editorTitleSaving"
        :title-editable="editorTitleEditable"
        :runtime-state="workflowApp?.primaryRuntime?.observed_state ?? null"
        :status-message="previewDisplayState === 'loading' ? t('workflowEditor.feedback.previewDisplayLoading') : toolbarStatusMessage"
        :document-state="documentState"
        :loading="documentBusy"
        :history-disabled="isNewApp || documentBusy || !workflowApp"
        @history="openVersionHistory"
        :preview-disabled="previewDisabled"
        :previewing="previewOperationRunning"
        :preview-cancellable="Boolean(lastPreviewRun && ['accepted', 'running'].includes(lastPreviewRun.state) && previewing)"
        :preview-cancelling="previewCancelling"
        :publish-disabled="publishDisabled"
        :publishing="publishingVersion"
        :save-disabled="saveDisabled"
        :saving="saving"
        :group-create-mode="groupCreateMode"
        :inspector-collapsed="inspectorCollapsed"
        @begin-title-edit="beginEditorTitleEdit"
        @update-title-draft="updateEditorTitleDraft"
        @commit-title="commitEditorTitleEdit"
        @cancel-title="cancelEditorTitleEdit"
        @refresh="loadPage"
        @toggle-group-create-mode="toggleGroupCreateMode"
        @configure-app-mode="appModeConfigDialogOpen = true"
        @toggle-inspector="toggleInspector"
        @preview="requestPreviewRun"
        @cancel-preview="cancelPreviewRun"
        @publish="openPublishDialog"
        @save="saveCurrentWorkflowApp"
      />

      <div v-if="cloudPackage.busy.value" class="workflow-graph-error" role="status">
        <span>{{ t('workflowEditor.document.transferringPackage') }}</span>
        <Button size="sm" @click="cloudPackage.cancel">{{ t('common.cancel') }}</Button>
      </div>
      <div v-else-if="errorMessage || previewQueryError || previewDisplayError" class="workflow-graph-error">
        <InlineError :message="errorMessage || previewQueryError || previewDisplayError || ''" />
        <Button v-if="previewQueryError || previewDisplayError" size="sm" :loading="previewDisplayState === 'loading'" @click="retryPreviewResult">
          {{ t('workflowEditor.feedback.previewDisplayRetry') }}
        </Button>
      </div>

      <div v-else-if="previewResultsExpired" class="workflow-graph-error">
        <InlineMessage tone="info" :message="t('workflowEditor.feedback.previewResultsExpired')" />
      </div>

      <div class="workflow-graph-world" :style="worldTransformStyle">
        <WorkflowGraphLinksLayer
          :links="graphLinks"
          :midpoints="graphLinkMidpoints"
          :reconnect-handles="selectedEdgeReconnectHandles"
          :show-draft="Boolean(connectionDraft)"
          :draft-path="draftLinkPath"
          :link-path="linkPath"
          :is-link-selected="isGraphLinkSelected"
          @select-link="handleGraphLinkSelection"
          @open-link-context-menu="openGraphLinkContextMenu"
          @start-edge-target-reconnect="startEdgeTargetReconnect"
        />

        <WorkflowGraphGroupLayer
          :groups="graphGroups"
          :selected-group-id="selectedGroupId"
          :selected-group-ids="selectedGroupIds"
          :draft-rect="draftGroupRect"
          :read-group-state="readGroupState"
          @select-group="handleGroupSelection"
          @start-group-drag="handleGroupDrag"
          @start-group-resize="startGroupResize"
          @toggle-group-enabled="toggleGroupEnabled"
          @toggle-group-locked="toggleGroupLocked"
          @rename-group="renameGroup"
          @delete-group="deleteGroup"
          @update-group-color="updateGroupColor"
        />

        <WorkflowGraphNoteLayer
          :notes="graphNotes"
          :selected-note-id="selectedNoteId"
          :editing-note-id="editingNoteId"
          @select-note="selectNote"
          @begin-edit="beginNoteEdit"
          @finish-edit="finishNoteEdit"
          @cancel-edit="cancelNoteEdit"
          @start-note-drag="startNoteDrag"
          @start-note-resize="startNoteResize"
          @toggle-collapsed="toggleNoteCollapsed"
          @toggle-locked="toggleNoteLocked"
          @update-tone="updateNoteTone"
          @open-note-context-menu="openNoteContextMenu"
        />

        <WorkflowBoundaryNodeLayer
          :boundaries="appBoundaryNodes"
          :selected-boundary-kind="selectedBoundaryKind"
          :dragged-boundary-kind="boundaryDragState?.boundaryKind ?? null"
          :read-boundary-height="boundaryNodeHeight"
          :is-boundary-port-connected="isBoundaryPortConnected"
          :get-binding-payload-type-id="getBindingPayloadTypeId"
          @start-boundary-drag="startBoundaryDrag"
          @select-boundary="handleBoundarySelection"
          @open-boundary-context-menu="openBoundaryContextMenu"
          @start-boundary-port-connection="startBoundaryPortConnection"
          @select-boundary-binding="selectBoundaryBinding"
          @open-boundary-port-context-menu="openBoundaryPortContextMenu"
        />

        <WorkflowGraphNodeLayer
          :nodes="graphNodes"
          :entry-scope="highlightedBranch"
          :viewport="nodeViewport"
          :connection-node-id="connectionDraft?.anchorNodeId"
          :selected-node-id="selectedNodeId"
          :selected-node-ids="selectedNodeIds"
          :last-preview-failure-node-id="lastPreviewFailureNodeId"
          :read-node-height="nodeVisualHeight"
          :read-title="readGraphNodeTitle"
          :read-port-rows="nodePortRows"
          :read-port-label="readNodePortLabel"
          :is-port-connected="isPortConnected"
          :is-selected-edge-endpoint="isSelectedEdgeEndpoint"
          :is-draft-anchor-port="isDraftAnchorPort"
          :read-parameter-fields="nodeParameterFieldsForNode"
          :read-parameter-label="readNodeParameterLabel"
          :read-parameter-enum-index="readNodeParameterEnumIndex"
          :read-parameter-enum-options="nodeParameterEnumOptions"
          :is-boolean-parameter="isBooleanParameter"
          :read-parameter-boolean-value="readNodeParameterBooleanValue"
          :is-number-parameter="isNumberParameter"
          :read-parameter-text-value="readNodeParameterTextValue"
          :is-string-parameter="isStringParameter"
          :is-color-map-parameter="isColorMapParameter"
          :read-parameter-value="readNodeParameterValue"
          :is-json-parameter="isJsonParameter"
          :read-parameter-json-text-value="readNodeParameterJsonTextValue"
          :read-parameter-json-placeholder="nodeParameterJsonPlaceholder"
          :read-input-source-label="readInputSourceLabel"
          :read-preview-display="getPreviewNodeDisplay"
          :read-preview-display-tooltip="readPreviewNodeDisplayTooltip"
          :read-preview-duration-ms="readPreviewNodeDurationMs"
          :read-preview-status="readPreviewNodeStatus"
          @start-node-drag="startNodeDrag"
          @node-click="handleGraphNodeSelection"
          @open-node-context-menu="openNodeContextMenu"
          @start-port-connection="startPortConnection"
          @select-port-endpoint="selectPortEndpoint"
          @open-port-context-menu="openPortContextMenu"
          @update-enum-parameter="updateNodeParameterFromEnumValue"
          @update-checkbox-parameter="updateNodeParameterFromCheckboxEvent"
          @update-number-parameter="updateNodeParameterFromNumberEvent"
          @update-text-parameter="updateNodeParameterFromTextEvent"
          @update-value-parameter="updateNodeParameterValue"
          @update-json-parameter-draft="updateNodeParameterJsonDraft"
          @commit-json-parameter-draft="commitNodeParameterJsonDraft"
          @select-deployment-instance="openDeploymentInstancePicker"
          @open-preview-display="openWorkflowPreviewDisplayViewer"
          @open-preview-image="openWorkflowImageViewer"
        />
        <div v-if="selectionRect" class="workflow-graph-selection-box" :style="{ position: 'absolute', pointerEvents: 'none', zIndex: 50, left: `${selectionRect.x}px`, top: `${selectionRect.y}px`, width: `${selectionRect.width}px`, height: `${selectionRect.height}px`, border: '1px solid var(--color-primary, #00a884)', background: 'rgba(0, 168, 132, 0.1)' }" />
      </div>

      <Transition name="workflow-inspector">
      <div v-if="history.open.value || !inspectorCollapsed" class="workflow-graph-floating-panel workflow-editor-side-panel" :class="{ 'workflow-editor-side-panel--versions': history.open.value }">
      <WorkflowVersionHistoryPanel v-if="history.open.value" :blocked="documentBusy" :open="history.open.value" :versions="history.versions.value" :loading="history.loading.value" :selected-id="history.selectedId.value" :error="history.error.value" :has-more="history.nextOffset.value !== null" :latest-version-id="history.versions.value.find(v => v.state === 'published')?.workflow_app_version_id" :document-state="documentState" @rename="(version, name, notes) => history.act(version, 'rename', name, notes)" @export="history.act($event, 'export')" @delete="history.act($event, 'delete')" @close="history.close" @refresh="history.refresh()" @more="history.refresh(true)" @select="history.select" />
      <WorkflowInspectorShell
        :loading="loading"
        :selected-node-count="selectedNodeIds.size"
        :graph-node-views="graphNodes"
        :collapsed="inspectorCollapsed || history.open.value"
        :show-new-app-draft-panel="showNewAppDraftPanel"
        :new-workflow-app-draft="newWorkflowAppDraft"
        :new-workflow-app-save-blocker="newWorkflowAppSaveBlocker"
        :show-app-contract-panel="showAppContractPanel"
        :app-input-bindings="appInputBindings"
        :app-output-bindings="appOutputBindings"
        :inspector-detail="inspectorDetail"
        :read-graph-node-title="readGraphNodeTitle"
        :binding-display-name="bindingDisplayName"
        :binding-kind-select-options="bindingKindSelectOptions"
        :get-binding-payload-type-id="getBindingPayloadTypeId"
        :preview-input-bindings="previewInputBindings"
        :preview-input-state="previewInputState"
        :preview-blocking-messages="previewBlockingMessages"
        :image-ref-transport-kind-options="imageRefTransportKindOptions"
        :last-preview-run="lastPreviewRun"
        @collapse="collapseInspector"
        @update-new-app-display-name="updateNewWorkflowDraftField('displayName', $event)"
        @update-new-app-application-id="updateNewWorkflowDraftField('applicationId', $event)"
        @update-new-app-graph-id="updateNewWorkflowDraftField('graphId', $event)"
        @update-new-app-graph-version="updateNewWorkflowDraftField('graphVersion', $event)"
        @update-new-app-description="updateNewWorkflowDraftField('description', $event)"
        @normalize-new-app-application-id="normalizeNewWorkflowApplicationId"
        @normalize-new-app-graph-id="normalizeNewWorkflowGraphId"
        @normalize-new-app-graph-version="normalizeNewWorkflowGraphVersion"
        @add-request-json="addRequestJsonInput"
        @add-request-value="addRequestValueInput"
        @add-request-text="addRequestTextInput"
        @add-request-file="addRequestFileInput"
        @add-request-files="addRequestFilesInput"
        @add-request-image-ref="addRequestImageRefInput"
        @add-request-image-base64="addRequestImageBase64Input"
        @update-node-enabled="updateNodeEnabled"
        @delete-selected-edge="deleteSelectedEdge"
        @update-note-title="updateNoteTitle"
        @update-note-content="updateNoteContent"
        @update-note-tone="updateNoteTone"
        @toggle-note-collapsed="toggleNoteCollapsed"
        @toggle-note-locked="toggleNoteLocked"
        @copy-note="copyNote"
        @delete-note="deleteNote"
        @update-binding-id="updateBindingIdFromEvent"
        @update-binding-display-name="updateBindingDisplayNameFromEvent"
        @update-binding-kind="updateBindingKindFromValue"
        @update-binding-required="updateBindingRequiredFromEvent"
        @update-binding-description="updateBindingDescriptionFromEvent"
        @update-binding-request-schema="updateBindingRequestSchemaFromEvent"
        @update-binding-media-types="updateBindingMediaTypesFromEvent"
        @update-binding-charset="updateBindingCharsetFromEvent"
        @update-binding-positive-limit="updateBindingPositiveLimitFromEvent"
        @delete-application-binding="deleteApplicationBinding"
        @add-preview-value-field="addPreviewValueField"
        @remove-preview-value-field="removePreviewValueField"
        @set-preview-image-ref-transport-kind="setPreviewImageRefTransportKind"
        @open-preview-json="openPreviewJsonViewer"
      >
        <template #presentation>
          <TriggerEntryBindings
            v-if="selectedNode?.node.node_type_id === 'core.event.trigger' && !isNewApp"
            :key="JSON.stringify([selectedProjectId, routeApplicationId, selectedNode.node.node_id, selectedNode.node.parameters.protocol])"
            :project-id="selectedProjectId || ''" :application-id="routeApplicationId" :entry-id="selectedNode.node.node_id"
            :protocol="String(selectedNode.node.parameters.protocol || '')" :readers="plcReaderIds"
          />
          <WorkflowPresentationConnections :selected="selectedNode" :nodes="graphNodes" :edges="graphEdges" @locate="locatePresentationNode" />
        </template>
      </WorkflowInspectorShell>

      </div>
      </Transition>
      <WorkflowGraphOverlayLayer
        :document-disabled="documentBusy"
        :can-paste-node="nodeClipboard.canPaste.value"
        @copy-node="nodeClipboard.copy(selectedNodeIds, selectedGroupIds)"
        @paste-node="pasteContextNode"
        @export-document="exportDocumentFromContextMenu"
        @import-document="openDocumentFilePicker"
        @export-package="exportCurrentCloudPackage"
        @import-package="openCloudPackagePicker"
        :minimap-visible="minimapVisible"
        :viewport-scale-percent="viewportScalePercent"
        :minimap-nodes="minimapNodes"
        :minimap-viewport-style="minimapViewportStyle"
        :is-minimap-node-selected="isMinimapNodeSelected"
        :context-menu="contextMenu"
        :context-menu-style="contextMenuStyle"
        :save-disabled="saveDisabled"
        :preview-disabled="previewDisabled"
        :node-picker="nodePicker"
        :node-picker-definitions="nodePickerDefinitions"
        :node-picker-title="nodePickerTitle"
        :node-picker-required-port-direction="nodePickerRequiredPortDirection"
        :node-picker-required-payload-type-id="nodePickerRequiredPayloadTypeId"
        :node-count="graphNodes.length"
        @start-minimap-navigation="startMinimapNavigation"
        @toggle-minimap="toggleMinimap"
        @open-node-picker="openNodePickerFromContextMenu"
        @add-note="addNoteFromContextMenu"
        @edit-note="editContextNote"
        @copy-note="copyContextNote"
        @toggle-note-lock="toggleContextNoteLock"
        @toggle-note-collapse="toggleContextNoteCollapse"
        @delete-note="deleteContextNote"
        @expose-app-input="exposeContextPortAsAppInput"
        @expose-app-output="exposeContextPortAsAppOutput"
        @delete-binding="deleteContextApplicationBinding"
        @delete-node="deleteSelectedNode"
        @delete-edge="deleteSelectedEdge"
        @reset-boundary-position="resetContextBoundaryPosition"
        @fit-view="fitView"
        @zoom-in="zoomIn"
        @zoom-out="zoomOut"
        @reset-view="resetView"
        @save="saveCurrentWorkflowApp"
        @preview="requestPreviewRun"
        @preview-node="runPreviewNodeFromContextMenu"
        @select-node-from-picker="selectNodeFromPicker"
        @close-node-picker="closeNodePicker"
      />
    </div>
    <ExecutionGroupDrawer v-if="groupNode" :node="groupNode" :nodes="entryNodes" :groups="editorGroups"
      :scope="entryBranch(groupNode.node_id, entryNodes, graphEdges).size" :key="groupNode.node_id"
      @apply="applyGroup" @close="groupNodeId = ''" />
    <WorkflowDocumentFileInput ref="documentFileInput" :disabled="documentBusy" @import="importWorkflowDocument" />
    <WorkflowDocumentFileInput ref="packageFileInput" accept=".zip,application/zip" :label="t('workflowEditor.document.importPackage')" :disabled="documentBusy" @import="importCurrentCloudPackage" />
    <ConfirmDialog
      v-if="previewEntryPickerOpen"
      :title="t('workflowEditor.actions.previewEntry')"
      :confirm-label="t('workflowEditor.actions.previewRun')"
      :cancel-label="t('common.cancel')"
      :confirm-disabled="previewDisabled || !previewEntries.some(item => item.value === previewEntryId)"
      confirm-variant="primary"
      initial-focus="first-field"
      @cancel="previewEntryPickerOpen = false"
      @confirm="confirmEntryPreview"
    >
      <Select v-model="previewEntryId" :options="previewEntries" :aria-label="t('workflowEditor.actions.previewEntry')" />
    </ConfirmDialog>
    <ConfirmDialog v-if="importedPackageId" :title="t('workflowEditor.document.openPackage')" :confirm-label="t('workflowEditor.document.openPackage')" :cancel-label="t('common.cancel')" confirm-variant="primary" @cancel="importedPackageId = null" @confirm="openImportedPackage">
      <p>{{ t('workflowEditor.document.packageUnsaved') }}</p>
    </ConfirmDialog>
    <WorkflowPreviewReview v-if="operationReview" v-bind="operationReview" @finish="finishOperationReview" />
    <WorkflowPreviewViewers
      v-if="activeImageViewer || activePreviewTable || activePreviewJson"
      :image="activeImageViewer"
      :table="activePreviewTable"
      :json="activePreviewJson"
      :preview-running="previewOperationRunning"
      :preview-disabled="previewDisabled"
      :interaction-applying="imageInteractionApplying"
      @close-image="closeImageViewer"
      @close-table="closePreviewTableViewer"
      @close-json="closePreviewJsonViewer"
      @apply-image-interaction="applyPreviewImageInteraction"
      @preview-image-interaction="previewPreviewImageInteraction"
      @run-image-preview="runPreviewFromImageViewer"
    />
    <WorkflowDeploymentInstancePickerDialog
      v-if="deploymentPickerTaskType"
      :open="deploymentPickerOpen"
      :loading="deploymentPickerLoading"
      :error-message="deploymentPickerErrorMessage"
      :task-type="deploymentPickerTaskType"
      :deployments="deploymentPickerDeployments"
      :selected-deployment-id="deploymentPickerSelectedId"
      :selected-deployment="deploymentPickerSelectedDeployment"
      :configured-deployment-id="deploymentPickerConfiguredId"
      :configured-deployment-missing="deploymentPickerConfiguredMissing"
      @close="closeDeploymentInstancePicker"
      @refresh="refreshDeploymentInstancePicker"
      @select="selectDeploymentInstance"
      @apply="applySelectedDeploymentInstance"
    />
      <WorkflowAppModeConfigDialog
        @locate="locatePresentationNode"
        v-if="appModeConfigDialogOpen"
        :application-title="editorTitle"
        :config="appModeConfig"
        :candidates="appModeDisplayCandidates"
        @close="appModeConfigDialogOpen = false"
        @remove="removeAppModeConfig"
        @apply="applyAppModeConfig"
      />
    <WorkflowPublishDialog
      v-if="publishDialogOpen"
      :open="publishDialogOpen"
      :busy="publishingVersion"
      :error-message="publishDialogError"
      :routes="publishEntries"
      :checking="checkingEntries"
      :check-error="entryCheckError"
      @cancel="closePublishDialog"
      @publish="publishCurrentWorkflowApp"
    />
  </section>
</template>

<script setup lang='ts'>
import { arrayStepUpdates } from '@/shared/ui/image-viewer/arrayInteraction'
import { confirmBusinessPage } from '@/platform/extensions/page-navigation'
import { useWorkflowBoxSelection } from '../canvas/useWorkflowBoxSelection'
import { computed, defineAsyncComponent, onBeforeUnmount, provide, ref, shallowRef, watch } from 'vue'
import {
  parameterCloudPreviewsKey,
  parameterDraftIssuesKey,
  parameterEditorSourcesKey,
  parameterInputDisplaysKey,
  parameterInputPreviewKey,
  parameterNodePreviewKey,
  parameterNumericItemsKey,
  parameterPreviewResetKey,
  parameterPreviewStateKey,
  type ParameterEditorSources,
} from '../parameters/editor-context'
import WorkflowPreviewReview from '../components/WorkflowPreviewReview.vue'
import type { PreviewReview, PreviewSubmission } from '../services/preview-review'
import { previewExtensionRevision } from '../nodes/extension-revisions'
import { builtinRecipeIssues } from '../parameters/trusted-recipe-providers'
import { useExtensionEditor } from '../parameters/useExtensionEditor'
import { useExtensionPreview } from '../preview/useExtensionPreview'
import { useExtensionCatalogRefresh } from '../nodes/useExtensionCatalogRefresh'
import { createWidgetMeasurements, widgetMeasurementKey } from '../geometry/extension-widget-layout'
import { useRoute, useRouter } from 'vue-router'
import { useWorkflowCloudPackage, downloadCloudPackage } from '../documents/useWorkflowCloudPackage'
import ConfirmDialog from '@/shared/ui/components/ConfirmDialog.vue'
import Select from '@/shared/ui/components/Select.vue'
import { useI18n } from 'vue-i18n'

import { usePreferencesStore } from '@/app/stores/preferences.store'
import { useProjectStore } from '@/app/stores/project.store'
import type { SupportedLocale } from '@/platform/i18n'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import InlineMessage from '@/shared/ui/feedback/InlineMessage.vue'
import Button from '@/shared/ui/components/Button.vue'
import TriggerEntryBindings from '../project/TriggerEntryBindings.vue'
import WorkflowPresentationConnections from '../components/WorkflowPresentationConnections.vue'
import { provideDeviceEditor, type Binding } from '../project/devices'
import { deviceMessages } from '../project/messages'
import { groupEditorKey, entryBranch, executionGroups, usingGroups, type ExecutionGroup } from '../project/entries'
import { entryMessages } from '../project/entry-messages'
import { useSessionStore } from '@/app/stores/session.store'
import WorkflowBoundaryNodeLayer from '../components/WorkflowBoundaryNodeLayer.vue'
import WorkflowGraphGroupLayer from '../components/WorkflowGraphGroupLayer.vue'
import WorkflowGraphLinksLayer from '../components/WorkflowGraphLinksLayer.vue'
import WorkflowGraphNoteLayer from '../components/WorkflowGraphNoteLayer.vue'
import WorkflowGraphNodeLayer from '../components/WorkflowGraphNodeLayer.vue'
import { workflowVisibleRect } from '../canvas/workflowVisibleNodes'
import WorkflowGraphOverlayLayer from '../components/WorkflowGraphOverlayLayer.vue'
import WorkflowDocumentFileInput from '../components/WorkflowDocumentFileInput.vue'
import { useWorkflowVersionHistory } from '../documents/useWorkflowVersionHistory'
import { ApiError } from '@/shared/api/error'
import WorkflowGraphToolbar from '../components/WorkflowGraphToolbar.vue'
import WorkflowInspectorShell from '../components/WorkflowInspectorShell.vue'
import { useWorkflowCanvasPan } from '../canvas/useWorkflowCanvasPan'
import { useWorkflowCanvasViewport } from '../canvas/useWorkflowCanvasViewport'
import { useWorkflowBoundaryDrag } from '../canvas/useWorkflowBoundaryDrag'
import { useWorkflowConnectionInteractions } from '../canvas/useWorkflowConnectionInteractions'
import { useWorkflowEdgeHandles } from '../canvas/useWorkflowEdgeHandles'
import { useWorkflowNodeDrag } from '../canvas/useWorkflowNodeDrag'
import { useWorkflowPortConnections } from '../canvas/useWorkflowPortConnections'
import { useWorkflowStageGuards } from '../canvas/useWorkflowStageGuards'
import type { WorkflowLiteGraphAdapter } from '../canvas/graph-engine/litegraph-adapter'
import { useWorkflowConnectionRules } from '../connections/useWorkflowConnectionRules'
import { useWorkflowContextMenu, type WorkflowContextMenuState } from '../context/useWorkflowContextMenu'
import { useWorkflowGraphGeometry, type WorkflowGraphLinkView } from '../geometry/useWorkflowGraphGeometry'
import {
  useWorkflowPreviewDisplays,
  type PreviewImageInteractionApplyEvent,
  type PreviewNodeDisplay,
  type PreviewViewerImage,
} from '../preview/useWorkflowPreviewDisplays'
import { useWorkflowPreviewInputHelpers } from '../preview/useWorkflowPreviewInputHelpers'
import { getPreviewImageRefTransportKindOptions, useWorkflowPreviewInputs } from '../preview/useWorkflowPreviewInputs'
import { formatPreviewRunStatusLabel, useWorkflowPreviewValidation } from '../preview/useWorkflowPreviewValidation'
import { buildPreviewNodeDurationIndex } from '../preview/workflow-preview-node-timings'
import { useWorkflowDocumentBuilder } from '../documents/useWorkflowDocumentBuilder'
import { workflowDocumentKey as documentKey } from '../documents/workflow-document-key'
import {
  createWorkflowAppDocument,
  parseWorkflowAppDocumentV1,
  retargetWorkflowAppDocument,
  downloadWorkflowAppDocument,
  WORKFLOW_APP_DOCUMENT_FORMAT,
  WORKFLOW_DOCUMENT_MAX_BYTES,
  WorkflowDocumentLimitError,
  type WorkflowAppDocumentV1,
} from '../documents/workflow-app-document'
import { nextTick } from 'vue'
import { useWorkflowDocumentLoader } from '../documents/useWorkflowDocumentLoader'
import { useWorkflowNewAppDraft } from '../documents/useWorkflowNewAppDraft'
import { useWorkflowGraphPanelState } from '../panels/useWorkflowGraphPanelState'
import { useWorkflowInspectorPanel } from '../panels/useWorkflowInspectorPanel'
import { useWorkflowInspectorViewModel } from '../panels/useWorkflowInspectorViewModel'
import { useWorkflowEditorKeyboard } from '../shell/useWorkflowEditorKeyboard'
import { useWorkflowEditorLifecycle } from '../shell/useWorkflowEditorLifecycle'
import { useWorkflowToolbarStatus } from '../shell/useWorkflowToolbarStatus'
import { useWorkflowPublicBindings, type WorkflowBoundaryKind } from '../bindings/useWorkflowPublicBindings'
import { useWorkflowBindingEditorActions } from '../bindings/useWorkflowBindingEditorActions'
import { useWorkflowBoundaryNodes, type WorkflowBoundaryNodeView } from '../bindings/useWorkflowBoundaryNodes'
import { useWorkflowGraphDeletion } from '../graph/useWorkflowGraphDeletion'
import { useWorkflowGraphGroups } from '../graph/useWorkflowGraphGroups'
import { useWorkflowGraphNotes } from '../notes/useWorkflowGraphNotes'
import { useWorkflowRequestImageInputs } from '../graph/useWorkflowRequestImageInputs'
import { useWorkflowNodeDisplayHelpers } from '../nodes/useWorkflowNodeDisplayHelpers'
import { useWorkflowGraphNodeViews, type WorkflowGraphNodeView } from '../nodes/useWorkflowGraphNodeViews'
import { useWorkflowNodeClipboard } from '../nodes/useWorkflowNodeClipboard'
import { useWorkflowNodePicker } from '../nodes/useWorkflowNodePicker'
import {
  buildInitialNodeParameters,
  useWorkflowNodeParameters,
  type WorkflowNodeParameterSelectValue,
} from '../parameters/useWorkflowNodeParameters'
import { useWorkflowDeploymentInstancePicker } from '../parameters/useWorkflowDeploymentInstancePicker'
import { useWorkflowPreflight } from '../validation/useWorkflowPreflight'
import {
  buildWorkflowAppModeDisplayCandidates,
  readWorkflowAppModeConfig,
  writeWorkflowAppModeConfig,
  type WorkflowAppModeConfig,
} from '../app-mode/workflow-app-mode'
import { useWorkflowEditorActions } from '../actions/useWorkflowEditorActions'
import { useWorkflowSaveRunFeedback } from '../actions/useWorkflowSaveRunFeedback'
import { useWorkflowSaveRunOrchestration } from '../actions/useWorkflowSaveRunOrchestration'
import { useWorkflowSelectionState } from '../selection/useWorkflowSelectionState'
import type { WorkflowAppDocument } from '../services/workflow-app.service'
import { checkWorkflowEntries, getWorkflowAppVersion, publishWorkflowAppVersion } from '../services/workflow-application.service'
import { useWorkflowTitleUpdate } from '../documents/useWorkflowTitleUpdate'
import { validateRequiredInputConnections } from '../validation/required-inputs'
import { uploadWorkflowPromptMask } from '../services/workflow-runtime.service'
import {
  buildAppliedMaskBinding,
  isAppliedMaskBinding,
  type AppliedMaskBinding,
} from '../interactions/maskEditorInteraction'
import type { WorkflowJsonObject, FlowApplicationBinding, WorkflowGraphEdge, WorkflowGraphGroup, WorkflowGraphInput, WorkflowGraphNode, WorkflowGraphNote, WorkflowGraphOutput, WorkflowNodeCatalogResponse } from '../types'

type AppBoundaryKind = WorkflowBoundaryKind
type SelectValue = WorkflowNodeParameterSelectValue
type GraphLinkView = WorkflowGraphLinkView
type GraphNodeView = WorkflowGraphNodeView

type ContextMenuState = WorkflowContextMenuState<AppBoundaryKind>

type AppBoundaryNodeView = WorkflowBoundaryNodeView

const { t, locale } = useI18n()
const route = useRoute()
const router = useRouter()
const preferencesStore = usePreferencesStore()
const projectStore = useProjectStore()
const {
  saving,
  previewing,
  previewCancelling,
  cancelPreviewRun,
  restorePreviewRun,
  retryPreviewResult,
  previewQueryError,
  previewDisplayError,
  previewDisplayState,
  previewResultsExpired,
  setPreviewFeedback,
  errorMessage,
  statusMessage,
  lastPreviewRun,
  saveWorkflowDocument,
  runWorkflowPreview,
  isPreviewNode,
  clearActionMessages,
  setActionError,
  setActionStatus,
  resetPreviewRun,
} = useWorkflowEditorActions({ confirm: confirmOperationReview })

const currentLocale = computed<SupportedLocale>(() => {
  const value = typeof locale.value === 'string' ? locale.value : 'en-US'
  return value === 'zh-CN' || value === 'en-US' || value === 'ja-JP' || value === 'ko-KR' ? value : 'en-US'
})

const loading = ref(false)
const WorkflowAppModeConfigDialog = defineAsyncComponent(() => import('../components/WorkflowAppModeConfigDialog.vue'))
const WorkflowPublishDialog = defineAsyncComponent(() => import('../components/WorkflowPublishDialog.vue'))
const WorkflowDeploymentInstancePickerDialog = defineAsyncComponent(() => import('../components/WorkflowDeploymentInstancePickerDialog.vue'))
const WorkflowVersionHistoryPanel = defineAsyncComponent(() => import('../components/WorkflowVersionHistoryPanel.vue'))
const WorkflowPreviewViewers = defineAsyncComponent(() => import('../components/WorkflowPreviewViewers.vue'))
const publishingVersion = ref(false)
const publishDialogOpen = ref(false)
const publishEntries = shallowRef<unknown[]>([])
const checkingEntries = ref(false)
const entryCheckError = ref('')
const publishDialogError = ref<string | null>(null)
const imageInteractionApplying = ref(false)
const nodeCatalog = ref<WorkflowNodeCatalogResponse | null>(null)
const workflowApp = ref<WorkflowAppDocument | null>(null)
const editorDocumentId = ref<string>(crypto.randomUUID())
const appModeConfig = ref<WorkflowAppModeConfig | null>(null)
const importedUnsaved = ref(false)
const appModeConfigEdited = ref(false)
const appModeConfigDialogOpen = ref(false)
const graphNodes = ref<GraphNodeView[]>([])
provide(parameterNumericItemsKey, {})
provide(parameterDraftIssuesKey,(nodeId,parameter,value)=>{
  const nodes=graphNodes.value.map(({node})=>node.node_id===nodeId?{...node,parameters:{...node.parameters,[parameter]:value}}:node)
  return builtinRecipeIssues(nodes, graphEdges.value, locale.value === 'zh-CN').map(issue=>`${issue.nodeId} / ${issue.message}`)
})
provide(parameterPreviewStateKey, () => ({runId:lastPreviewRun.value?.preview_run_id ?? '', inputRevision:inputRevision.value, succeeded:!previewing.value && !previewResultsExpired.value && lastPreviewRun.value?.state === 'succeeded',error:errorMessage.value,phase:previewing.value?'running':!lastPreviewRun.value?'idle':previewResultsExpired.value?'stale':lastPreviewRun.value.state==='succeeded'?'ready':'failed'}))
provide(parameterEditorSourcesKey, (nodeId) => {
  const sources: ParameterEditorSources = {}
  for (const edge of graphEdges.value) {
    if (edge.target_node_id !== nodeId) continue
    const source = graphNodes.value.find((item) => item.node.node_id === edge.source_node_id)?.node
    if (source) {
      const outputs = !previewing.value && !previewResultsExpired.value && lastPreviewRun.value?.state === 'succeeded'
        ? lastPreviewRun.value.node_records.find(record => record.node_id === source.node_id)?.outputs
        : undefined;
      (sources[edge.target_port] ??= []).push({
        nodeId: source.node_id,
        nodeTypeId: source.node_type_id,
        parameters: source.parameters,
        outputPort: edge.source_port,
        previewOutput: outputs && typeof outputs === 'object' && !Array.isArray(outputs)
          ? (outputs as Record<string, unknown>)[edge.source_port] : undefined,
      })
    }
  }
  return sources
})
const graphEdges = ref<WorkflowGraphEdge[]>([])
const ExecutionGroupDrawer = defineAsyncComponent(() => import('../project/ExecutionGroupDrawer.vue'))
const groupNodeId = ref('')
const groupDraft = ref<ExecutionGroup[] | null>(null)
const entryNodes = computed(() => graphNodes.value.map(view => view.node))
const groupNode = computed(() => groupNodeId.value ? entryNodes.value.find(n => n.node_id === groupNodeId.value) : undefined)
const editorGroups = computed(() => groupDraft.value ?? executionGroups(workflowApp.value?.graphDocument.template))
const groupLabel = (id: string) => editorGroups.value.find(g => g.group_id === id)?.name
  || (id === 'default' ? entryMessages[currentLocale.value].defaultGroup : id)
provide(groupEditorKey, { edit: id => { groupNodeId.value = id }, label: groupLabel })
const highlightedBranch = computed(() => {
  const current = groupNodeId.value || (previewEntryPickerOpen.value ? previewEntryId.value : selectedNodeId.value)
  if (!current || !previewEntries.value.some(item => item.value === current)) return undefined
  return entryBranch(current, entryNodes.value, graphEdges.value)
})
function applyGroup(groups: ExecutionGroup[], group_id: string, independent: boolean) {
  const current = graphNodes.value.find(v => v.node.node_id === groupNodeId.value)
  if (!current || documentBusy.value || !deviceSession.hasScopes(['workflows:write'])) return
  groupDraft.value = groups
  updateNodeParametersByName(current, { group_id, allow_when_degraded: independent }, true)
  groupNodeId.value = ''
}
const deviceSession = useSessionStore()
const { t: deviceText } = useI18n({ useScope: 'local', messages: deviceMessages })
function pendingDeviceMessage() { return deviceText('pending') }
function deviceBinding(id: string): Binding | undefined {
  const current = graphNodes.value.find(v => v.node.node_id === id)
  if (!current) return
  const action = current.definition?.metadata?.device_operation_v1 as Binding['action']
  const source = graphEdges.value.find(edge => edge.target_node_id === id && edge.target_port === 'device')
  const resource = graphNodes.value.find(v => v.node.node_id === source?.source_node_id && v.definition?.metadata?.device_resource_v1)
  const owners = action ? [] : [...usingGroups(current.node.node_id, entryNodes.value, graphEdges.value)]
    .map(value => ({ value, label: groupLabel(value) }))
  const provider = current.definition?.metadata?.device_resource_v1 as {driver: string} | undefined
  if (!action && !provider) return
  return { node: current.node, driver: (action || provider)!.driver, action, resource: resource?.node.parameters, owners }
}
function applyDeviceBinding(id: string, values: Record<string,unknown>) {
  const current = graphNodes.value.find(v => v.node.node_id === id)
  if (!current || documentBusy.value || !deviceSession.hasScopes(['workflows:write'])) return
  updateNodeParametersByName(current, values, true)
}
const graphGroups = ref<WorkflowGraphGroup[]>([])
const graphNotes = ref<WorkflowGraphNote[]>([])
const templateInputs = ref<WorkflowGraphInput[]>([])
const templateOutputs = ref<WorkflowGraphOutput[]>([])
const contextMenu = ref<ContextMenuState | null>(null)
const complexParameterDrafts = ref<Record<string, string>>({})
const editorTitleEditing = ref(false)
const editorTitleDraft = ref('')
const canvasRef = ref<HTMLElement | null>(null)
const toolbarRef = ref<{ $el: HTMLElement } | null>(null)

function readGraphFitArea() {
  const stage = canvasRef.value
  if (!stage) return null

  const bounds = stage.getBoundingClientRect()
  const toolbar = toolbarRef.value?.$el.getBoundingClientRect()
  const panel = stage.querySelector('.workflow-editor-side-panel')?.getBoundingClientRect()
  const dock = stage.querySelector('.workflow-graph-navigation-dock')?.getBoundingClientRect()
  const top = Math.max(bounds.top, toolbar?.bottom ?? bounds.top)
  const right = Math.min(bounds.right, panel?.left ?? bounds.right)
  const bottom = dock && dock.left < right ? Math.min(bounds.bottom, dock.top) : bounds.bottom
  const width = right - bounds.left
  const height = bottom - top
  return width > 0 && height > 0 ? { x: 0, y: top - bounds.top, width, height } : null
}

const {
  shouldIgnoreStagePointer,
  shouldIgnoreStageWheelTarget,
} = useWorkflowStageGuards()
const {
  inspectorCollapsed,
  collapseInspector,
  expandInspector,
} = useWorkflowInspectorPanel()

function toggleInspector(): void {
  if (history.open.value) history.close()
  if (inspectorCollapsed.value) {
    expandInspector()
    return
  }
  collapseInspector()
}

function handleGraphNodeSelection(nodeId: string, event?: MouseEvent): void {
  clearNoteSelection()
  clearGroupSelection()
  handleNodeClick(nodeId, event)
}

function handleGraphLinkSelection(link: GraphLinkView): void {
  clearNoteSelection()
  selectGraphLink(link)
}

function handleBoundarySelection(boundaryKind: AppBoundaryKind): void {
  clearNoteSelection()
  selectApplicationBoundary(boundaryKind)
}

const previewEntryId = ref('')
const previewEntryPickerOpen = ref(false)
const previewEntries = computed(() => graphNodes.value
  .filter(({ node }) => node.enabled !== false && node.node_type_id.startsWith('core.event.'))
  .map(view => ({
    value: view.node.node_id,
    label: [readGraphNodeTitle(view), view.node.parameters.display_name, view.node.node_id].filter(Boolean).join(' · '),
  })))
watch(workflowApp, () => {
  groupDraft.value = null
  groupNodeId.value = ''
  previewEntryId.value = ''
  previewEntryPickerOpen.value = false
})

async function confirmEntryPreview(): Promise<void> {
  if (previewDisabled.value || !previewEntries.value.some(item => item.value === previewEntryId.value)) return
  previewEntryPickerOpen.value = false
  await runPreview({ entryId: previewEntryId.value })
}

async function requestPreviewRun(): Promise<void> {
  if (previewDisabled.value) return
  history.close()
  expandInspector()
  const entries = previewEntries.value
  if (!entries.length) {
    if (graphNodes.value.some(({ node }) => node.node_type_id.startsWith('core.event.'))) {
      setActionError(t('workflowEditor.actions.noPreviewEntry'))
      return
    }
    return void await runPreview()
  }
  if (!entries.some(item => item.value === previewEntryId.value)) previewEntryId.value = entries[0]!.value
  if (entries.length === 1) await confirmEntryPreview()
  else previewEntryPickerOpen.value = true
}
const {
  readGraphNodeTitle,
  readNodePortLabel,
  readNodeParameterLabel,
  nodePortRows,
} = useWorkflowNodeDisplayHelpers({
  currentLocale,
  graphEdges,
})
const graphTheme = computed(() => preferencesStore.theme)
const {
  nodeDefinitionsById,
  nodePickerDefinitions,
  buildDefaultGraphNodeWidth,
  buildGraphNodeView,
  buildGraphNodeViews,
} = useWorkflowGraphNodeViews({
  nodeCatalog,
  graphEdges,
})
const {
  minimapVisible,
  viewportX,
  viewportY,
  viewportScale,
  viewportScalePercent,
  stageSize,
  worldTransformStyle,
  minimapNodes,
  minimapViewportStyle,
  screenToWorld,
  handleStageWheel,
  fitView,
  zoomIn,
  zoomOut,
  focusGraphNode,
  resetView,
  toggleMinimap,
  startMinimapNavigation,
  stopMinimapNavigation,
  updateStageSize,
} = useWorkflowCanvasViewport<GraphNodeView, AppBoundaryNodeView>({
  canvasRef,
  graphNodes,
  graphNotes,
  readBoundaryNodes: () => appBoundaryNodes.value,
  readNodeId: (node) => node.node.node_id,
  readNodeHeight: (node) => nodeVisualHeight(node),
  readBoundaryHeight: (boundary) => boundaryNodeHeight(boundary),
  readFitArea: readGraphFitArea,
  readResetTarget: () => {
    const entryBoundary = appBoundaryNodes.value.find((boundary) => boundary.kind === 'entry')
    if (!entryBoundary) return null
    return {
      x: entryBoundary.x,
      y: entryBoundary.y,
      width: entryBoundary.width,
      height: boundaryNodeHeight(entryBoundary),
    }
  },
  selectNode: (nodeId) => {
    selectNode(nodeId)
  },
  shouldIgnoreWheelTarget: shouldIgnoreStageWheelTarget,
  clearTransientUi: () => {
    contextMenu.value = null
    nodePicker.value = null
  },
})
const nodeViewport = computed(() => workflowVisibleRect(
  viewportX.value, viewportY.value, viewportScale.value, stageSize.value.width, stageSize.value.height,
))
const {
  nodePicker,
  nodePickerTitle,
  nodePickerRequiredPortDirection,
  nodePickerRequiredPayloadTypeId,
  addGraphNode,
  createGraphNodeId,
  openNodePickerFromContextMenu,
  openNodePickerFromConnectionDraft,
  closeNodePicker,
  selectNodeFromPicker,
} = useWorkflowNodePicker<GraphNodeView, ContextMenuState>({
  graphNodes,
  contextMenu,
  createNodeView: ({ definition, nodeId, x, y, index }) => {
    const node: WorkflowGraphNode = {
      node_id: nodeId,
      node_type_id: definition.node_type_id,
      parameters: buildInitialNodeParameters(definition),
      enabled: true,
      ui_state: { x, y, width: buildDefaultGraphNodeWidth(definition) },
      metadata: {},
    }
    return buildGraphNodeView(node, index, new Map([[nodeId, { x, y }]]))
  },
  screenToWorld,
  getConnectionDraftPayloadTypeId: (draft) => getConnectionDraftPayloadTypeId(draft),
  connectConnectionDraftToNewNode: (draft, graphNode) => connectConnectionDraftToNewNode(draft, graphNode),
  setSelection: (selection) => {
    setSelection(selection)
  },
  setStatusMessage: (message) => {
    statusMessage.value = message
  },
  setErrorMessage: (message) => {
    errorMessage.value = message
  },
  readAddNodeTitle: () => t('workflowEditor.nodePicker.addNode'),
  readSelectAndConnectTitle: () => t('workflowEditor.nodePicker.selectAndConnect'),
})
const { startStagePan, stopStagePan } = useWorkflowCanvasPan({
  viewportX,
  viewportY,
  shouldIgnorePointerTarget: shouldIgnoreStagePointer,
  beforeStart: () => {
    contextMenu.value = null
    nodePicker.value = null
  },
})
const {
  activeImageViewer,
  activePreviewTable,
  activePreviewJson,
  refreshPreviewNodeDisplays,
  cancelPendingDisplayRefresh,
  revokePreviewImageObjectUrls,
  getPreviewNodeDisplay,
  readPreviewNodeDisplayTooltip,
  openPreviewDisplayViewer,
  openImageViewer,
  synchronizePreviewImageInteractionParameters,
  replaceMaskInteractionTool,
  openPreviewJsonViewer,
  closeImageViewer,
  closePreviewTableViewer,
  closePreviewJsonViewer,
} = useWorkflowPreviewDisplays()
provide(parameterCloudPreviewsKey, () => {
  if (previewing.value || lastPreviewRun.value?.state !== 'succeeded') return []
  return graphNodes.value.flatMap(({node, inputs, outputs}) => {
    const display = getPreviewNodeDisplay(node.node_id)
    return (display?.variants ?? (display ? [display] : [])).filter(d =>
      !d.stale && d.previewRunId === lastPreviewRun.value?.preview_run_id && d.cloudProjectId && d.payload.type === 'point-cloud-preview' && d.payload.state === 'ready',
    ).map(d => {
      const input=d.outputName.endsWith('.input-preview')
      const portName = d.outputName.replace(/\.editor-preview$/, '')
      const output = outputs.find(port => port.payload_type_id === 'point-cloud-ref.v1' && port.name === portName)
      const cloudPorts = inputs.filter(port => port.payload_type_id === 'point-cloud-ref.v1')
      const sources = graphEdges.value.filter(edge => edge.target_node_id === node.node_id &&
        cloudPorts.some(port => port.name === edge.target_port))
      // 多个输入可能来自不同坐标系。没有显式端口且输入来源不唯一时，不推测原始点云。
      const edge = sources.length === 1 ? sources[0] : undefined
      return {id:`${d.nodeId}:${d.outputName}`,label:d.title,projectId:d.cloudProjectId!,payload:d.payload,
        sourceNodeId:input||output?d.nodeId:edge?.source_node_id,sourcePort:input?d.outputName.slice(0,-14):output?.name??edge?.source_port}
    })
  })
})
provide(parameterInputDisplaysKey,(nodeId,inputPort)=>{
  if(previewing.value||previewResultsExpired.value||lastPreviewRun.value?.state!=='succeeded')return []
  const runId=lastPreviewRun.value.preview_run_id
  const edges=graphEdges.value.filter(edge=>edge.target_node_id===nodeId&&edge.target_port===inputPort)
  if(edges.length>1)return []
  const source=edges[0],display=getPreviewNodeDisplay(source?.source_node_id??nodeId)
  return (display?.variants??(display?[display]:[])).filter(d=>!d.stale&&d.previewRunId===lastPreviewRun.value?.preview_run_id&&d.outputName===`${source?.source_port??inputPort}.input-preview`)
    .map(d=>({runId,payload:d.payload,image:d.image??undefined}))
})
provide(parameterInputPreviewKey,async(nodeId,inputPort,inspectionParameters,isCurrent,inputDisplay)=>{await runPreview({targetNodeId:nodeId,inputPort,inputInspectionParameters:inspectionParameters,isCurrent,inputDisplay})})
provide(parameterNodePreviewKey,async(nodeId,parameters,isCurrent)=>{await runPreview({targetNodeId:nodeId,nodePreviewParameters:parameters,isCurrent})})
provide(parameterPreviewResetKey,resetPreviewRun)
const {
  previewInputState,
  inputRevision,
  hasPreviewBindingValue,
  initializePreviewInputs,
  setPreviewInputStateForBinding,
  renamePreviewInputState,
  removePreviewInputState,
  removePreviewInputStates,
  addPreviewValueField,
  removePreviewValueField,
  setPreviewImageRefTransportKind: updatePreviewImageRefTransportKind,
  buildPreviewInputBindings: buildPreviewInputBindingsPayload,
} = useWorkflowPreviewInputs({ getBindingPayloadTypeId })
const {
  applicationBindingsDraft,
  boundaryPositions,
  appInputBindings,
  appOutputBindings,
  templateInputById,
  templateOutputById,
  initializePublicBindings,
  writeBoundaryPositionsToMetadata,
  getBindingPayloadTypeId: readPublicBindingPayloadTypeId,
  bindingDisplayName,
  bindingKindSelectOptions,
  renameApplicationBinding,
  setBindingDisplayName,
  updateApplicationBindingRequired,
  deleteApplicationBinding: deletePublicApplicationBinding,
  resetBoundaryPosition,
} = useWorkflowPublicBindings({
  templateInputs,
  templateOutputs,
  renamePreviewInputState,
  removePreviewInputState,
})
const {
  selectedNodeIds,
  selectedGroupIds,
  selectNodes,
  selectedNodeId,
  selectedEdgeId,
  selectedBoundaryKind,
  selectedNode,
  selectedEdge,
  readSelection,
  setSelection,
  clearTransientUi,
  selectNode,
  handleNodeClick,
  suppressNodeClickOnce,
  selectEdge,
  selectGraphLink,
  isGraphLinkSelected,
  selectApplicationBoundary,
  restoreSelectionAfterGraphRefresh,
} = useWorkflowSelectionState<GraphNodeView>({
  graphNodes,
  graphEdges,
  graphGroups,
  readNodeId: (node) => node.node.node_id,
  clearConnectionDraft: () => {
    connectionDraft.value = null
  },
  clearContextMenu: () => {
    contextMenu.value = null
  },
  clearNodePicker: () => {
    nodePicker.value = null
  },
})
const {
  updateBindingIdFromEvent,
  updateBindingDisplayNameFromEvent,
  updateBindingKindFromValue,
  updateBindingRequiredFromEvent,
  updateBindingDescriptionFromEvent,
  updateBindingRequestSchemaFromEvent,
  updateBindingMediaTypesFromEvent,
  updateBindingCharsetFromEvent,
  updateBindingPositiveLimitFromEvent,
  deleteApplicationBinding,
  deleteContextApplicationBinding,
  resetContextBoundaryPosition,
} = useWorkflowBindingEditorActions({
  applicationBindingsDraft,
  selectedBoundaryKind,
  contextMenu,
  nodePicker,
  renameApplicationBinding,
  setBindingDisplayName,
  updateApplicationBindingRequired,
  deletePublicApplicationBinding,
  resetBoundaryPosition,
  selectApplicationBoundary,
  setStatusMessage: (message) => {
    statusMessage.value = message
  },
  setErrorMessage: (message) => {
    errorMessage.value = message
  },
})
const {
  appEntryBoundaryId,
  appResultBoundaryId,
  appBoundaryNodes,
  selectedBoundaryBindings,
  selectedBoundaryTitle,
  boundaryNodeHeight,
  boundaryPortY,
  boundaryPortX,
  isBoundaryPortConnected,
} = useWorkflowBoundaryNodes({
  graphNodes,
  selectedBoundaryKind,
  boundaryPositions,
  appInputBindings,
  appOutputBindings,
  templateInputById,
  templateOutputById,
})
const {
  selectBoundaryBinding,
  isMinimapNodeSelected: isRegularMinimapNodeSelected,
} = useWorkflowGraphPanelState({
  selectedNodeId,
  selectedBoundaryKind,
  appEntryBoundaryId,
  appResultBoundaryId,
  selectApplicationBoundary,
  setStatusMessage: (message) => {
    statusMessage.value = message
  },
})
const {
  portsCanConnect,
  findInputEdge,
  findOutputEdge,
  getConnectionDraftPayloadTypeId,
  connectConnectionDraftToNewNode,
  connectDraftToPort,
  connectOutputToInput,
} = useWorkflowConnectionRules({
  graphNodes,
  graphEdges,
  templateInputs,
  templateOutputs,
  appInputBindings,
  appOutputBindings,
  templateInputById,
  templateOutputById,
  appEntryBoundaryId,
  appResultBoundaryId,
  getBindingPayloadTypeId,
  setPreviewInputStateForBinding,
  setSelection,
  selectApplicationBoundary,
  setStatusMessage: (message) => {
    statusMessage.value = message
  },
  setErrorMessage: (message) => {
    errorMessage.value = message
  },
})
const appModeDisplayCandidates = computed(() => buildWorkflowAppModeDisplayCandidates(
  graphNodes.value.map((item) => item.node),
  nodeDefinitionsById.value,
  graphEdges.value,
))

function locatePresentationNode(nodeId: string): void {
  appModeConfigDialogOpen.value = false
  selectNode(nodeId)
  focusGraphNode(nodeId)
}

watch(
  () => workflowApp.value?.applicationDocument.application.metadata,
  (metadata) => {
    appModeConfigEdited.value = false
    appModeConfig.value = metadata ? readWorkflowAppModeConfig(metadata) : null
  },
  { immediate: true },
)

function applyAppModeConfig(config: WorkflowAppModeConfig): void {
  appModeConfigEdited.value = true
  appModeConfig.value = config
  appModeConfigDialogOpen.value = false
  statusMessage.value = t('workflowEditor.appMode.configured')
}

function removeAppModeConfig(): void {
  appModeConfigEdited.value = true
  appModeConfig.value = null
  appModeConfigDialogOpen.value = false
  statusMessage.value = t('workflowEditor.appMode.removed')
}

function isMinimapNodeSelected(nodeId: string): boolean {
  if (nodeId.startsWith('note:')) return selectedNoteId.value === nodeId.slice(5)
  return isRegularMinimapNodeSelected(nodeId)
}
const {
  selectedNoteId,
  editingNoteId,
  createNoteAt,
  selectNote,
  clearNoteSelection,
  beginEdit: beginNoteEdit,
  finishEdit: finishNoteEdit,
  cancelEdit: cancelNoteEdit,
  toggleCollapsed: toggleNoteCollapsed,
  toggleLocked: toggleNoteLocked,
  updateTone: updateNoteTone,
  copyNote,
  deleteNote,
  startDrag: startNoteDrag,
  startResize: startNoteResize,
} = useWorkflowGraphNotes({
  graphNotes,
  graphGroups,
  screenToWorld,
  clearOtherSelection: () => {
    setSelection({ nodeId: null, edgeId: null, boundaryKind: null })
    clearGroupSelection()
    contextMenu.value = null
    nodePicker.value = null
  },
})

watch([selectedNodeIds, selectedEdgeId, selectedBoundaryKind], ([nodeIds, edgeId, boundaryKind]) => {
  if (nodeIds.size || edgeId || boundaryKind) { clearNoteSelection(); clearGroupSelection() }
})

function openNoteContextMenu(event: MouseEvent, note: WorkflowGraphNote): void {
  selectNote(note.note_id)
  const position = screenToWorld(event.clientX, event.clientY)
  contextMenu.value = {
    x: event.clientX,
    y: event.clientY,
    worldX: position.x,
    worldY: position.y,
    nodeId: null,
    edgeId: null,
    noteId: note.note_id,
    port: null,
  }
}

function addNoteFromContextMenu(): void {
  const menu = contextMenu.value
  if (!menu) return
  const note = createNoteAt(menu.worldX, menu.worldY)
  contextMenu.value = null
  if (!note) setActionError(t('workflowEditor.feedback.noteLimitReached'))
}

function readContextNote(): WorkflowGraphNote | null {
  const noteId = contextMenu.value?.noteId ?? selectedNoteId.value
  return noteId ? graphNotes.value.find((note) => note.note_id === noteId) ?? null : null
}

function editContextNote(): void {
  const note = readContextNote()
  if (note) beginNoteEdit(note.note_id)
  contextMenu.value = null
}

function copyContextNote(): void {
  const note = readContextNote()
  if (note) copyNote(note.note_id)
  contextMenu.value = null
}

function toggleContextNoteLock(): void {
  const note = readContextNote()
  if (note) toggleNoteLocked(note)
  contextMenu.value = null
}

function toggleContextNoteCollapse(): void {
  const note = readContextNote()
  if (note) toggleNoteCollapsed(note)
  contextMenu.value = null
}

function deleteContextNote(): void {
  const note = readContextNote()
  if (note) deleteNote(note.note_id)
  contextMenu.value = null
}

function deleteSelectedNote(): void {
  if (selectedNoteId.value) deleteNote(selectedNoteId.value)
}

function updateNoteTitle(note: WorkflowGraphNote, value: string): void {
  if (note.locked) return
  note.title = value
}

function updateNoteContent(note: WorkflowGraphNote, value: string): void {
  if (note.locked) return
  note.content = value
}

function handleGroupSelection(groupId: string): void {
  if (selectedGroupIds.value.has(groupId)) return
  clearNoteSelection()
  setSelection({ nodeId: null, edgeId: null, boundaryKind: null })
  selectGroup(groupId)
}

function handleGroupDrag(event: MouseEvent, group: WorkflowGraphGroup): void {
  if (event.button !== 0 || event.ctrlKey || documentBusy.value || connectionDraft.value) return
  if (selectedGroupIds.value.has(group.group_id)) {
    const node = graphNodes.value.find(n => group.member_node_ids.includes(n.node.node_id))
    if (node) startNodeDrag(event, node)
  } else {
    handleGroupSelection(group.group_id)
    startGroupDrag(event, group)
  }
}

function readInputSourceLabel(nodeId: string, portName: string): string {
  const edge = findInputEdge(nodeId, portName)
  if (edge) {
    const sourceNode = graphNodes.value.find((node) => node.node.node_id === edge.source_node_id)
    const sourcePort = sourceNode?.outputs.find((port) => port.name === edge.source_port)
    const nodeLabel = sourceNode ? readGraphNodeTitle(sourceNode) : edge.source_node_id
    const portLabel = sourcePort ? readNodePortLabel(sourcePort) : edge.source_port
    return `${nodeLabel} / ${portLabel}`
  }
  const templateInput = templateInputs.value.find((input) => input.target_node_id === nodeId && input.target_port === portName)
  if (!templateInput) return ''
  const binding = appInputBindings.value.find((item) => item.template_port_id === templateInput.input_id)
  return binding ? bindingDisplayName(binding) : templateInput.display_name || templateInput.input_id
}

const {
  deleteGraphNode,
  deleteGraphNodes,
  deleteGraphEdge,
} = useWorkflowGraphDeletion({
  graphNodes,
  graphEdges,
  graphGroups,
  templateInputs,
  templateOutputs,
  applicationBindingsDraft,
  removePreviewInputStates,
  setSelection,
  clearTransientUi,
  setStatusMessage: (message) => {
    statusMessage.value = message
  },
})
const {
  contextMenuStyle,
  clearContextMenu,
  openGraphLinkContextMenu,
  selectPortEndpoint,
  exposeContextPortAsAppInput,
  exposeContextPortAsAppOutput,
  exposeNodeInputAsAppInput,
  deleteSelectedNode,
  deleteSelectedEdge,
  openNodeContextMenu,
  openPortContextMenu,
  openBoundaryContextMenu,
  openBoundaryPortContextMenu,
  openStageContextMenu,
} = useWorkflowContextMenu<GraphNodeView, AppBoundaryNodeView, GraphLinkView, AppBoundaryKind>({
  workflowApp,
  graphNodes,
  graphEdges,
  templateInputs,
  templateOutputs,
  applicationBindingsDraft,
  contextMenu,
  nodePicker,
  screenToWorld,
  findInputEdge,
  findOutputEdge,
  readSelectedNodeIds: () => selectedNodeIds.value,
  deleteGraphNodes: ids => deleteGraphNodes(ids, selectedGroupIds.value),
  isBusy: () => documentBusy.value,
  readSelectedNodeId: () => selectedNodeId.value,
  readSelectedEdgeId: () => selectedEdgeId.value,
  setPreviewInputStateForBinding,
  setSelection,
  selectNode,
  selectEdge,
  selectApplicationBoundary,
  deleteGraphNode,
  deleteGraphEdge,
  shouldIgnoreStagePointer,
  setStatusMessage: (message) => {
    statusMessage.value = message
  },
  setErrorMessage: (message) => {
    errorMessage.value = message
  },
})
const {
  connectionDraft,
  startPortConnectionDraft,
  stopPortConnection,
} = useWorkflowPortConnections({
  screenToWorld,
  connectDraftToPort,
  openNodePickerFromConnectionDraft,
  suppressNodeClickOnce,
  clearNodePicker: () => {
    nodePicker.value = null
  },
})
const {
  boundaryDragState,
  startBoundaryDrag,
  stopBoundaryDrag,
} = useWorkflowBoundaryDrag<AppBoundaryKind>({
  screenToWorld,
  canStart: () => !connectionDraft.value,
  onStart: (boundaryKind) => {
    selectApplicationBoundary(boundaryKind)
  },
  updateBoundaryPosition: (boundaryKind, position) => {
    boundaryPositions.value = {
      ...boundaryPositions.value,
      [boundaryKind]: position,
    }
  },
})
const liteGraphAdapter = shallowRef<WorkflowLiteGraphAdapter | null>(null)

const graphNodeHeaderHeight = 60
const graphPortRowHeight = 30
const graphPortInsetX = 18
const graphNodePreviewFrameHeight = 28
const graphNodePreviewImageHeight = 140
const graphNodePreviewDataHeight = 176
const graphNodePreviewGalleryColumns = 2
const graphNodePreviewGalleryItemHeight = 72
const graphNodePreviewGalleryGap = 6
const imageRefTransportKindOptions = computed(() => getPreviewImageRefTransportKindOptions())
const graphNodeWidgetRowHeight = 34
const graphNodeJsonWidgetRowHeight = 126
const graphNodeWidgetGap = 6
const graphNodeWidgetPaddingTop = 6
const graphNodeWidgetPaddingBottom = 10

const selectedProjectId = computed(() => projectStore.selectedProjectId)
const {
  open: deploymentPickerOpen,
  loading: deploymentPickerLoading,
  errorMessage: deploymentPickerErrorMessage,
  taskType: deploymentPickerTaskType,
  deployments: deploymentPickerDeployments,
  selectedDeploymentId: deploymentPickerSelectedId,
  selectedDeployment: deploymentPickerSelectedDeployment,
  configuredDeploymentId: deploymentPickerConfiguredId,
  configuredDeploymentMissing: deploymentPickerConfiguredMissing,
  openForNode: openDeploymentInstancePicker,
  close: closeDeploymentInstancePicker,
  refresh: refreshDeploymentInstancePicker,
  selectDeployment: selectDeploymentInstance,
  applySelectedDeployment: applySelectedDeploymentInstance,
} = useWorkflowDeploymentInstancePicker<GraphNodeView>({
  selectedProjectId,
  readNodeTitle: readGraphNodeTitle,
  setStatusMessage: (message) => {
    statusMessage.value = message
  },
  setErrorMessage: (message) => {
    errorMessage.value = message
  },
  translate: (key, params) => t(key, params ?? {}),
})
const routeApplicationId = computed(() => (typeof route.params.applicationId === 'string' ? route.params.applicationId : ''))
watch([workflowApp, loading, errorMessage], () => {
  if (loading.value || !routeApplicationId.value) return
  const document = workflowApp.value?.applicationDocument
  if (document || errorMessage.value) {
    confirmBusinessPage(router, document?.project_id ?? selectedProjectId.value, document?.application_id ?? '')
  }
}, { flush: 'post' })
const isNewApp = computed(() => route.path.endsWith('/new'))
const {
  showNewAppDraftPanel,
  showAppContractPanel,
  inspectorDetail,
} = useWorkflowInspectorViewModel<GraphNodeView>({
  workflowApp,
  isNewApp,
  selectedNode,
  selectedEdge,
  selectedNote: computed(() => selectedNoteId.value
    ? graphNotes.value.find((note) => note.note_id === selectedNoteId.value) ?? null
    : null),
  selectedBoundaryKind,
  selectedBoundaryTitle,
  selectedBoundaryBindings,
  lastPreviewRun,
})
const {
  newWorkflowAppDraft,
  newWorkflowAppSaveBlocker,
  resetNewWorkflowAppDraft,
  updateNewWorkflowDraftField,
  normalizeNewWorkflowApplicationId,
  normalizeNewWorkflowGraphId,
  normalizeNewWorkflowGraphVersion,
  readNewWorkflowAppSaveBlocker,
  createLocalWorkflowAppDraft,
  applyNewWorkflowTemplateSettings,
  buildNewWorkflowApplicationPatch,
} = useWorkflowNewAppDraft({
  isNewApp,
  selectedProjectId,
  readNodeCount: () => graphNodes.value.length,
  translate: (key, params) => t(key, params ?? {}),
})
const {
  hasNodeChanges,
  buildCurrentTemplate,
  buildCurrentApplication,
} = useWorkflowDocumentBuilder<GraphNodeView>({
  workflowApp,
  graphNodes,
  graphEdges,
  graphGroups,
  graphNotes,
  templateInputs,
  templateOutputs,
  applicationBindingsDraft,
  liteGraphAdapter,
  applyNewWorkflowTemplateSettings: (template) => {
    const result = applyNewWorkflowTemplateSettings(template)
    if (!groupDraft.value) return result
    return { ...result, metadata: { ...result.metadata, execution_groups: groupDraft.value } }
  },
  buildNewWorkflowApplicationPatch,
  writeBoundaryPositionsToMetadata: (metadata) => appModeConfigEdited.value ? writeWorkflowAppModeConfig(
    writeBoundaryPositionsToMetadata(metadata),
    appModeConfig.value,
  ) : writeBoundaryPositionsToMetadata(metadata),
})
const {
  runWorkflowPreflight,
  applyWorkflowValidationIssue,
} = useWorkflowPreflight({
  graphNodes,
  graphEdges,
  nodeDefinitionsById,
  portsCanConnect,
  validateRecipe: template => builtinRecipeIssues(template.nodes, template.edges, locale.value === 'zh-CN')[0] ?? null,
  focusGraphNode,
  setSelection,
  clearTransientUi,
  setErrorMessage: (message) => {
    errorMessage.value = message
  },
  setStatusMessage: (message) => {
    statusMessage.value = message
  },
})
const {
  nodeParameterFieldsForNode,
  isJsonParameter,
  isColorMapParameter,
  isStringParameter,
  isNumberParameter,
  isBooleanParameter,
  readNodeParameterTextValue,
  readNodeParameterValue,
  readNodeParameterBooleanValue,
  readNodeParameterEnumIndex,
  nodeParameterEnumOptions,
  updateNodeParameterFromTextEvent,
  updateNodeParameterFromNumberEvent,
  updateNodeParameterFromCheckboxEvent,
  updateNodeParameterFromEnumValue,
  updateNodeParameterValue,
  updateNodeParametersByName,
  readNodeParameterJsonTextValue,
  updateNodeParameterJsonDraft,
  commitNodeParameterJsonDraft,
  commitPendingNodeParameterDrafts: commitOtherDrafts,
  hasPendingNodeParameterDrafts: hasOtherDrafts,
  applyExtensionParameters,
  resetNodeParameterJsonDrafts,
  nodeParameterJsonPlaceholder,
} = useWorkflowNodeParameters<GraphNodeView>({
  graphNodes,
  complexParameterDrafts,
  readNodeTitle: readGraphNodeTitle,
  readParameterLabel: readNodeParameterLabel,
  setStatusMessage: (message) => {
    statusMessage.value = message
  },
  setErrorMessage: (message) => {
    errorMessage.value = message
  },
})
const deviceEditor = provideDeviceEditor({
  project: () => selectedProjectId.value || '',
  application: () => workflowApp.value?.applicationDocument.application_id ?? '',
  writable: () => deviceSession.hasScopes(['workflows:write']) && !documentBusy.value,
  binding: deviceBinding, apply: applyDeviceBinding,
  resume() {
    if (errorMessage.value?.endsWith(pendingDeviceMessage())) errorMessage.value = ''
  },
  inspect(id) {
    history.close()
    handleGraphNodeSelection(id)
    expandInspector()
  },
})
function hasPendingNodeParameterDrafts() {
  return hasOtherDrafts() || graphNodes.value.some(({ node }) => deviceEditor.pending(node))
}
function commitPendingNodeParameterDrafts(nodes: typeof graphNodes.value) {
  const pending = nodes.find(({ node }) => deviceEditor.pending(node))
  if (pending) {
    deviceEditor.inspect?.(pending.node.node_id)
    errorMessage.value = readGraphNodeTitle(pending) + ' · ' + pendingDeviceMessage()
    return false
  }
  return commitOtherDrafts(nodes)
}
const plcReaderIds = computed(() => graphNodes.value.flatMap(item => {
  const op = item.definition?.metadata?.device_operation_v1
  return op && typeof op === 'object' && 'driver' in op && 'action' in op && op.driver === 'modbus-tcp'
    && op.action === 'read' && item.node.enabled !== false ? [item.node.node_id] : []
}))
const editorTitle = computed(() => isNewApp.value ? newWorkflowAppDraft.value.displayName || t('workflowEditor.editor.newTitle') : workflowApp.value?.applicationDocument.application.display_name || routeApplicationId.value)
const editorTitleEditable = computed(() => !isNewApp.value && Boolean(workflowApp.value?.applicationDocument.application_id))
const { saving: editorTitleSaving, save: saveEditorTitle } = useWorkflowTitleUpdate({
  app: workflowApp, project: selectedProjectId, routeId: routeApplicationId,
  close() { editorTitleDraft.value = ''; editorTitleEditing.value = false },
  saved() { statusMessage.value = t('workflowEditor.feedback.appNameUpdated') },
  failed(error) { errorMessage.value = error instanceof Error ? error.message : t('workflowEditor.feedback.appNameUpdateFailed') },
})
const previewOperationRunning = computed(() => previewing.value || imageInteractionApplying.value)
watch([() => workflowApp.value?.applicationDocument.application_id, selectedProjectId], ([applicationId, projectId]) => {
  if (applicationId && projectId) void restorePreviewRun(projectId, applicationId)
})
const saveDisabled = computed(() => documentBusy.value || !workflowApp.value || Boolean(newWorkflowAppSaveBlocker.value))
const previewDisabled = computed(() => documentBusy.value || previewOperationRunning.value || !workflowApp.value || isNewApp.value || Boolean(newWorkflowAppSaveBlocker.value))
const publishDisabled = computed(() => publishingVersion.value || saveDisabled.value)

function beginEditorTitleEdit(): void {
  if (!editorTitleEditable.value || editorTitleSaving.value) return
  editorTitleDraft.value = editorTitle.value
  editorTitleEditing.value = true
  clearActionMessages()
}

const operationReview = shallowRef<{ review: PreviewReview; run: PreviewSubmission } | null>(null)
let resolveReview: ((approved: boolean) => void) | undefined
async function confirmOperationReview(review: PreviewReview, run: PreviewSubmission, signal: AbortSignal) {
  if (signal.aborted || resolveReview) return false
  operationReview.value = { review, run }
  const cancel = () => finishOperationReview(false)
  const scope = run.execution_scope
  const stop = watch(() => previewExtensionRevision(run.template, scope.target_node_id, scope.input_port),
    cancel, { flush: 'sync' })
  signal.addEventListener('abort', cancel, { once: true })
  try {
    return await new Promise<boolean>(resolve => { resolveReview = resolve })
  } finally {
    signal.removeEventListener('abort', cancel)
    stop()
  }
}
function finishOperationReview(approved: boolean) {
  operationReview.value = null
  resolveReview?.(approved)
  resolveReview = undefined
}
onBeforeUnmount(() => finishOperationReview(false))
watch([selectedProjectId, workflowApp, inputRevision], () => finishOperationReview(false), { flush: 'sync' })


function updateEditorTitleDraft(value: string): void {
  editorTitleDraft.value = value
}

function cancelEditorTitleEdit(): void {
  if (editorTitleSaving.value) return
  editorTitleDraft.value = ''
  editorTitleEditing.value = false
}

async function commitEditorTitleEdit(): Promise<void> {
  const app = workflowApp.value
  if (!app || !editorTitleEditable.value || editorTitleSaving.value) return
  const nextDisplayName = editorTitleDraft.value.trim()
  if (!nextDisplayName) {
    errorMessage.value = t('workflowEditor.feedback.appNameRequired')
    return
  }
  if (nextDisplayName === app.applicationDocument.application.display_name) {
    cancelEditorTitleEdit()
    return
  }
  errorMessage.value = null
  statusMessage.value = null
  await saveEditorTitle(nextDisplayName)
}

function updateNodeEnabled(node: GraphNodeView, event: Event): void {
  const target = event.target
  node.node.enabled = target instanceof HTMLInputElement ? target.checked : node.node.enabled !== false
}

const widgetMeasurements = createWidgetMeasurements()
provide(widgetMeasurementKey, widgetMeasurements)
const {
  graphLinks,
  draftLinkPath,
  nodeVisualHeight,
  portX,
  portY,
  isPortConnected,
  linkPath,
  linkPointAt,
} = useWorkflowGraphGeometry<GraphNodeView>({
  graphNodes,
  graphEdges,
  templateInputs,
  templateOutputs,
  appBoundaryNodes,
  appInputBindings,
  appOutputBindings,
  templateInputById,
  templateOutputById,
  connectionDraft,
  readPreviewDisplay: getPreviewNodeDisplay,
  readParameterFields: nodeParameterFieldsForNode,
  readWidgetLayout: widgetMeasurements.read,
  isJsonParameter,
  boundaryPortX,
  boundaryPortY,
  layout: {
    nodeHeaderHeight: graphNodeHeaderHeight,
    portRowHeight: graphPortRowHeight,
    portInsetX: graphPortInsetX,
    nodePreviewFrameHeight: graphNodePreviewFrameHeight,
    nodePreviewImageHeight: graphNodePreviewImageHeight,
    nodePreviewDataHeight: graphNodePreviewDataHeight,
    nodePreviewGalleryColumns: graphNodePreviewGalleryColumns,
    nodePreviewGalleryItemHeight: graphNodePreviewGalleryItemHeight,
    nodePreviewGalleryGap: graphNodePreviewGalleryGap,
    nodeWidgetRowHeight: graphNodeWidgetRowHeight,
    nodeJsonWidgetRowHeight: graphNodeJsonWidgetRowHeight,
    nodeWidgetGap: graphNodeWidgetGap,
    nodeWidgetPaddingTop: graphNodeWidgetPaddingTop,
    nodeWidgetPaddingBottom: graphNodeWidgetPaddingBottom,
  },
  clampNumber,
})
const {
  selectedGroupId,
  groupCreateMode,
  draftGroupRect,
  toggleGroupCreateMode,
  cancelTransientGroupOperations,
  startGroupCreate,
  selectGroup,
  clearGroupSelection,
  startGroupDrag,
  startGroupResize,
  syncGroupMemberships,
  toggleGroupEnabled,
  toggleGroupLocked,
  renameGroup,
  deleteGroup,
  updateGroupColor,
  readGroupState,
} = useWorkflowGraphGroups<GraphNodeView>({
  graphGroups,
  graphNodes,
  graphNotes,
  screenToWorld,
  readNodeHeight: nodeVisualHeight,
  setStatusMessage: (message) => {
    statusMessage.value = message
  },
  setErrorMessage: (message) => {
    errorMessage.value = message
  },
})
const {
  startNodeDrag,
  stopNodeDrag,
} = useWorkflowNodeDrag<GraphNodeView>({
  graphNodes,
  connectionDraft,
  screenToWorld,
  selectNode,
  selectedNodeIds,
  graphGroups,
  selectedGroupIds,
  isBusy: () => documentBusy.value,
  onMoved: suppressNodeClickOnce,
  onStop: () => syncGroupMemberships(selectedGroupId.value, selectedGroupIds.value.size > 0),
})
const {
  graphLinkMidpoints,
  selectedEdgeReconnectHandles,
} = useWorkflowEdgeHandles({
  graphLinks,
  selectedEdgeId,
  linkPointAt,
})
const {
  isSelectedEdgeEndpoint,
  isDraftAnchorPort,
  startPortConnection,
  startBoundaryPortConnection,
  startEdgeTargetReconnect,
} = useWorkflowConnectionInteractions<GraphNodeView>({
  graphNodes,
  graphLinks,
  selectedEdge,
  connectionDraft,
  portX,
  portY,
  boundaryPortX,
  boundaryPortY,
  findInputEdge,
  startPortConnectionDraft,
  selectNode,
  selectEdge,
  selectApplicationBoundary,
  clearErrorMessage: () => {
    errorMessage.value = null
  },
})
const {
  addRequestImageRefInput,
  addRequestImageBase64Input,
  addRequestJsonInput,
  addRequestValueInput,
  addRequestTextInput,
  addRequestFileInput,
  addRequestFilesInput,
} = useWorkflowRequestImageInputs<GraphNodeView>({
  workflowApp,
  graphNodes,
  graphEdges,
  appBoundaryNodes,
  appInputBindings,
  applicationBindingsDraft,
  nodeDefinitionsById,
  boundaryPositions,
  stageSize,
  viewportX,
  viewportY,
  viewportScale,
  addGraphNode,
  deleteGraphNode,
  exposeNodeInputAsAppInput,
  renameApplicationBinding,
  setBindingDisplayName,
  updateApplicationBindingRequired,
  connectOutputToInput,
  selectApplicationBoundary,
  setStatusMessage: (message) => {
    statusMessage.value = message
  },
  setErrorMessage: (message) => {
    errorMessage.value = message
  },
})
const { handleKeydown } = useWorkflowEditorKeyboard({
  selectedNodeIds,
  isBusy: () => documentBusy.value,
  clearSelection: () => selectNodes([]),
  cancelBoxSelection: () => boxSelection.cancel(),
  copySelectedNode: () => nodeClipboard.copy(selectedNodeIds.value, selectedGroupIds.value),
  pasteNode: () => nodeClipboard.paste(),
  selectedNodeId,
  selectedEdgeId,
  selectedNoteId,
  clearConnectionDraft: () => {
    connectionDraft.value = null
  },
  clearContextMenu: () => {
    contextMenu.value = null
  },
  clearErrorMessage: () => {
    errorMessage.value = null
  },
  deleteSelectedNode,
  deleteSelectedEdge,
  deleteSelectedNote,
})
const {
  replaceWorkflowEditorDocument,
  refreshSavedWorkflowApp,
  loadPage,
} = useWorkflowDocumentLoader({
  onDocumentReplaced: (preserveExisting) => {
    importedUnsaved.value = false
    if (!preserveExisting) {
      // 同一应用导入文件、重载或切换版本也可能复用节点 ID。普通保存回读保留表单和草稿。
      editorDocumentId.value = crypto.randomUUID()
      boxSelection.cancel()
      nodeClipboard.clear()
      clipboardPointer.value = null
      clearNoteSelection()
      selectedGroupId.value = null
      cancelTransientGroupOperations()
      stopNodeDrag()
      stopBoundaryDrag()
      stopPortConnection()
      nodePicker.value = null
      clearContextMenu()
    }
  },
  loading,
  nodeCatalog,
  workflowApp,
  graphNodes,
  graphEdges,
  graphGroups,
  graphNotes,
  templateInputs,
  templateOutputs,
  applicationBindingsDraft,
  liteGraphAdapter,
  selectedProjectId,
  isNewApp,
  routeApplicationId,
  readLoadFailedMessage: () => t('workflowEditor.messages.loadFailed'),
  clearActionMessages,
  resetPreviewRun,
  resetNewWorkflowAppDraft,
  createLocalWorkflowAppDraft,
  initializePublicBindings,
  initializePreviewInputs,
  readSelection,
  setSelection,
  restoreSelectionAfterGraphRefresh,
  buildGraphNodeViews,
  clearComplexParameterDrafts: resetNodeParameterJsonDrafts,
  revokePreviewImageObjectUrls,
  updateStageSize,
  fitView,
  setErrorMessage: (message) => {
    errorMessage.value = message
  },
})
const {
  applyWorkflowSaveFeedback,
  applyPreviewRunFeedback,
} = useWorkflowSaveRunFeedback({
  replaceRouteWithSavedApp: async (applicationId) => {
    await router.replace(`/workflows/graph/apps/${encodeURIComponent(applicationId)}`)
  },
  refreshSavedWorkflowApp,
  resetPreviewRun,
  revokePreviewImageObjectUrls,
  refreshPreviewNodeDisplays,
  focusGraphNode,
  setActionError,
  setActionStatus,
})
setPreviewFeedback(applyPreviewRunFeedback, revokePreviewImageObjectUrls, cancelPendingDisplayRefresh)
const previewInputBindings = computed(() => appInputBindings.value)
const previewAlternativeImageBindingIds = computed(() => {
  const metadata = workflowApp.value?.applicationDocument.application.metadata ?? {}
  const configuredIds = [metadata.http_input_binding, metadata.trigger_source_input_binding]
    .filter((value): value is string => typeof value === 'string' && value.trim().length > 0)
  if (configuredIds.length >= 2) return configuredIds
  const imageInputIds = previewInputBindings.value
    .filter((binding) => ['image-base64.v1', 'image-ref.v1'].includes(getBindingPayloadTypeId(binding)))
    .map((binding) => binding.binding_id)
  return imageInputIds.length >= 2 ? imageInputIds : []
})
const {
  previewBlockingMessages,
  lastPreviewFailureNodeId,
} = useWorkflowPreviewValidation({
  lastPreviewRun,
  previewInputBindings,
  previewAlternativeImageBindingIds,
  hasPreviewBindingValue,
})
const previewNodeDurationIndex = computed(() => buildPreviewNodeDurationIndex(lastPreviewRun.value?.node_records ?? []))
const previewNodeStatusIndex = computed(() => {
  const statuses = new Map<string, WorkflowJsonObject>()
  for (const record of lastPreviewRun.value?.node_records ?? []) {
    const key = String(record.node_id)
    if (record.status === 'running' || statuses.get(key)?.status !== 'running') statuses.set(key, record)
  }
  return statuses
})
const previewClock = ref(Date.now())
let previewClockTimer: ReturnType<typeof setInterval> | undefined
watch(previewing, (active) => {
  if (previewClockTimer) clearInterval(previewClockTimer)
  previewClockTimer = undefined
  previewClock.value = Date.now()
  if (active) previewClockTimer = setInterval(() => { previewClock.value = Date.now() }, 500)
}, { immediate: true })
onBeforeUnmount(() => { if (previewClockTimer) clearInterval(previewClockTimer) })
function readPreviewNodeStatus(nodeId: string): string {
  const record = previewNodeStatusIndex.value.get(nodeId)
  if (!record) return ''
  const progress = typeof record.completed === 'number' && typeof record.total === 'number' ? ` ${record.completed}/${record.total}` : ''
  const started = typeof record.started_at === 'string' ? Date.parse(record.started_at) : NaN
  const elapsed = record.status === 'running' && Number.isFinite(started) ? ` · ${Math.max(0, (previewClock.value - started) / 1000).toFixed(1)}s` : ''
  return `${record.status ?? ''}${progress}${elapsed}`
}

function readPreviewNodeDurationMs(nodeId: string): number | null {
  return previewNodeDurationIndex.value.get(nodeId) ?? null
}
const {
  buildPreviewInputBindings,
} = useWorkflowPreviewInputHelpers({
  previewInputBindings,
  previewBlockingMessages,
  buildPreviewInputBindingsPayload,
  hasPreviewBindingValue,
  setErrorMessage: (message) => {
    errorMessage.value = message
  },
})
const {
  saveCurrentWorkflowApp,
  saveInProgress,
  runPreview,
} = useWorkflowSaveRunOrchestration({
  isDocumentBusy: () => loading.value || documentReading.value || history.loading.value || imageInteractionApplying.value,
  commitParameterDrafts: () => commitPendingNodeParameterDrafts(graphNodes.value),
  previewRevision: (template, target, port) => JSON.stringify([
    editorRevision.value, previewExtensionRevision(template, target, port), inputRevision.value, selectedProjectId.value,
  ]),
  workflowApp,
  isNewApp,
  selectedProjectId,
  readNewWorkflowAppSaveBlocker,
  buildCurrentTemplate,
  buildCurrentApplication,
  runWorkflowPreflight,
  applyWorkflowValidationIssue,
  buildPreviewInputBindings,
  saveWorkflowDocument,
  runWorkflowPreview,
  applyWorkflowSaveFeedback: async (result, options) => {
    try { await applyWorkflowSaveFeedback(result, options) }
    catch (error) { setActionError(`${t('workflowEditor.history.savedRefreshFailed')}: ${error instanceof Error ? error.message : error}`); throw error }
  },
  applyPreviewRunFeedback,
  clearActionMessages,
  revokePreviewImageObjectUrls,
  setActionError,
  clearContextMenu,
})

function openPublishDialog(): void {
  if (publishDisabled.value) return
  publishDialogError.value = null
  clearActionMessages()
  publishDialogOpen.value = true
}

watch(publishDialogOpen, async (open, _, cleanup) => {
  checkingEntries.value = false
  entryCheckError.value = ''
  publishEntries.value = []
  if (!open) return
  const controller = new AbortController()
  cleanup(() => controller.abort())
  try {
    const template = buildCurrentTemplate()
    if (!template?.nodes.some(n => n.node_type_id.startsWith('core.event.'))) return
    const application = buildCurrentApplication(template)
    if (!application) return
    checkingEntries.value = true
    const result = await checkWorkflowEntries(selectedProjectId.value, application, template,
      AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]))
    if (!controller.signal.aborted) publishEntries.value = result.entry_routes_v2
  } catch (error) {
    if (!controller.signal.aborted) entryCheckError.value = error instanceof Error ? error.message : String(error)
  } finally {
    if (!controller.signal.aborted) checkingEntries.value = false
  }
})

function closePublishDialog(): void {
  if (publishingVersion.value) return
  publishDialogOpen.value = false
  publishDialogError.value = null
}

async function publishCurrentWorkflowApp(releaseNotes: string): Promise<void> {
  if (publishDisabled.value || checkingEntries.value || entryCheckError.value) return
  publishingVersion.value = true
  clearActionMessages()
  publishDialogError.value = null
  let draftSaved = false
  let versionPublished = false
  try {
    const saved = await saveCurrentWorkflowApp()
    draftSaved = Boolean(saved)
    if (saved?.refreshError) throw saved.refreshError
    const app = workflowApp.value
    if (!saved || !app || errorMessage.value || !saved.result.applicationDocument.draft_fingerprint) {
      publishDialogError.value = `${t('workflowEditor.history.saveFailed')}: ${errorMessage.value || t('workflowEditor.feedback.publishFailed')}`
      return
    }
    const template = buildCurrentTemplate()
    if (!template) return
    const connectionIssue = validateRequiredInputConnections(template, nodeDefinitionsById.value)
    if (connectionIssue) {
      applyWorkflowValidationIssue(connectionIssue)
      publishDialogError.value = connectionIssue.message
      return
    }
    const version = await publishWorkflowAppVersion(
      selectedProjectId.value,
      app.applicationDocument.application_id,
      {
        expectedDraftFingerprint: saved.result.applicationDocument.draft_fingerprint,
        releaseNotes,
      },
    )
    versionPublished = true
    app.versions = [version, ...app.versions.filter((item) => item.workflow_app_version_id !== version.workflow_app_version_id)]
    app.latestVersion = version
    setActionStatus(t('workflowEditor.feedback.published', { version: version.display_version }))
    publishDialogOpen.value = false
    await history.refresh()
  } catch (error) {
    const detail = error instanceof Error ? error.message : String(error)
    const uncertain = !(error instanceof ApiError) || error.status >= 500
    const key = versionPublished ? 'historyRefreshFailed' : draftSaved ? (uncertain ? 'publishUncertain' : 'publishFailed') : 'saveFailed'
    const message = `${t(`workflowEditor.history.${key}`)}: ${detail}`
    publishDialogError.value = message
    setActionError(message)
  } finally {
    publishingVersion.value = false
  }
}

const documentFileInput = ref<InstanceType<typeof WorkflowDocumentFileInput> | null>(null)
function openDocumentFilePicker(): void {
  if (!nodeCatalog.value) return
  documentFileInput.value?.open()
  clearContextMenu()
}
function exportDocumentFromContextMenu(): void {
  exportCurrentWorkflowDocument()
  clearContextMenu()
}

const history = useWorkflowVersionHistory({
  isDocumentBusy: () => documentBusy.value,
  readTarget: () => ({ projectId: selectedProjectId.value, applicationId: workflowApp.value?.applicationDocument.application_id ?? '' }),
  loadDocument: (document, version) => loadWorkflowDocument(document, t('workflowEditor.history.loaded', { version: version.display_version })),
  onVersionsChanged: (versions) => {
    if (!workflowApp.value) return
    workflowApp.value.versions = versions
    workflowApp.value.latestVersion = versions.find(version => version.state === 'published') ?? null
  },
  readError: (error) => `${t('workflowEditor.history.actionFailed')}: ${readWorkflowDocumentError(error)}`,
})
function openVersionHistory(): void {
  if (isNewApp.value || documentBusy.value || !workflowApp.value) return
  if (history.open.value) { history.close(); return }
  inspectorCollapsed.value = true
  void history.show()
}

/** 保存状态只比较当前文档与草稿，不推断其与最新发布版本是否相同。 */
const savedDocumentKey = computed(() => documentKey({
  application: workflowApp.value?.applicationDocument.application,
  template: workflowApp.value?.graphDocument.template,
}))
const documentState = computed(() => {
  if (!workflowApp.value || loading.value) return ''
  if (isNewApp.value || importedUnsaved.value || hasPendingNodeParameterDrafts()) return t('workflowEditor.document.unsaved')
  if (hasNodeChanges.value) return t('workflowEditor.document.unsaved')
  const template = buildCurrentTemplate()
  const application = template && buildCurrentApplication(template)
  const current = { application, template }
  return t(documentKey(current) === savedDocumentKey.value ? 'workflowEditor.document.saved' : 'workflowEditor.document.unsaved')
})

let editorDisposed = false
onBeforeUnmount(() => { editorDisposed = true; resetPreviewRun() })
const documentReading = ref(false)
const packageFileInput = ref<InstanceType<typeof WorkflowDocumentFileInput> | null>(null)
const packageContext = () => JSON.stringify([selectedProjectId.value, route.fullPath])
let packagePickerContext = ''
const importedPackageId = ref<string | null>(null)
watch(packageContext, () => { importedPackageId.value = null })
async function openImportedPackage(): Promise<void> {
  const id = importedPackageId.value
  const project = selectedProjectId.value
  importedPackageId.value = null
  if (!id) return
  documentReading.value = true
  try {
    await router.push(`/workflows/graph/apps/${encodeURIComponent(id)}`)
    if (!editorDisposed && project === selectedProjectId.value && routeApplicationId.value === id) await loadPage()
  } finally { if (!editorDisposed) documentReading.value = false }
}
const cloudPackage = useWorkflowCloudPackage({
  context: packageContext,
  project: () => selectedProjectId.value,
  onImported: result => {
    importedPackageId.value = result.application_id
    setActionStatus(t('workflowEditor.document.packageImported', { count: result.resource_mapping.length }))
    if (documentState.value !== t('workflowEditor.document.unsaved')) openImportedPackage()
  },
  onExported: blob => { downloadCloudPackage(blob); setActionStatus(t('workflowEditor.document.exported')) },
  onError: error => setActionError(`${t('workflowEditor.document.packageFailed')}: ${readWorkflowDocumentError(error)}`),
  capacityError: () => t('workflowEditor.document.packageCapacity'),
})
const documentBusy = computed(() => loading.value || saving.value || saveInProgress.value || publishingVersion.value || editorTitleSaving.value || documentReading.value || imageInteractionApplying.value || history.loading.value || cloudPackage.busy.value)
const editorRevision = useExtensionEditor({
  nodes: () => graphNodes.value,
  document: () => workflowApp.value,
  documentId: () => editorDocumentId.value,
  graphRevision: () => [graphEdges.value, templateInputs.value, templateOutputs.value, applicationBindingsDraft.value, complexParameterDrafts.value],
  projectId: () => selectedProjectId.value,
  applicationId: () => workflowApp.value?.applicationDocument.application.application_id ?? '',
  busy: () => previewOperationRunning.value || documentBusy.value,
  hasDrafts: hasPendingNodeParameterDrafts,
  connected: (id, port) => isPortConnected(id, port, 'input'),
  update: applyExtensionParameters,
  invalidate: resetPreviewRun,
})
watch(editorRevision, () => finishOperationReview(false), { flush: 'sync' })
useExtensionPreview({
  start: runPreview,
  run: () => lastPreviewRun.value,
  display: getPreviewNodeDisplay,
  disabled: () => previewDisabled.value,
  cancelling: () => previewCancelling.value,
  cancel: cancelPreviewRun,
  reset: resetPreviewRun,
  revision: () => editorRevision.value,
  report: setActionError,
})
useExtensionCatalogRefresh({
  nodeCatalog, graphNodes, buildGraphNodeView,
  isPreviewNode,
  invalidate: resetPreviewRun,
  report: setActionError,
})

function openCloudPackagePicker(): void {
  if (documentBusy.value) return
  packagePickerContext = packageContext()
  packageFileInput.value?.open()
  clearContextMenu()
}
function importCurrentCloudPackage(file: File): void {
  if (documentBusy.value || packagePickerContext !== packageContext()) return
  void cloudPackage.importPackage(file)
}
function exportCurrentCloudPackage(): void {
  clearContextMenu()
  if (documentBusy.value || !commitPendingNodeParameterDrafts(graphNodes.value)) return
  try {
    const template = buildCurrentTemplate()
    const application = template && buildCurrentApplication(template)
    if (template && application) void cloudPackage.exportPackage(createWorkflowAppDocument(application, template))
  } catch (error) { setActionError(readWorkflowDocumentError(error)) }
}

const clipboardPointer = ref<{ x: number; y: number } | null>(null)
const nodeClipboard = useWorkflowNodeClipboard({
  graphNodes,
  graphEdges,
  graphGroups,
  isBusy: () => documentBusy.value || !workflowApp.value,
  commitParameters: commitPendingNodeParameterDrafts,
  createNodeId: createGraphNodeId,
  buildView: node => buildGraphNodeView(node, graphNodes.value.length, new Map()),
  readHeight: nodeVisualHeight,
  readPastePosition: ({ width, height }) => {
    if (clipboardPointer.value) return screenToWorld(clipboardPointer.value.x, clipboardPointer.value.y)
    const stage = canvasRef.value
    if (!stage) return { x: 0, y: 0 }
    const bounds = stage.getBoundingClientRect()
    const panel = stage.querySelector('.workflow-editor-side-panel')?.getBoundingClientRect()
    const toolbar = stage.querySelector('.workflow-graph-toolbar')?.getBoundingClientRect()
    const right = panel ? panel.left : bounds.right
    const top = toolbar ? toolbar.bottom + 12 : bounds.top
    const center = screenToWorld((bounds.left + right) / 2, (top + bounds.bottom - 64) / 2)
    return { x: center.x - width / 2, y: center.y - height / 2 }
  },
  onCopied: () => { clearContextMenu(); setActionStatus(t('workflowEditor.editor.nodeCopied')) },
  onError: () => setActionError(t('workflowEditor.editor.fragmentInvalid')),
  onPasted: (views, groups) => {
    clearContextMenu()
    clearNoteSelection()
    clearGroupSelection()
    selectNodes(views.map(view => view.node.node_id), groups.map(group => group.group_id))
    // 新组使用片段里的明确成员，不让重叠位置把原图节点或便签纳入新组。
    if (!groups.length) syncGroupMemberships()
    setActionStatus(t('workflowEditor.editor.nodePasted'))
  },
})
watch(loading, value => { if (value) { boxSelection.cancel(); nodeClipboard.clear(); clipboardPointer.value = null } })
onBeforeUnmount(() => nodeClipboard.clear())

function trackClipboardPointer(event: MouseEvent): void {
  const blocked = event.target instanceof Element && event.target.closest('.workflow-graph-toolbar, .workflow-graph-floating-panel, .workflow-graph-context-menu, .workflow-node-picker, .workflow-graph-navigation-dock, input, textarea, select, [contenteditable]')
  clipboardPointer.value = blocked ? null : { x: event.clientX, y: event.clientY }
}

function pasteContextNode(): void {
  const menu = contextMenu.value
  if (menu) nodeClipboard.paste({ x: menu.worldX, y: menu.worldY })
}

function exportCurrentWorkflowDocument(): void {
  if (documentBusy.value || !commitPendingNodeParameterDrafts(graphNodes.value)) return
  try {
    const template = buildCurrentTemplate()
    const application = template && buildCurrentApplication(template)
    if (!template || !application) return
    downloadWorkflowAppDocument(createWorkflowAppDocument(application, template))
    setActionStatus(t('workflowEditor.document.exported'))
  } catch (error) {
    setActionError(`${t('workflowEditor.document.exportFailed')}: ${readWorkflowDocumentError(error)}`)
  }
}

function readWorkflowDocumentError(error: unknown): string {
  if (!(error instanceof WorkflowDocumentLimitError)) return error instanceof Error ? error.message : String(error)
  const key = {
    bytes: 'fileTooLarge',
    nodes: 'nodeLimit',
    notes: 'noteLimit',
    'graph-items': 'graphItemLimit',
    'json-depth': 'jsonDepthLimit',
    'json-values': 'jsonValueLimit',
  }[error.kind]
  return t(`workflowEditor.document.${key}`, { limit: error.limit })
}

/** 文件和发布版本都替换当前编辑模型，保存目标始终属于当前页面。 */
async function loadWorkflowDocument(document: WorkflowAppDocumentV1, message: string): Promise<void> {
  const current = workflowApp.value
  const currentTemplate = buildCurrentTemplate()
  const currentApplication = currentTemplate && buildCurrentApplication(currentTemplate)
  if (!current || !currentTemplate || !currentApplication) return
  const next = retargetWorkflowAppDocument(document, { application: currentApplication, template: currentTemplate })
  replaceWorkflowEditorDocument({
    ...current,
    applicationDocument: { ...current.applicationDocument, application: next.application },
    graphDocument: { ...current.graphDocument, template: next.template },
  })
  importedUnsaved.value = true
  if (isNewApp.value) {
    newWorkflowAppDraft.value.displayName = next.application.display_name
    newWorkflowAppDraft.value.description = next.application.description
    newWorkflowAppDraft.value.importedTemplate = { display_name: next.template.display_name, description: next.template.description }
  }
  editorTitleEditing.value = false
  clearContextMenu()
  appModeConfigDialogOpen.value = false
  clearActionMessages()
  setActionStatus(message)
  await nextTick()
  updateStageSize()
  if (graphNodes.value.length) fitView()
}

async function importWorkflowDocument(file: File): Promise<void> {
  if (documentBusy.value) return
  const target = workflowApp.value
  documentReading.value = true
  try {
    if (file.size > WORKFLOW_DOCUMENT_MAX_BYTES) {
      throw new WorkflowDocumentLimitError('bytes', WORKFLOW_DOCUMENT_MAX_BYTES)
    }
    const document = parseWorkflowAppDocumentV1(JSON.parse(await file.text()))
    if (editorDisposed || workflowApp.value !== target) return
    await loadWorkflowDocument(document, t('workflowEditor.document.imported'))
  } catch (error) {
    setActionError(`${t('workflowEditor.document.importFailed')}: ${readWorkflowDocumentError(error)}`)
  } finally { documentReading.value = false }
}

const { toolbarStatusMessage } = useWorkflowToolbarStatus({
  statusMessage,
  lastPreviewRun,
  formatPreviewRunStatusLabel,
})

function getBindingPayloadTypeId(binding: FlowApplicationBinding): string {
  return readPublicBindingPayloadTypeId(binding)
}

function clampNumber(value: number, minValue: number, maxValue: number): number {
  return Math.min(maxValue, Math.max(minValue, value))
}

const boxSelection = useWorkflowBoxSelection({
  candidates: () => graphNodes.value.map(n => ({ id: n.node.node_id, x: n.x, y: n.y, width: n.width, height: nodeVisualHeight(n) })),
  groups: () => graphGroups.value.map(g => ({ id: g.group_id, ...g.rect, memberIds: [...g.member_node_ids] })),
  readSelection: () => selectedNodeIds.value,
  readGroupSelection: () => selectedGroupIds.value,
  select: (ids, groupIds) => { clearNoteSelection(); clearGroupSelection(); selectNodes(ids, groupIds) },
  screenToWorld,
  blocked: () => documentBusy.value || Boolean(connectionDraft.value) || groupCreateMode.value,
})
const selectionRect = boxSelection.rect
function handleStageSelectionClick(event: MouseEvent): void {
  if (boxSelection.consumeClick(event)) return
  if (!shouldIgnoreStagePointer(event.target) && !(event.target instanceof Element && event.target.closest('.workflow-graph-group, .workflow-graph-note, button, input, textarea, [contenteditable]'))) selectNodes([])
}

function handleStageMouseDown(event: MouseEvent): void {
  if (startGroupCreate(event)) {
    contextMenu.value = null
    nodePicker.value = null
    return
  }
  clearNoteSelection()
  clearGroupSelection()
  startStagePan(event)
}

function setPreviewImageRefTransportKind(bindingId: string, value: SelectValue): void {
  updatePreviewImageRefTransportKind(bindingId, value)
}

function synchronizeCurrentNodeInteractionParameters(
  nodeId: string,
  image: PreviewViewerImage | null = null,
): void {
  const targetNode = graphNodes.value.find((node) => node.node.node_id === nodeId)
  if (!targetNode) return
  synchronizePreviewImageInteractionParameters(
    nodeId,
    targetNode.node.parameters,
    image,
  )
}

function openWorkflowPreviewDisplayViewer(display: PreviewNodeDisplay | null): void {
  if (display?.image) {
    synchronizeCurrentNodeInteractionParameters(display.nodeId, display.image)
  }
  openPreviewDisplayViewer(display)
}

function openWorkflowImageViewer(image: PreviewViewerImage | null): void {
  if (image) {
    synchronizeCurrentNodeInteractionParameters(image.nodeId, image)
  }
  openImageViewer(image)
}

async function applyPreviewImageInteraction(event: PreviewImageInteractionApplyEvent): Promise<boolean> {
  if (imageInteractionApplying.value) return false
  imageInteractionApplying.value = true
  let applied = false
  try {
    const targetNode = graphNodes.value.find((node) => node.node.node_id === event.nodeId)
    if (!targetNode) {
      errorMessage.value = t('workflowEditor.feedback.interactionTargetNotFound', { nodeId: event.nodeId })
      return false
    }
    let normalizedEvent = event
    let appliedMaskBinding: AppliedMaskBinding | null = null
    if (event.maskDataUrl) {
      const maskSourceIdentity = event.maskSourceIdentity?.trim() ?? ''
      if (!maskSourceIdentity) {
        errorMessage.value = t('workflowEditor.feedback.maskSourceIdentityMissing')
        return false
      }
      const projectId = selectedProjectId.value.trim()
      const applicationId = (
        routeApplicationId.value
        || newWorkflowAppDraft.value.applicationId
      ).trim()
      if (!projectId || !applicationId) {
        errorMessage.value = t('workflowEditor.feedback.interactionUnsupported', { node: readGraphNodeTitle(targetNode) })
        return false
      }
      try {
        const maskBlob = await fetch(event.maskDataUrl).then((response) => response.blob())
        const storedMask = await uploadWorkflowPromptMask(
          projectId,
          applicationId,
          event.nodeId,
          maskBlob,
        )
        appliedMaskBinding = buildAppliedMaskBinding(
          storedMask.object_key,
          maskSourceIdentity,
        )
        if (!appliedMaskBinding) {
          errorMessage.value = t('workflowEditor.feedback.maskSourceIdentityMissing')
          return false
        }
        normalizedEvent = {
          ...event,
          parameters: {
            ...(event.parameters ?? {}),
            ...appliedMaskBinding,
          },
        }
      } catch (error) {
        errorMessage.value = error instanceof Error ? error.message : String(error)
        return false
      }
    }
    const updates = buildPreviewImageInteractionParameterUpdates(normalizedEvent, targetNode.node.parameters)
    if (!updates || Object.keys(updates).length === 0) {
      if (event.clearParameterNames?.length) {
        errorMessage.value = null
        selectNode(event.nodeId)
        applied = true
        return true
      }
      errorMessage.value = t('workflowEditor.feedback.interactionUnsupported', { node: readGraphNodeTitle(targetNode) })
      return false
    }
    updateNodeParametersByName(targetNode, updates)
    synchronizePreviewImageInteractionParameters(
      event.nodeId,
      targetNode.node.parameters,
    )
    if (
      appliedMaskBinding
      && !isAppliedMaskBinding(
        targetNode.node.parameters,
        appliedMaskBinding,
      )
    ) {
      errorMessage.value = t('workflowEditor.feedback.maskBindingWritebackFailed')
      return false
    }
    if (appliedMaskBinding) {
      await replaceMaskInteractionTool(
        selectedProjectId.value,
        event.nodeId,
        appliedMaskBinding.mask_object_key,
      )
    }
    selectNode(event.nodeId)
    applied = true
    return true
  } finally {
    imageInteractionApplying.value = false
    event.onApplied?.(applied)
  }
}

async function previewPreviewImageInteraction(event: PreviewImageInteractionApplyEvent): Promise<void> {
  if (!await applyPreviewImageInteraction(event)) return
  if (previewDisabled.value) return
  await runPreview({
    preserveImageViewerNodeId: event.nodeId,
    targetNodeId: event.nodeId,
  })
}

function runPreviewFromImageViewer(): void {
  if (previewDisabled.value) return
  const targetNodeId = activeImageViewer.value?.nodeId ?? null
  void runPreview({
    preserveImageViewerNodeId: targetNodeId,
    targetNodeId,
  })
}

function runPreviewNodeFromContextMenu(): void {
  const targetNodeId = contextMenu.value?.nodeId ?? null
  clearContextMenu()
  if (!targetNodeId || previewDisabled.value) return
  void runPreview({
    targetNodeId,
  })
}

function buildPreviewImageInteractionParameterUpdates(
  event: PreviewImageInteractionApplyEvent,
  currentParameters: Record<string, unknown>,
): Record<string, unknown> | null {
  const targetParameters = new Set(event.targetParameters)
  const updates: Record<string, unknown> = {}
  if (event.clearParameterNames?.length) {
    for (const parameterName of event.clearParameterNames) {
      if (parameterName in currentParameters) updates[parameterName] = undefined
    }
    return Object.keys(updates).length > 0 ? updates : null
  }
  if (event.parameters) {
    for (const [parameterName, value] of Object.entries(event.parameters)) {
      updates[parameterName] = value
    }
  }
  if (event.tool === 'template-region') {
    if (event.templateBboxXyxy && targetParameters.has('template_bbox_xyxy')) {
      updates.template_bbox_xyxy = event.templateBboxXyxy.map(roundInteractionNumber)
    }
    if (event.searchBboxXyxy && targetParameters.has('search_bbox_xyxy')) {
      updates.search_bbox_xyxy = event.searchBboxXyxy.map(roundInteractionNumber)
    } else if (event.bboxXyxy && targetParameters.has('search_bbox_xyxy')) {
      updates.search_bbox_xyxy = event.bboxXyxy.map(roundInteractionNumber)
    }
    return Object.keys(updates).length > 0 ? updates : null
  }
  if (event.tool === 'bbox' && event.bboxesXyxy?.length) {
    const bboxes = event.bboxesXyxy
      .map((bbox) => bbox.map(roundInteractionNumber))
      .filter(([x1, y1, x2, y2]) => (
        typeof x1 === 'number'
        && typeof y1 === 'number'
        && typeof x2 === 'number'
        && typeof y2 === 'number'
        && x2 > x1
        && y2 > y1
      ))
    if (bboxes.length === 0) return Object.keys(updates).length ? updates : null
    if (targetParameters.has('bboxes_xyxy')) updates.bboxes_xyxy = bboxes
    return Object.keys(updates).length > 0 ? updates : null
  }
  if ((event.tool === 'bbox' || event.tool === 'rect' || event.tool === 'grid') && event.bboxXyxy) {
    const [x1, y1, x2, y2] = event.bboxXyxy
    const width = Math.max(0, x2 - x1)
    const height = Math.max(0, y2 - y1)
    if (width <= 0 || height <= 0) return Object.keys(updates).length ? updates : null
    if (event.tool === 'grid') {
      if (targetParameters.has('origin_x')) updates.origin_x = roundInteractionNumber(x1)
      if (targetParameters.has('origin_y')) updates.origin_y = roundInteractionNumber(y1)
      if (targetParameters.has('roi_width')) updates.roi_width = roundInteractionNumber(width)
      if (targetParameters.has('roi_height')) updates.roi_height = roundInteractionNumber(height)
      if (targetParameters.has('step_x') && (currentParameters.step_x == null || currentParameters.step_x === '')) updates.step_x = roundInteractionNumber(width)
      if (targetParameters.has('step_y') && (currentParameters.step_y == null || currentParameters.step_y === '')) updates.step_y = roundInteractionNumber(height)
    }
    if (targetParameters.has('x')) updates.x = roundInteractionNumber(x1)
    if (targetParameters.has('y')) updates.y = roundInteractionNumber(y1)
    if (targetParameters.has('width')) updates.width = roundInteractionNumber(width)
    if (targetParameters.has('height')) updates.height = roundInteractionNumber(height)
    if (targetParameters.has('bbox_xyxy')) {
      updates.bbox_xyxy = event.bboxXyxy.map(roundInteractionNumber)
      updates.roi_kind = 'bbox'
    }
    if (targetParameters.has('search_bbox_xyxy')) updates.search_bbox_xyxy = event.bboxXyxy.map(roundInteractionNumber)
    if (targetParameters.has('source_points')) {
      updates.source_points = [
        [roundInteractionNumber(x1), roundInteractionNumber(y1)],
        [roundInteractionNumber(x2), roundInteractionNumber(y1)],
        [roundInteractionNumber(x2), roundInteractionNumber(y2)],
        [roundInteractionNumber(x1), roundInteractionNumber(y2)],
      ]
    }
    return updates
  }
  if (event.tool === 'polygon' && event.polygonsXy?.length) {
    const polygons = event.polygonsXy
      .filter((polygon) => polygon.length >= 3)
      .map((polygon) => polygon.map(
        ([pointX, pointY]) => [
          roundInteractionNumber(pointX),
          roundInteractionNumber(pointY),
        ],
      ))
    if (polygons.length === 0) return Object.keys(updates).length ? updates : null
    if (targetParameters.has('polygons_xy')) updates.polygons_xy = polygons
    return Object.keys(updates).length > 0 ? updates : null
  }
  if ((event.tool === 'polygon' || event.tool === 'contour') && event.pointsXy && event.pointsXy.length >= 3) {
    const points = event.pointsXy.map(([pointX, pointY]) => [roundInteractionNumber(pointX), roundInteractionNumber(pointY)])
    if (targetParameters.has('source_points')) updates.source_points = points
    if (targetParameters.has('polygon_xy')) {
      updates.polygon_xy = points
      updates.roi_kind = 'polygon'
    }
    if (targetParameters.has('contour_polygon_xy')) updates.contour_polygon_xy = points
    if (targetParameters.has('search_bbox_xyxy')) updates.search_bbox_xyxy = buildBoundingBoxFromPoints(points)
    if (points.length === 4) {
      const [outputWidth, outputHeight] = estimateFourPointOutputSize(points)
      if (targetParameters.has('output_width')) updates.output_width = outputWidth
      if (targetParameters.has('output_height')) updates.output_height = outputHeight
    }
    return updates
  }
  if (
    (event.tool === 'positive-point' || event.tool === 'negative-point')
    && event.pointsXy
  ) {
    const points = event.pointsXy.map(
      ([pointX, pointY]) => [
        roundInteractionNumber(pointX),
        roundInteractionNumber(pointY),
      ],
    )
    const parameterName = event.tool === 'positive-point'
      ? 'positive_points_xy'
      : 'negative_points_xy'
    if (targetParameters.has(parameterName)) updates[parameterName] = points
    return Object.keys(updates).length > 0 ? updates : null
  }
  if (event.tool === 'point' && event.pointsXy?.length === 1) {
    const [pointX, pointY] = event.pointsXy[0]
    if (targetParameters.has('point_xy')) {
      updates.point_xy = [
        roundInteractionNumber(pointX),
        roundInteractionNumber(pointY),
      ]
    }
    return Object.keys(updates).length > 0 ? updates : null
  }
  if (event.tool === 'circle' && event.circle) {
    const radius = Math.max(1, event.circle.radius)
    const currentCenterTolerance = Number(currentParameters.center_tolerance_px)
    const currentRadiusTolerance = Number(currentParameters.radius_tolerance_px)
    if (targetParameters.has('center_x')) updates.center_x = roundInteractionNumber(event.circle.centerX)
    if (targetParameters.has('center_y')) updates.center_y = roundInteractionNumber(event.circle.centerY)
    if (targetParameters.has('radius')) updates.radius = roundInteractionNumber(radius)
    if (targetParameters.has('reference_center_xy')) {
      updates.reference_center_xy = [
        roundInteractionNumber(event.circle.centerX),
        roundInteractionNumber(event.circle.centerY),
      ]
    }
    if (targetParameters.has('reference_radius_px')) {
      updates.reference_radius_px = roundInteractionNumber(radius)
    }
    if (targetParameters.has('center_tolerance_px')) {
      updates.center_tolerance_px = Number.isFinite(currentCenterTolerance) && currentCenterTolerance > 0
        ? currentCenterTolerance
        : roundInteractionNumber(radius)
    }
    if (targetParameters.has('radius_tolerance_px')) {
      updates.radius_tolerance_px = Number.isFinite(currentRadiusTolerance) && currentRadiusTolerance > 0
        ? currentRadiusTolerance
        : roundInteractionNumber(Math.max(1, radius * 0.25))
    }
    if (targetParameters.has('search_bbox_xyxy')) {
      updates.search_bbox_xyxy = [
        roundInteractionNumber(event.circle.centerX - radius),
        roundInteractionNumber(event.circle.centerY - radius),
        roundInteractionNumber(event.circle.centerX + radius),
        roundInteractionNumber(event.circle.centerY + radius),
      ]
    }
    if (targetParameters.has('min_radius')) updates.min_radius = Math.max(0, Math.floor(radius * 0.75))
    if (targetParameters.has('max_radius')) updates.max_radius = Math.max(1, Math.ceil(radius * 1.25))
    if (targetParameters.has('min_dist')) updates.min_dist = Math.max(1, Math.ceil(radius * 2))
    if (targetParameters.has('minimum_radius_px')) updates.minimum_radius_px = Math.max(0, Math.floor(radius * 0.75))
    if (targetParameters.has('maximum_radius_px')) updates.maximum_radius_px = Math.max(1, Math.ceil(radius * 1.25))
    if (targetParameters.has('minimum_center_distance_px')) {
      updates.minimum_center_distance_px = Math.max(1, Math.ceil(radius * 2))
    }
    return updates
  }
  if (event.tool === 'line' && event.lineXyxy) {
    const arrayUpdates = arrayStepUpdates(event.targetParameters, event.lineXyxy)
    if (arrayUpdates) return { ...updates, ...arrayUpdates }
    const [x1, y1, x2, y2] = event.lineXyxy
    const length = Math.max(1, Math.hypot(x2 - x1, y2 - y1))
    const angleDeg = roundInteractionNumber((Math.atan2(y2 - y1, x2 - x1) * 180) / Math.PI)
    const normalizedAngleDeg = normalizeLineAngleDeg(angleDeg)
    const angleToleranceDeg = readLineInteractionAngleToleranceDeg(event)
    const searchPadding = readLineInteractionSearchPadding(event, length)
    if (targetParameters.has('line_xyxy')) updates.line_xyxy = event.lineXyxy.map(roundInteractionNumber)
    if (targetParameters.has('min_line_length')) updates.min_line_length = roundInteractionNumber(length)
    if (targetParameters.has('angle_deg')) updates.angle_deg = normalizedAngleDeg
    if (targetParameters.has('line_angle_deg')) updates.line_angle_deg = normalizedAngleDeg
    if (targetParameters.has('angle_min_deg')) updates.angle_min_deg = roundInteractionNumber(Math.max(-90, normalizedAngleDeg - angleToleranceDeg))
    if (targetParameters.has('angle_max_deg')) updates.angle_max_deg = roundInteractionNumber(Math.min(90, normalizedAngleDeg + angleToleranceDeg))
    if (targetParameters.has('search_bbox_xyxy')) {
      updates.search_bbox_xyxy = [
        roundInteractionNumber(Math.min(x1, x2) - searchPadding),
        roundInteractionNumber(Math.min(y1, y2) - searchPadding),
        roundInteractionNumber(Math.max(x1, x2) + searchPadding),
        roundInteractionNumber(Math.max(y1, y2) + searchPadding),
      ]
    }
    return updates
  }
  if (event.tool === 'point-pair' && event.pairLinesXyxy && event.pairLinesXyxy.length > 0) {
    if (targetParameters.has('source_points') && targetParameters.has('target_points')) {
      const pointPairs = event.pairLinesXyxy.slice(-3)
      updates.source_points = pointPairs.map(([sourceX, sourceY]) => [
        roundInteractionNumber(sourceX),
        roundInteractionNumber(sourceY),
      ])
      updates.target_points = pointPairs.map(([_sourceX, _sourceY, targetX, targetY]) => [
        roundInteractionNumber(targetX),
        roundInteractionNumber(targetY),
      ])
    }
    if (targetParameters.has('debug_manual_pair_lines_xyxy')) {
      updates.debug_manual_pair_lines_xyxy = mergePairLineList(
        currentParameters.debug_manual_pair_lines_xyxy,
        event.pairLinesXyxy,
      )
    }
    return Object.keys(updates).length ? updates : null
  }
  if (event.tool === 'match-line') {
    if (targetParameters.has('debug_selected_match_ids')) {
      updates.debug_selected_match_ids = toggleStringSelectionList(
        currentParameters.debug_selected_match_ids,
        readStringArrayParameter(event.parameters?.debug_selected_match_ids),
      )
    }
    return Object.keys(updates).length ? updates : null
  }
  if (event.tool === 'homography-overlay') {
    return Object.keys(updates).length ? updates : null
  }
  return Object.keys(updates).length ? updates : null
}

function toggleStringSelectionList(currentValue: unknown, pickedValues: string[]): string[] {
  const selectedValues = readStringArrayParameter(currentValue)
  const selectedSet = new Set(selectedValues)
  for (const pickedValue of pickedValues) {
    if (selectedSet.has(pickedValue)) selectedSet.delete(pickedValue)
    else selectedSet.add(pickedValue)
  }
  return Array.from(selectedSet)
}

function readStringArrayParameter(value: unknown): string[] {
  if (!Array.isArray(value)) return []
  return value.flatMap((item) => (typeof item === 'string' && item.trim() ? [item.trim()] : []))
}

function mergePairLineList(
  currentValue: unknown,
  pickedLines: Array<[number, number, number, number]>,
): number[][] {
  const mergedLines = readPairLineArrayParameter(currentValue)
  const lineKeys = new Set(mergedLines.map((line) => line.join(',')))
  for (const pickedLine of pickedLines) {
    const normalizedLine = pickedLine.map(roundInteractionNumber)
    const lineKey = normalizedLine.join(',')
    if (!lineKeys.has(lineKey)) {
      mergedLines.push(normalizedLine)
      lineKeys.add(lineKey)
    }
  }
  return mergedLines
}

function readPairLineArrayParameter(value: unknown): number[][] {
  if (!Array.isArray(value)) return []
  return value.flatMap((item) => {
    if (!Array.isArray(item) || item.length < 4) return []
    const normalizedLine = item.slice(0, 4).map((point) => Number(point))
    return normalizedLine.every((point) => Number.isFinite(point))
      ? [normalizedLine.map(roundInteractionNumber)]
      : []
  })
}

function normalizeLineAngleDeg(angleDeg: number): number {
  let normalizedAngle = angleDeg % 180
  if (normalizedAngle >= 90) normalizedAngle -= 180
  if (normalizedAngle < -90) normalizedAngle += 180
  return roundInteractionNumber(normalizedAngle)
}

function readLineInteractionAngleToleranceDeg(event: PreviewImageInteractionApplyEvent): number {
  const value = event.angleToleranceDeg
  return typeof value === 'number' && Number.isFinite(value) ? Math.max(0, value) : 8
}

function readLineInteractionSearchPadding(event: PreviewImageInteractionApplyEvent, lineLength: number): number {
  const ratioValue = event.searchPaddingRatio
  const minValue = event.searchPaddingMin
  const ratio = typeof ratioValue === 'number' && Number.isFinite(ratioValue) ? Math.max(0, ratioValue) : 0.08
  const minPadding = typeof minValue === 'number' && Number.isFinite(minValue) ? Math.max(0, minValue) : 8
  return Math.max(minPadding, lineLength * ratio)
}

function buildBoundingBoxFromPoints(points: number[][]): [number, number, number, number] {
  const xValues = points.map((point) => point[0])
  const yValues = points.map((point) => point[1])
  return [
    roundInteractionNumber(Math.min(...xValues)),
    roundInteractionNumber(Math.min(...yValues)),
    roundInteractionNumber(Math.max(...xValues)),
    roundInteractionNumber(Math.max(...yValues)),
  ]
}

function estimateFourPointOutputSize(points: number[][]): [number, number] {
  const topWidth = pointDistance(points[0], points[1])
  const bottomWidth = pointDistance(points[3], points[2])
  const leftHeight = pointDistance(points[0], points[3])
  const rightHeight = pointDistance(points[1], points[2])
  return [Math.max(1, Math.ceil(Math.max(topWidth, bottomWidth))), Math.max(1, Math.ceil(Math.max(leftHeight, rightHeight)))]
}

function pointDistance(pointA: number[], pointB: number[]): number {
  return Math.hypot(pointB[0] - pointA[0], pointB[1] - pointA[1])
}

function roundInteractionNumber(value: number): number {
  return Math.round(value * 1000) / 1000
}

let versionRead: AbortController | undefined
const requestedVersionId = computed(() => typeof route.query.version_id === 'string' ? route.query.version_id.trim() : '')
onBeforeUnmount(() => versionRead?.abort())
watch([selectedProjectId, routeApplicationId, requestedVersionId], () => versionRead?.abort(), { flush: 'sync' })
watch([selectedProjectId, routeApplicationId, requestedVersionId], ([project, appId, versionId], [previousProject, previousApp]) => {
  if (project !== previousProject || appId !== previousApp || versionId) void loadPageWithQueryVersion()
})

async function loadPageWithQueryVersion(): Promise<void> {
  versionRead?.abort()
  const read = new AbortController()
  versionRead = read
  const versionId = requestedVersionId.value
  await loadPage()
  if (read.signal.aborted) return
  if (editorDisposed || !versionId || isNewApp.value || !routeApplicationId.value || !workflowApp.value) return
  const project = selectedProjectId.value
  const appId = routeApplicationId.value
  try {
    const detail = await getWorkflowAppVersion(project, appId, versionId, read.signal)
    if (read.signal.aborted || !workflowApp.value) return
    const document = parseWorkflowAppDocumentV1({
      format_id: WORKFLOW_APP_DOCUMENT_FORMAT,
      application: detail.application,
      template: detail.template,
    })
    await loadWorkflowDocument(document, t('workflowEditor.history.loaded', { version: detail.display_version }))
    if (read.signal.aborted) return
    const nextQuery = { ...route.query }
    delete nextQuery.version_id
    await router.replace({ query: nextQuery })
  } catch (error) {
    if (!read.signal.aborted) setActionError(`${t('workflowEditor.history.actionFailed')}: ${readWorkflowDocumentError(error)}`)
  }
}

useWorkflowEditorLifecycle({
  canvasRef,
  toolbarRef,
  loadPage: loadPageWithQueryVersion,
  handleKeydown,
  updateStageSize,
  stopNodeDrag,
  stopBoundaryDrag,
  stopPortConnection,
  stopStagePan,
  stopMinimapNavigation,
  cancelTransientGraphOperations: cancelTransientGroupOperations,
  revokePreviewImageObjectUrls,
})
</script>

<style scoped>
.workflow-editor-side-panel { top: var(--workflow-toolbar-bottom, 104px); right: 14px; bottom: 64px; width: 360px; max-width: calc(100% - 20px); padding: 0; gap: 0; overflow: hidden; transition: width 180ms cubic-bezier(0.2, 0.8, 0.2, 1), opacity 160ms ease, transform 180ms cubic-bezier(0.2, 0.8, 0.2, 1); }
.workflow-editor-side-panel--versions { width: 320px; }
.workflow-editor-side-panel :deep(aside.workflow-graph-floating-panel) { position: relative; inset: auto; width: 100%; max-width: none; height: 100%; min-height: 0; box-sizing: border-box; border: 0; box-shadow: none; animation: workflow-panel-content 140ms ease; }
@keyframes workflow-panel-content { from { opacity: 0.6; } to { opacity: 1; } }
@media (prefers-reduced-motion: reduce) { .workflow-editor-side-panel { transition: none; } .workflow-editor-side-panel :deep(aside.workflow-graph-floating-panel) { animation: none; } }
</style>
