<template>
  <div class="invoke-panel">
    <!-- Top context bar -->
    <section class="invoke-context-card">
      <div class="invoke-context-row">
        <div class="invoke-context-left">
          <span class="invoke-label">实例</span>
          <div class="invoke-runtime-select">
            <SelectField
              floating
              :model-value="selectedRuntimeId"
              :options="runtimeOptions"
              :disabled="isCurrentSubmitting || runtimes.length === 0"
              aria-label="选择调试实例"
              @update:model-value="(val) => emit('select-runtime', String(val || ''))"
            />
          </div>
          <span v-if="selectedRuntime" class="invoke-status-pill" :class="`is-${runtimeDotTone}`">
            <i class="invoke-dot" />
            {{ runtimeStateText }}
          </span>
          <span v-if="selectedRuntime" class="invoke-sep">|</span>
          <span v-if="selectedRuntime" class="invoke-muted">
            运行版本 <strong>{{ selectedRuntimeVersionLabel }}</strong>
          </span>
        </div>

        <div v-if="selectedRuntime" class="invoke-mode-group">
          <div class="invoke-mode-toggle" role="group" aria-label="调用方式">
            <button
              type="button"
              class="invoke-mode-btn"
              :class="{ 'is-active': submitMode === 'sync' }"
              :disabled="isCurrentSubmitting"
              @click="submitMode = 'sync'"
            >
              同步
            </button>
            <button
              type="button"
              class="invoke-mode-btn"
              :class="{ 'is-active': submitMode === 'async' }"
              :disabled="isCurrentSubmitting || recordMode === 'none'"
              :title="recordMode === 'none' ? '异步调用需要保存执行记录' : '提交异步执行'"
              data-invoke-mode-async
              @click="selectAsyncMode"
            >
              异步
            </button>
          </div>
          <span class="invoke-record-pill">执行记录 · {{ formatRecordModeLabel(recordMode) }}</span>
        </div>

        <div class="invoke-context-right">
          <button
            v-if="selectedRuntime"
            type="button"
            class="invoke-link-btn"
            @click="emit('open-runtime-config', selectedRuntime)"
          >
            查看实例配置
          </button>
          <Button variant="secondary" size="sm" :disabled="!requestExamples" @click="emit('open-examples')">
            <Copy :size="14" />
            请求示例
          </Button>
        </div>
      </div>

      <div v-if="selectedRuntime && recordMode === 'none'" class="invoke-context-row invoke-context-row--sub">
        <div class="invoke-async-warn" data-invoke-async-none-banner>
          <AlertTriangle :size="15" />
          <div class="invoke-async-warn__text">
            <strong>异步调用需要保存执行记录</strong>
            <button
              type="button"
              class="invoke-link-btn"
              @click="emit('open-runtime-config', selectedRuntime)"
            >
              修改配置
            </button>
          </div>
        </div>

      </div>
    </section>

    <div v-if="!selectedRuntime" class="invoke-empty-runtime">
      <EmptyState title="未选择运行实例" />
    </div>

    <div v-else-if="invokeBindings === null" class="invoke-empty-runtime">
      <EmptyState title="此版本没有启用应用调用入口，请使用图中配置的触发方式" />
    </div>
    <div v-else-if="contractMessage" class="invoke-empty-runtime">
      <EmptyState :title="contractMessage" />
    </div>
    <div v-else class="invoke-grid">
      <section class="invoke-card invoke-input-card">
        <div class="invoke-card__head invoke-card__head--split">
          <h3>调用输入 <small v-if="parsedContractInputs.some(item => !item.required)">选填项留空不发送</small></h3>
          <TabList :model-value="inputTab" :tabs="inputTabs" label="输入格式" variant="underline" @update:model-value="switchInputTab" />
        </div>
        <!-- 表单模式 -->
        <div v-if="inputTab === 'form'" class="invoke-form-body">
          <div v-if="parsedContractInputs.length === 0" class="invoke-empty-sub">
            无输入参数
          </div>

          <div v-for="input in parsedContractInputs" :key="input.bindingId" class="invoke-input-group">
            <div class="invoke-input-label">
              <strong :title="input.displayName">{{ input.displayName }}</strong>
              <code v-if="input.displayName !== input.bindingId" class="invoke-binding-id">{{ input.bindingId }}</code>
              <span class="invoke-field-kind">{{ inputKind(input) }}</span>
              <span :class="input.required ? 'invoke-req' : 'invoke-optional'">{{ input.required ? '必填' : '选填' }}</span>
            </div>

            <template v-if="input.payloadTypeId === 'image-ref.v1' || input.payloadTypeId === 'image-base64.v1'">
              <div v-if="input.payloadTypeId === 'image-ref.v1'" class="invoke-sources" role="group" :aria-label="input.displayName + ' 图片来源'">
                <button
                  v-for="source in imageSources" :key="source.value" type="button"
                  :aria-pressed="getFormState(input.bindingId).imageMode === source.value"
                  :disabled="isInputLocked || (source.value === 'upload' && submitMode === 'async')"
                  @click="selectSource(input.bindingId, source.value)"
                >
                  <component :is="source.icon" :size="14" />{{ source.label }}
                </button>
              </div>
              <template v-if="getFormState(input.bindingId).imageMode === 'local-path'">
                <input v-model="getFormState(input.bindingId).localPath" class="invoke-path" type="text"
                  :aria-label="input.displayName + ' 磁盘绝对路径'" placeholder="D:\Images\sample.jpg"
                  spellcheck="false" :disabled="isInputLocked" />
                <small class="invoke-field-hint">填写运行实例所在电脑可读取的绝对路径，无需上传。</small>
              </template>
              <template v-else-if="getFormState(input.bindingId).imageMode === 'storage'">
                <input v-model="getFormState(input.bindingId).objectKey" class="invoke-path" type="text"
                  :aria-label="input.displayName + ' 项目资源路径'" placeholder="inputs/sample.jpg"
                  spellcheck="false" :disabled="isInputLocked" />
                <small class="invoke-field-hint">相对于 projects/{{ projectId }}/，也支持完整资源键。</small>
              </template>
              <FilePicker
                v-else-if="getFormState(input.bindingId).imageMode === 'upload'"
                :id="`invoke-file-${input.bindingId}`"
                class="invoke-image-picker"
                :label="input.displayName"
                :model-value="getFormState(input.bindingId).file"
                :show-label="false"
                :disabled="isInputLocked"
                icon="image"
                accept="image/*"
                @update:model-value="onImageFileChange(input.bindingId, $event)"
              >
                <template #content>
                  <div v-if="getFormState(input.bindingId).file" class="invoke-image-preview">
                    <img :src="getFormState(input.bindingId).previewUrl" alt="" class="invoke-image-thumb" />
                    <div class="invoke-image-meta">
                      <strong :title="getFormState(input.bindingId).file?.name">{{ getFormState(input.bindingId).file?.name }}</strong>
                      <span>
                        {{ getFormState(input.bindingId).dimensions || '已选择图片' }}
                        · {{ formatFileSize(getFormState(input.bindingId).file?.size || 0) }}
                      </span>
                    </div>
                  </div>
                  <span v-else>点击或拖入图片</span>
                </template>
                <template #choose-label>{{ getFormState(input.bindingId).file ? '更换图片' : '选择图片' }}</template>
              </FilePicker>
              <template v-else>
                <textarea
                  v-model="getFormState(input.bindingId).jsonText"
                  rows="4"
                  spellcheck="false"
                  class="invoke-code-area"
                  :disabled="isInputLocked"
                  :aria-label="input.displayName + ' JSON'"
                />
              </template>
            </template>

            <!-- File inputs -->
            <template v-else-if="input.payloadTypeId === 'file-ref.v1' || input.payloadTypeId === 'file-refs.v1'">
              <textarea v-if="submitMode === 'async' || getFormState(input.bindingId).jsonText"
                v-model="getFormState(input.bindingId).jsonText" :aria-label="input.displayName + ' 文件引用'"
                placeholder="输入已上传文件的 JSON 引用" class="invoke-code-area" rows="3" :disabled="isInputLocked" />
              <FilePicker
                v-else
                :id="`invoke-generic-file-${input.bindingId}`"
                :label="input.displayName"
                :show-label="false"
                :model-value="getFormState(input.bindingId).files"
                :multiple="input.payloadTypeId === 'file-refs.v1'"
                :disabled="isInputLocked"
                @update:model-value="onGenericFilesChange(input.bindingId, $event)"
              />
            </template>

            <!-- Text input -->
            <template v-else-if="input.payloadTypeId === 'text.v1' && getFormState(input.bindingId).imageMode !== 'json'">
              <textarea
                v-model="getFormState(input.bindingId).textValue"
                rows="3"
                placeholder="输入文本内容"
                class="invoke-text-area"
                :disabled="isInputLocked"
                :aria-label="input.displayName"
              />
            </template>

            <!-- Structured value / JSON parameter -->
            <template v-else>
              <textarea
                v-model="getFormState(input.bindingId).jsonText"
                rows="3"
                spellcheck="false"
                class="invoke-code-area"
                :disabled="isInputLocked"
                :aria-label="input.displayName"
                :placeholder="input.payloadTypeId === 'value.v1' ? '输入 JSON 值，如 0、false 或对象' : '输入 JSON 数据'"
              />
            </template>
          </div>
        </div>

        <!-- JSON 模式 -->
        <div v-else class="invoke-form-body">
          <div class="invoke-json-toolbar">
            <SelectField
              v-if="hasImageRefInput"
              fit-options
              floating
              :model-value="imageRefSampleTransportKind"
              :options="imageRefTransportOptions"
              :disabled="isInputLocked"
              aria-label="image-ref 示例传输方式"
              @update:model-value="onTransportChange"
            />
            <Button variant="secondary" size="sm" :disabled="isInputLocked" @click="generateExample">
              生成示例输入
            </Button>
          </div>

          <textarea
            v-model="runtimePayloadText"
            aria-label="输入绑定 JSON"
            rows="11"
            spellcheck="false"
            class="invoke-code-area invoke-code-area--tall"
            :disabled="isInputLocked"
          />
        </div>

        <div class="invoke-actions">
          <InlineError :message="formValidationError" />
          <div class="invoke-form-footer">
            <Button
              v-if="canWrite"
              variant="primary"
              :disabled="!canSubmitInvoke"
              :loading="isCurrentSubmitting"
              data-invoke-submit-btn
              @click="handleInvoke"
            >
              {{
                isCurrentSubmitting
                  ? '调用中...'
                  : submitMode === 'async'
                    ? '提交异步执行'
                    : '调用一次'
              }}
            </Button>
            <Button
              variant="secondary"
              :disabled="isInputLocked"
              data-invoke-reset-btn
              @click="resetAllInputs"
            >
              重置
            </Button>
          </div>
        </div>
      </section>

      <!-- Right: 本次结果 / 本次执行 -->
      <section class="invoke-card">
        <div class="invoke-card__head invoke-card__head--split">
          <h3>{{ currentOutcome?.runningRun ? '本次执行' : '本次结果' }}</h3>
          <span
            v-if="currentOutcome?.run"
            class="invoke-result-badge"
            :class="`is-${runStateDotTone(currentOutcome.run.state)}`"
          >
            <i class="invoke-dot" />
            {{ formatRunDetailHeaderState(currentOutcome.run.state) }}
          </span>
        </div>

        <!-- 1. Idle -->
        <div v-if="!currentOutcome" class="invoke-empty-result">
          <FileText :size="36" class="invoke-empty-icon" />
          <strong>尚未调用</strong>
          <p>提交后将在这里显示执行状态和返回结果。</p>
        </div>

        <!-- 2. Disconnect / Unknown sync receipt -->
        <div v-else-if="currentOutcome.unknownReceipt" class="invoke-unknown-state" data-invoke-unknown-result>
          <div class="invoke-unknown-icon">
            <AlertTriangle :size="34" />
          </div>
          <h4>结果待确认</h4>
          <p>
            连接中断，未收到调用结果。<br />
            当前未保存执行记录，无法查询本次结果。
          </p>
          <div class="invoke-unknown-actions">
            <Button variant="secondary" @click="emit('open-runtime-details', selectedRuntime)">
              查看实例状态
            </Button>
            <Button variant="secondary" data-invoke-prepare-new-btn @click="prepareConfirmOpen = true">
              准备新调用
            </Button>
          </div>
        </div>

        <!-- 3. Async / Pending Running -->
        <div v-else-if="currentOutcome.runningRun" class="invoke-running-state">
          <div class="invoke-running-spinner-row">
            <span class="invoke-spinner" aria-hidden="true" />
            <strong>{{ formatRunStateLabel(currentOutcome.runningRun.state) }}</strong>
          </div>

          <dl class="invoke-kv">
            <div>
              <dt>执行编号</dt>
              <dd class="invoke-mono-copy">
                <span>{{ currentOutcome.runningRun.workflow_run_id }}</span>
                <button
                  type="button"
                  class="invoke-copy-mini"
                  title="复制执行编号"
                  @click="copyText(currentOutcome.runningRun.workflow_run_id)"
                >
                  <Copy :size="12" />
                </button>
              </dd>
            </div>
            <div>
              <dt>提交时间</dt>
              <dd>{{ formatSystemDateTime(currentOutcome.runningRun.created_at) }}</dd>
            </div>
            <div>
              <dt>执行方式</dt>
              <dd>异步</dd>
            </div>
            <div>
              <dt>记录方式</dt>
              <dd>{{ formatRecordModeLabel(readRunRecordMode(currentOutcome.runningRun, selectedRuntime)) }}</dd>
            </div>
          </dl>

          <div class="invoke-running-actions">
            <Button
              variant="secondary"
              size="sm"
              :loading="fetchingRun"
              @click="refreshRunningRun(currentOutcome.runningRun)"
            >
              <RefreshCw v-if="!fetchingRun" :size="14" />
              刷新状态
            </Button>
            <Button
              v-if="canWrite"
              variant="secondary"
              size="sm"
              :disabled="cancellingRun"
              @click="cancelConfirmRun = currentOutcome.runningRun"
            >
              <XCircle :size="14" />
              取消执行
            </Button>
            <button
              type="button"
              class="invoke-link-btn"
              @click="emit('view-run-record', currentOutcome.runningRun)"
            >
              查看记录 ›
            </button>
          </div>
        </div>

        <!-- 4. Capacity full -->
        <div v-else-if="currentOutcome.capacityMessage" class="invoke-notice-box is-warn">
          <strong>实例当前满载</strong>
          <p>{{ currentOutcome.capacityMessage }}</p>
        </div>

        <!-- 5. Request / Validation error -->
        <div v-else-if="currentOutcome.errorMessage" class="invoke-notice-box is-bad">
          <strong>调用未完成</strong>
          <p>{{ currentOutcome.errorMessage }}</p>
        </div>

        <!-- 6. Terminal Run Result -->
        <div v-else-if="currentOutcome.run" class="invoke-done-state">
          <TabList
            :model-value="resultTab"
            :tabs="resultTabs"
            label="结果视图"
            variant="underline"
            @update:model-value="(val) => (resultTab = val as 'result' | 'json')"
          />

          <div v-if="resultTab === 'result'" class="invoke-result-body">
            <div class="invoke-result-split">
              <div class="invoke-result-viewer">
                <WorkflowRuntimeBodyViewer
                  v-if="terminalBody"
                  :project-id="projectId"
                  :status-code="terminalStatusCode"
                  :body="terminalBody"
                  :hide-summary="terminalStatusCode === null"
                />
                <div v-else-if="currentOutcome.run.error" class="invoke-err-detail">
                  <strong>{{ currentOutcome.run.error.code }}</strong>
                  <p>{{ currentOutcome.run.error.message }}</p>
                </div>
                <p v-else class="invoke-muted">无可渲染图像输出，请切换 JSON 查看完整结构。</p>
              </div>
              <dl class="invoke-meta-side">
                <div>
                  <dt>执行编号</dt>
                  <dd class="invoke-mono-copy">
                    <span>{{ shortRunId(currentOutcome.run.workflow_run_id) }}</span>
                    <button
                      type="button"
                      class="invoke-copy-mini"
                      title="复制完整执行编号"
                      @click="copyText(currentOutcome.run.workflow_run_id)"
                    >
                      <Copy :size="12" />
                    </button>
                  </dd>
                </div>
                <div>
                  <dt>执行时间</dt>
                  <dd>{{ formatSystemDateTime(currentOutcome.run.finished_at || currentOutcome.run.created_at) }}</dd>
                </div>
                <div>
                  <dt>耗时</dt>
                  <dd>{{ formatRunDuration(currentOutcome.run.started_at || currentOutcome.run.created_at, currentOutcome.run.finished_at) }}</dd>
                </div>
              </dl>
            </div>
          </div>

          <div v-else class="invoke-result-json">
            <p v-if="terminalJsonPreview.truncated" class="invoke-truncate-hint">
              JSON 共 {{ terminalJsonPreview.totalLines }} 行，当前仅显示前 {{ terminalJsonPreview.shownLines }} 行。
            </p>
            <pre class="invoke-json-pre">{{ terminalJsonPreview.text }}</pre>
          </div>

          <div class="invoke-result-footer">
            <Button
              v-if="readRunRecordMode(currentOutcome.run, selectedRuntime) !== 'none'"
              variant="secondary"
              size="sm"
              @click="emit('view-run-record', currentOutcome.run)"
            >
              查看记录
            </Button>
            <Button variant="secondary" size="sm" @click="copyResultJson">
              {{ resultCopyFeedback || '复制结果' }}
            </Button>
          </div>
        </div>
      </section>
    </div>

    <!-- Confirm: Prepare new invoke after unknown sync receipt -->
    <ConfirmDialog
      v-if="prepareConfirmOpen"
      title="准备新的调用？"
      cancel-label="返回检查"
      confirm-label="准备新调用"
      confirm-variant="primary"
      @cancel="prepareConfirmOpen = false"
      @confirm="confirmPrepareNewInvoke"
    >
      <div class="invoke-confirm-box">
        <div class="invoke-confirm-target">
          <span class="invoke-muted">运行实例</span>
          <strong>{{ selectedRuntime?.display_name || selectedRuntimeId }}</strong>
        </div>
        <p class="invoke-confirm-warn">上次调用可能已执行，再次调用可能重复保存或计数。</p>
        <p class="invoke-confirm-note">确认后仅准备输入，不会立即调用。</p>
      </div>
    </ConfirmDialog>

    <!-- Confirm: Cancel async execution -->
    <ConfirmDialog
      v-if="cancelConfirmRun"
      title="取消执行？"
      :message="`确定提交取消执行请求吗？编号 ${cancelConfirmRun.workflow_run_id}，最终状态以后端回执为准。`"
      confirm-label="确认取消执行"
      cancel-label="继续等待"
      confirm-variant="danger"
      :busy="cancellingRun"
      @cancel="cancelConfirmRun = null"
      @confirm="confirmCancelRun"
    />
  </div>
</template>

<script setup lang="ts">
import { AlertTriangle, Copy, FileText, FolderOpen, HardDrive, RefreshCw, Upload, XCircle } from '@lucide/vue'
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'

import { getErrorMessage } from '@/shared/api/error'
import { formatSystemDateTime } from '@/shared/formatters/date-time'
import Button from '@/shared/ui/components/Button.vue'
import FilePicker from '@/shared/ui/components/FilePicker.vue'
import ConfirmDialog from '@/shared/ui/components/ConfirmDialog.vue'
import SelectField from '@/shared/ui/components/Select.vue'
import EmptyState from '@/shared/ui/feedback/EmptyState.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import TabList, { type TabListItem } from '@/shared/ui/navigation/TabList.vue'
import { useWorkflowResourceStream } from '../composables/useWorkflowResourceStream'
import { buildWorkflowRuntimeInputSample, type ImageRefSampleTransportKind } from '../runtime-input-samples'
import {
  cancelWorkflowRun,
  createWorkflowRun,
  getWorkflowRun,
  invokeWorkflowAppRuntime,
} from '../services/workflow-runtime.service'
import type {
  FlowApplication,
  FlowApplicationBinding,
  WorkflowAppRuntime,
  WorkflowGraphTemplate,
  WorkflowJsonObject,
  WorkflowRun,
} from '../types'
import {
  extractRunResponseBody,
  extractRunResponseStatusCode,
  formatBoundedJson,
  formatRecordModeLabel,
  formatRunDetailHeaderState,
  formatRunDuration,
  formatRunStateLabel,
  isCapacityError,
  isDisconnectOrUnknownReceiptError,
  isTerminalRunState,
  readRunRecordMode,
  readRuntimeRecordMode,
  runStateDotTone,
} from '../utils/workflow-run-display'
import type { WorkflowAppRequestExamples } from '../workflow-app-request-examples'
import WorkflowRuntimeBodyViewer from './WorkflowRuntimeBodyViewer.vue'

import { imagePathPayload, isObject, readInvokeJson, validateInvokeInputs, type ImagePathKind, type InvokeInput } from '../invoke-inputs'

type ImageMode = 'upload' | ImagePathKind | 'json'
interface FormFieldState {
  imageMode: ImageMode
  localPath: string
  objectKey: string
  textPayload?: WorkflowJsonObject
  file: File | null
  files: File[]
  previewUrl: string
  dimensions: string
  textValue: string
  jsonText: string
}

interface RuntimeOutcomeState {
  run: WorkflowRun | null
  runningRun: WorkflowRun | null
  unknownReceipt: boolean
  inputUnlockedAfterUnknown: boolean
  capacityMessage: string
  errorMessage: string
}

const props = defineProps<{
  projectId: string
  applicationId: string
  application: FlowApplication | null
  graph: WorkflowGraphTemplate | null
  runtimes: WorkflowAppRuntime[]
  selectedRuntimeId: string
  selectedRuntimeVersionLabel: string
  contract: WorkflowJsonObject | null
  contractMessage?: string
  canWrite: boolean
  requestExamples: WorkflowAppRequestExamples | null
}>()

const emit = defineEmits<{
  'select-runtime': [runtimeId: string]
  'open-examples': []
  'open-runtime-config': [runtime: WorkflowAppRuntime]
  'open-runtime-details': [runtime: WorkflowAppRuntime]
  'view-run-record': [run: WorkflowRun]
  'run-completed': [run: WorkflowRun]
}>()

const submitMode = ref<'sync' | 'async'>('sync')
const inputTab = ref<'form' | 'json'>('form')
const resultTab = ref<'result' | 'json'>('result')
const imageRefSampleTransportKind = ref<ImageRefSampleTransportKind>('storage')
const runtimePayloadText = ref('{}')
const formStates = reactive<Record<string, FormFieldState>>(Object.create(null))
const formValidationError = ref<string | null>(null)
const submittingRuntimeId = ref<string | null>(null)
const fetchingRun = ref(false)
const cancellingRun = ref(false)
const prepareConfirmOpen = ref(false)
const cancelConfirmRun = ref<WorkflowRun | null>(null)
const resultCopyFeedback = ref('')

// 按实例隔离调用结果，防止切实例时污染其它实例的结果面板
const outcomesByRuntimeId = ref<Record<string, RuntimeOutcomeState>>({})
const latestInvokeTokenByRuntimeId = ref<Record<string, number>>({})
let nextInvokeToken = 1

const inputTabs: TabListItem[] = [
  { id: 'form', label: '表单' },
  { id: 'json', label: 'JSON' },
]

const resultTabs: TabListItem[] = [
  { id: 'result', label: '结果' },
  { id: 'json', label: 'JSON' },
]

const imageSources = [
  { value: 'upload', label: '上传图片', icon: Upload },
  { value: 'local-path', label: '磁盘路径', icon: HardDrive },
  { value: 'storage', label: '项目资源', icon: FolderOpen },
] as const

const imageRefTransportOptions = [
  { value: 'storage', label: '项目资源路径' },
  { value: 'local-path', label: '磁盘绝对路径' },
]

function inputKind(input: InvokeInput) {
  const kinds: Record<string, string> = {
    'image-ref.v1': '图片引用', 'image-base64.v1': '图片 Base64', 'file-ref.v1': '文件',
    'file-refs.v1': '多文件', 'text.v1': '文本', 'value.v1': 'JSON 值',
    'anomaly-result.v1': '异常检测结果', 'anomaly-results-batch.v1': '批量异常检测结果',
  }
  return kinds[input.payloadTypeId] ?? input.payloadTypeId
}

const selectedRuntime = computed(
  () => props.runtimes.find((rt) => rt.workflow_runtime_id === props.selectedRuntimeId) ?? null,
)

const runtimeOptions = computed(() =>
  props.runtimes.map((rt) => ({
    value: rt.workflow_runtime_id,
    label: rt.display_name || rt.workflow_runtime_id,
  })),
)

const recordMode = computed(() => readRuntimeRecordMode(selectedRuntime.value))

const runtimeDotTone = computed(() => {
  const s = selectedRuntime.value?.observed_state ?? ''
  if (s === 'running') return 'ok'
  if (s === 'failed') return 'bad'
  if (s === 'starting' || s === 'stopping') return 'warn'
  return 'neutral'
})

const runtimeStateText = computed(() => {
  const s = selectedRuntime.value?.observed_state ?? ''
  if (s === 'running') return '运行中'
  if (s === 'stopped' || s === 'created') return '已停止'
  if (s === 'starting') return '启动中'
  if (s === 'stopping') return '停止中'
  if (s === 'failed') return '异常'
  return s || '未知'
})

const invokeBindings = computed(() => {
  const routes = props.contract?.entry_routes_v2
  if (!Array.isArray(routes)) return undefined
  const route = routes.find(r => r && typeof r === 'object' && 'kind' in r && r.kind === 'invoke') as WorkflowJsonObject | undefined
  return Array.isArray(route?.inputs) ? new Set(route.inputs) : null
})

const parsedContractInputs = computed<InvokeInput[]>(() => {
  const contractInputs = props.contract?.inputs
  if (Array.isArray(contractInputs)) {
    return contractInputs
      .filter((item): item is WorkflowJsonObject => Boolean(item && typeof item === 'object' && !Array.isArray(item)))
      .map((item) => {
        const bindingId = typeof item.binding_id === 'string' ? item.binding_id : ''
        const displayName =
          (typeof item.display_name === 'string' && item.display_name.trim())
          || (typeof item.title === 'string' && item.title.trim())
          || bindingId
        const payloadTypeId = typeof item.payload_type_id === 'string' ? item.payload_type_id : 'value.v1'
        return {
          bindingId,
          displayName,
          payloadTypeId,
          required: item.required === true,
        }
      })
      .filter(item => Boolean(item.bindingId) && (invokeBindings.value === undefined || invokeBindings.value?.has(item.bindingId)))
  }
  const templateInputs = new Map((props.graph?.template_inputs ?? []).map((i) => [i.input_id, i]))
  return (props.application?.bindings ?? [])
    .filter((b: FlowApplicationBinding) => b.direction === 'input')
    .map((b: FlowApplicationBinding) => {
      const meta = b.metadata ?? {}
      const tpl = templateInputs.get(b.template_port_id)
      const payloadTypeId =
        (typeof b.config.payload_type_id === 'string' && b.config.payload_type_id)
        || (typeof meta.payload_type_id === 'string' && meta.payload_type_id)
        || tpl?.payload_type_id
        || 'value.v1'
      const displayName =
        (typeof meta.display_name === 'string' && meta.display_name.trim())
        || b.binding_id
      return {
        bindingId: b.binding_id,
        displayName,
        payloadTypeId,
        required: b.required,
      }
    })
})

const hasImageRefInput = computed(() =>
  parsedContractInputs.value.some((i) => i.payloadTypeId === 'image-ref.v1' || i.bindingId === 'request_image_ref'),
)

const isCurrentSubmitting = computed(
  () => Boolean(selectedRuntime.value && submittingRuntimeId.value === selectedRuntime.value.workflow_runtime_id),
)

const currentOutcome = computed<RuntimeOutcomeState | null>(() => {
  const rid = props.selectedRuntimeId
  return rid ? outcomesByRuntimeId.value[rid] ?? null : null
})

const isInputLocked = computed(() => {
  if (isCurrentSubmitting.value) return true
  if (currentOutcome.value?.unknownReceipt && !currentOutcome.value.inputUnlockedAfterUnknown) {
    return true
  }
  return false
})

const canSubmitInvoke = computed(() => {
  if (invokeBindings.value === null || !props.canWrite || props.contractMessage || !selectedRuntime.value || isInputLocked.value) return false
  if (submitMode.value === 'async' && recordMode.value === 'none') return false
  return true
})

const terminalBody = computed(() => extractRunResponseBody(currentOutcome.value?.run))
const terminalStatusCode = computed(() => extractRunResponseStatusCode(currentOutcome.value?.run))
const terminalJsonPreview = computed(() =>
  formatBoundedJson(
    currentOutcome.value?.run
      ? {
          workflow_run_id: currentOutcome.value.run.workflow_run_id,
          state: currentOutcome.value.run.state,
          outputs: currentOutcome.value.run.outputs,
          template_outputs: currentOutcome.value.run.template_outputs,
          error: currentOutcome.value.run.error,
          metadata: currentOutcome.value.run.metadata,
        }
      : {},
  ),
)

function getFormState(bindingId: string): FormFieldState {
  if (!formStates[bindingId]) {
    const isRef = parsedContractInputs.value.some(input => input.bindingId === bindingId && input.payloadTypeId === 'image-ref.v1')
    formStates[bindingId] = {
      imageMode: isRef && submitMode.value === 'async' ? 'local-path' : 'upload',
      localPath: '', objectKey: '', file: null, files: [], previewUrl: '', dimensions: '', textValue: '', jsonText: '',
    }
  }
  return formStates[bindingId]
}

function clearImage(bindingId: string) {
  const state = getFormState(bindingId)
  if (state.previewUrl) URL.revokeObjectURL(state.previewUrl)
  state.previewUrl = ''
  state.file = null
  state.dimensions = ''
}

function selectSource(bindingId: string, mode: ImageMode) {
  const state = getFormState(bindingId)
  if (mode === state.imageMode) return
  clearImage(bindingId)
  state.imageMode = mode
  state.jsonText = ''
  formValidationError.value = null
}

function clearForm() {
  for (const key of Object.keys(formStates)) {
    clearImage(key)
    delete formStates[key]
  }
}

function resetAllInputs() {
  clearForm()
  runtimePayloadText.value = '{}'
  formValidationError.value = null
}

onBeforeUnmount(clearForm)
// 实例状态轮询可能重新构造同一份契约，只有切换实例、版本或输入定义时才清空。
watch(() => JSON.stringify([
  props.projectId, props.applicationId, props.selectedRuntimeId, selectedRuntime.value?.active_revision_id,
  props.selectedRuntimeVersionLabel, parsedContractInputs.value,
]), resetAllInputs)

function generateExample() {
  const sample: WorkflowJsonObject = Object.create(null)
  for (const input of parsedContractInputs.value) {
    const kind = input.payloadTypeId
    if (kind === 'image-base64.v1' && !input.required && hasImageRefInput.value) continue
    if (kind === 'image-ref.v1' && imageRefSampleTransportKind.value === 'storage') {
      sample[input.bindingId] = imagePathPayload('storage', 'inputs/sample.png', props.projectId)
    } else if (kind === 'text.v1') {
      sample[input.bindingId] = { text: 'sample text', media_type: 'text/plain', charset: 'utf-8' }
    } else if (kind === 'value.v1') {
      sample[input.bindingId] = { value: {} }
    } else {
      sample[input.bindingId] = buildWorkflowRuntimeInputSample(kind, input.bindingId, imageRefSampleTransportKind.value)
    }
  }
  runtimePayloadText.value = JSON.stringify(sample, null, 2)
  formValidationError.value = null
}

watch(recordMode, (nextMode) => {
  if (nextMode === 'none' && submitMode.value === 'async') {
    submitMode.value = 'sync'
  }
})

function selectAsyncMode(): void {
  if (recordMode.value === 'none' || isInputLocked.value) return
  if (Object.values(formStates).some(state => state.files.length)
    || parsedContractInputs.value.some(input => input.payloadTypeId === 'image-ref.v1' && formStates[input.bindingId]?.file)) {
    formValidationError.value = '异步调用不支持直接上传，请先清除文件，改用路径或 JSON 引用。'
    return
  }
  submitMode.value = 'async'
  for (const input of parsedContractInputs.value) {
    if (input.payloadTypeId === 'image-ref.v1' && getFormState(input.bindingId).imageMode === 'upload') {
      selectSource(input.bindingId, 'local-path')
    }
  }
}

function onTransportChange(val: string | number | boolean | null): void {
  imageRefSampleTransportKind.value = val === 'local-path' ? 'local-path' : 'storage'
}

function populateFormFromPayload(payload: WorkflowJsonObject) {
  clearForm()
  for (const input of parsedContractInputs.value) {
    const id = input.bindingId
    if (!Object.hasOwn(payload, id)) continue
    const state = getFormState(id)
    const value = payload[id]
    if (input.payloadTypeId === 'text.v1' && isObject(value) && typeof value.text === 'string') {
      state.textValue = value.text
      state.textPayload = value
      continue
    }
    if (input.payloadTypeId === 'image-ref.v1' && isObject(value)) {
      const kind = value.transport_kind
      const path = kind === 'storage' ? value.object_key : value.local_path
      if ((kind === 'storage' || kind === 'local-path') && typeof path === 'string'
        && Object.keys(value).length === 3 && typeof value.media_type === 'string') {
        try {
          if (imagePathPayload(kind, path, props.projectId).media_type === value.media_type) {
            state.imageMode = kind
            if (kind === 'storage') state.objectKey = path
            else state.localPath = path
            continue
          }
        } catch { /* 保留自定义引用的原始 JSON，供用户修正。 */ }
      }
    }
    state.imageMode = 'json'
    state.jsonText = JSON.stringify(value, null, 2)
  }
}

function switchInputTab(nextTab: string) {
  if (isInputLocked.value || nextTab === inputTab.value) return
  formValidationError.value = null
  try {
    if (nextTab === 'json') {
      if (Object.values(formStates).some(state => state.file)) throw new Error('JSON 无法包含本次选择的文件，请先清除文件或使用表单调用。')
      runtimePayloadText.value = JSON.stringify(readFormBindings(), null, 2)
      inputTab.value = 'json'
    } else {
      populateFormFromPayload(readInvokeJson(runtimePayloadText.value, parsedContractInputs.value))
      inputTab.value = 'form'
    }
  } catch (error) {
    formValidationError.value = getErrorMessage(error)
  }
}

function onImageFileChange(bindingId: string, value: File | File[] | null): void {
  if (isInputLocked.value) return
  const file = Array.isArray(value) ? value[0] : value
  clearImage(bindingId)
  formValidationError.value = null
  if (file) {
    const st = getFormState(bindingId)
    st.file = file
    const url = URL.createObjectURL(file)
    st.previewUrl = url
    const img = new Image()
    img.onload = () => {
      if (st.previewUrl !== url) return
      st.dimensions = `${img.naturalWidth} × ${img.naturalHeight}`
    }
    img.src = url
  }
}

function onGenericFilesChange(bindingId: string, value: File | File[] | null): void {
  if (isInputLocked.value) return
  const state = getFormState(bindingId)
  state.files = Array.isArray(value) ? value : value ? [value] : []
  state.file = state.files[0] ?? null
  formValidationError.value = null
}

function fileToBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => {
      const result = String(reader.result ?? '')
      const comma = result.indexOf(',')
      resolve(comma >= 0 ? result.slice(comma + 1) : result)
    }
    reader.onerror = () => reject(new Error('读取图像文件失败'))
    reader.readAsDataURL(file)
  })
}

function readFormBindings(): WorkflowJsonObject {
  const bindings: WorkflowJsonObject = Object.create(null)
  for (const { bindingId, payloadTypeId, displayName } of parsedContractInputs.value) {
    const state = getFormState(bindingId)
    if (payloadTypeId === 'image-ref.v1' && (state.imageMode === 'local-path' || state.imageMode === 'storage')) {
      const path = state.imageMode === 'local-path' ? state.localPath : state.objectKey
      if (path.trim()) bindings[bindingId] = imagePathPayload(state.imageMode, path, props.projectId)
    } else if (payloadTypeId === 'text.v1' && state.imageMode !== 'json') {
      if (state.textValue.trim()) bindings[bindingId] = {
        media_type: 'text/plain', charset: 'utf-8', ...state.textPayload, text: state.textValue,
      }
    } else if (state.jsonText.trim()) {
      try {
        const parsed: unknown = JSON.parse(state.jsonText)
        bindings[bindingId] = payloadTypeId === 'value.v1' && !(isObject(parsed) && Object.hasOwn(parsed, 'value'))
          ? { value: parsed } : parsed
      } catch {
        throw new Error('参数“' + displayName + '”的 JSON 格式有误。')
      }
    }
  }
  return bindings
}

async function buildInvokePayload() {
  const inputs = parsedContractInputs.value
  const inputBindings = inputTab.value === 'json'
    ? readInvokeJson(runtimePayloadText.value, inputs) : readFormBindings()
  const fileUploads: Array<{ bindingId: string; file: File }> = []
  if (inputTab.value === 'form') {
    for (const { bindingId, payloadTypeId } of inputs) {
      const state = getFormState(bindingId)
      if (!state.file) continue
      if (payloadTypeId === 'image-base64.v1') {
        const file = state.file
        inputBindings[bindingId] = { image_base64: await fileToBase64(file), media_type: file.type || 'image/png' }
      } else {
        if (submitMode.value === 'async') throw new Error('异步调用请使用路径或 JSON 引用。')
        for (const file of state.files.length ? state.files : [state.file]) fileUploads.push({ bindingId, file })
      }
    }
  }
  validateInvokeInputs(inputs, inputBindings, fileUploads, props.projectId)
  return { inputBindings, fileUploads }
}

function setOutcome(runtimeId: string, state: RuntimeOutcomeState): void {
  outcomesByRuntimeId.value = {
    ...outcomesByRuntimeId.value,
    [runtimeId]: state,
  }
}

const workflowRunStream = useWorkflowResourceStream<WorkflowRun>({
  kind: 'run',
  getSnapshot: getWorkflowRun,
  onSnapshot: (run) => {
    const rid = run.workflow_runtime_id
    if (isTerminalRunState(run.state)) {
      setOutcome(rid, {
        run,
        runningRun: null,
        unknownReceipt: false,
        inputUnlockedAfterUnknown: false,
        capacityMessage: '',
        errorMessage: '',
      })
      emit('run-completed', run)
    } else {
      setOutcome(rid, {
        run: null,
        runningRun: run,
        unknownReceipt: false,
        inputUnlockedAfterUnknown: false,
        capacityMessage: '',
        errorMessage: '',
      })
    }
  },
  isTerminal: (snapshot) => isTerminalRunState(snapshot.state),
})

async function handleInvoke(): Promise<void> {
  const runtime = selectedRuntime.value
  if (!runtime || !canSubmitInvoke.value) return
  const runtimeId = runtime.workflow_runtime_id
  submittingRuntimeId.value = runtimeId
  formValidationError.value = null

  let built: { inputBindings: WorkflowJsonObject; fileUploads: Array<{ bindingId: string; file: File }> }
  try {
    built = await buildInvokePayload()
  } catch (err) {
    submittingRuntimeId.value = null
    formValidationError.value = err instanceof Error ? err.message : '输入参数校验失败'
    return
  }

  const modeAtSubmit = submitMode.value
  const modeRecordAtSubmit = recordMode.value
  const token = nextInvokeToken++
  latestInvokeTokenByRuntimeId.value = {
    ...latestInvokeTokenByRuntimeId.value,
    [runtimeId]: token,
  }
  try {
    const run =
      modeAtSubmit === 'async'
        ? await createWorkflowRun(runtimeId, {
            inputBindings: built.inputBindings,
            executionMetadata: { source: 'web-ui-app-detail' },
          })
        : await invokeWorkflowAppRuntime(runtimeId, {
            inputBindings: built.inputBindings,
            fileUploads: built.fileUploads,
            executionMetadata: { source: 'web-ui-app-detail' },
          })

    // 防止过期回调覆盖更新后的一次调用状态
    if (latestInvokeTokenByRuntimeId.value[runtimeId] !== token) return

    if (!isTerminalRunState(run.state)) {
      setOutcome(runtimeId, {
        run: null,
        runningRun: run,
        unknownReceipt: false,
        inputUnlockedAfterUnknown: false,
        capacityMessage: '',
        errorMessage: '',
      })
      workflowRunStream.start(run.workflow_run_id)
    } else {
      setOutcome(runtimeId, {
        run,
        runningRun: null,
        unknownReceipt: false,
        inputUnlockedAfterUnknown: false,
        capacityMessage: '',
        errorMessage: '',
      })
      emit('run-completed', run)
    }
  } catch (error) {
    if (latestInvokeTokenByRuntimeId.value[runtimeId] !== token) return
    if (isCapacityError(error)) {
      setOutcome(runtimeId, {
        run: null,
        runningRun: null,
        unknownReceipt: false,
        inputUnlockedAfterUnknown: false,
        capacityMessage: '实例容量已满，未自动排队或重试，请稍后手动重试。',
        errorMessage: '',
      })
    } else if (modeAtSubmit === 'sync' && modeRecordAtSubmit === 'none' && isDisconnectOrUnknownReceiptError(error)) {
      setOutcome(runtimeId, {
        run: null,
        runningRun: null,
        unknownReceipt: true,
        inputUnlockedAfterUnknown: false,
        capacityMessage: '',
        errorMessage: '',
      })
    } else {
      setOutcome(runtimeId, {
        run: null,
        runningRun: null,
        unknownReceipt: false,
        inputUnlockedAfterUnknown: false,
        capacityMessage: '',
        errorMessage: getErrorMessage(error),
      })
    }
  } finally {
    if (submittingRuntimeId.value === runtimeId) {
      submittingRuntimeId.value = null
    }
  }
}

async function refreshRunningRun(run: WorkflowRun): Promise<void> {
  fetchingRun.value = true
  try {
    const latest = await getWorkflowRun(run.workflow_run_id)
    if (isTerminalRunState(latest.state)) {
      setOutcome(latest.workflow_runtime_id, {
        run: latest,
        runningRun: null,
        unknownReceipt: false,
        inputUnlockedAfterUnknown: false,
        capacityMessage: '',
        errorMessage: '',
      })
      emit('run-completed', latest)
    } else {
      setOutcome(latest.workflow_runtime_id, {
        run: null,
        runningRun: latest,
        unknownReceipt: false,
        inputUnlockedAfterUnknown: false,
        capacityMessage: '',
        errorMessage: '',
      })
    }
  } catch (err) {
    formValidationError.value = getErrorMessage(err)
  } finally {
    fetchingRun.value = false
  }
}

async function confirmCancelRun(): Promise<void> {
  const run = cancelConfirmRun.value
  if (!run || cancellingRun.value) return
  cancellingRun.value = true
  try {
    const updated = await cancelWorkflowRun(run.workflow_run_id)
    const existing = outcomesByRuntimeId.value[run.workflow_runtime_id]
    // 竞态保护：如果取消返回前终态已到达（如 succeeded），不得用非成功状态覆盖
    if (existing?.run && isTerminalRunState(existing.run.state) && existing.run.workflow_run_id === run.workflow_run_id) {
      cancelConfirmRun.value = null
      return
    }
    setOutcome(updated.workflow_runtime_id, {
      run: isTerminalRunState(updated.state) ? updated : null,
      runningRun: isTerminalRunState(updated.state) ? null : updated,
      unknownReceipt: false,
      inputUnlockedAfterUnknown: false,
      capacityMessage: '',
      errorMessage: '',
    })
    if (isTerminalRunState(updated.state)) emit('run-completed', updated)
    cancelConfirmRun.value = null
  } catch (err) {
    formValidationError.value = getErrorMessage(err)
    cancelConfirmRun.value = null
  } finally {
    cancellingRun.value = false
  }
}

function confirmPrepareNewInvoke(): void {
  const rid = props.selectedRuntimeId
  const cur = outcomesByRuntimeId.value[rid]
  if (cur) {
    setOutcome(rid, {
      ...cur,
      inputUnlockedAfterUnknown: true,
    })
  }
  prepareConfirmOpen.value = false
}

function shortRunId(id: string): string {
  return id.length > 22 ? `${id.slice(0, 12)}…${id.slice(-6)}` : id
}

function formatFileSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`
}

async function copyText(text: string): Promise<void> {
  try {
    await navigator.clipboard.writeText(text)
  } catch {
    // ignore
  }
}

async function copyResultJson(): Promise<void> {
  if (!currentOutcome.value?.run) return
  try {
    await navigator.clipboard.writeText(terminalJsonPreview.value.fullText)
    resultCopyFeedback.value = '已复制'
    window.setTimeout(() => {
      resultCopyFeedback.value = ''
    }, 1600)
  } catch {
    // ignore
  }
}
</script>

<style scoped>
.invoke-panel {
  display: grid;
  gap: 14px;
  min-width: 0;
}

.invoke-context-card {
  background: var(--am-surface);
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-md);
  padding: 12px 16px;
  display: grid;
  gap: 10px;
}

.invoke-context-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px 14px;
}

.invoke-context-row--sub {
  padding-top: 10px;
  border-top: 1px solid var(--am-border);
  justify-content: flex-start;
}

.invoke-context-left,
.invoke-mode-group,
.invoke-context-right {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}

.invoke-label {
  display: inline-flex;
  align-items: center;
  font-size: 13px;
  line-height: 1;
  color: var(--am-text-muted);
}

.invoke-runtime-select {
  display: inline-flex;
  align-items: center;
  width: clamp(150px, 18cqi, 260px);
  min-width: 0;
}

.invoke-runtime-select :deep(.ui-select__button) {
  min-height: 32px;
  height: 32px;
  padding: 0 10px;
  font-size: 13px;
  line-height: 1;
}

.invoke-status-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  line-height: 1;
  font-weight: 500;
}

.invoke-status-pill.is-ok .invoke-dot {
  background: var(--am-action-primary);
}

.invoke-status-pill.is-bad {
  color: #dc2626;
}

.invoke-status-pill.is-bad .invoke-dot {
  background: #dc2626;
}

.invoke-status-pill.is-warn .invoke-dot {
  background: #f59e0b;
}

.invoke-status-pill.is-neutral {
  color: var(--am-text-muted);
}

.invoke-status-pill.is-neutral .invoke-dot {
  background: var(--am-text-muted);
}

.invoke-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
}

.invoke-sep {
  display: inline-flex;
  align-items: center;
  line-height: 1;
  color: var(--am-border);
}

.invoke-muted {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 13px;
  line-height: 1;
  color: var(--am-text-muted);
}

.invoke-muted strong {
  color: var(--am-text-strong);
}

.invoke-link-btn {
  display: inline-flex;
  align-items: center;
  border: none;
  background: transparent;
  padding: 0;
  font-size: 13px;
  line-height: 1;
  font-weight: 500;
  color: var(--am-action-primary);
  cursor: pointer;
}

.invoke-link-btn:hover {
  text-decoration: underline;
}

.invoke-mode-toggle {
  display: inline-flex;
  align-items: center;
  padding: 2px;
  border: 1px solid var(--am-border);
  border-radius: 6px;
  background: var(--am-surface-soft);
}

.invoke-mode-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 56px;
  height: 28px;
  border: none;
  border-radius: 5px;
  padding: 0 12px;
  font-size: 13px;
  font-weight: 500;
  background: transparent;
  color: var(--am-text-muted);
  cursor: pointer;
  transition: background-color 120ms ease, color 120ms ease;
}

.invoke-mode-btn:hover:not(.is-active):not(:disabled) {
  color: var(--am-text);
}

.invoke-mode-btn.is-active {
  background: var(--am-surface);
  color: var(--am-text-strong);
  font-weight: 600;
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.08);
}

.invoke-mode-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.invoke-async-warn {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding: 6px 10px;
  border-radius: var(--am-radius-sm);
  background: rgba(245, 158, 11, 0.12);
  color: #b45309;
  font-size: 12px;
}

.invoke-async-warn__text {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.invoke-async-warn__text strong {
  font-weight: 600;
}

.invoke-record-pill {
  font-size: 12px;
  color: var(--am-text-muted);
}

.invoke-empty-runtime {
  background: var(--am-surface);
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-md);
  padding: 28px;
}

.invoke-grid {
  display: grid;
  grid-template-columns: minmax(0, 0.95fr) minmax(0, 1.05fr);
  gap: 14px;
  align-items: stretch;
}

.invoke-card {
  background: var(--am-surface);
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-md);
  padding: 0 16px 16px;
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 14px;
  min-width: 0;
  align-content: start;
}

.invoke-card:has(.invoke-empty-result) {
  grid-template-rows: auto 1fr;
}

.invoke-empty-result {
  align-content: center;
}

.invoke-card__head {
  display: flex;
  min-height: 48px;
  gap: 10px;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  border-bottom: 1px solid var(--am-border);
}

.invoke-card__head h3 {
  margin: 0;
  font-size: 15px;
  font-weight: 700;
  color: var(--am-text-strong);
}

.invoke-form-body,
.invoke-input-group {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 10px;
}

.invoke-form-body {
  gap: 16px;
}

.invoke-input-group + .invoke-input-group {
  border-top: 1px solid var(--am-border);
  padding-top: 14px;
}

.invoke-empty-sub {
  padding: 20px 12px;
  text-align: center;
  font-size: 13px;
  color: var(--am-text-muted);
}

.invoke-input-label {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  font-size: 13px;
  overflow-wrap: anywhere;
}

.invoke-field-kind,
.invoke-optional {
  font-size: 12px;
  color: var(--am-text-muted);
}

.invoke-field-kind {
  margin-left: auto;
}

.invoke-binding-id {
  padding: 1px 6px;
  border-radius: 4px;
  background: var(--am-surface-soft);
  color: var(--am-text-muted);
  font-family: var(--am-font-mono, ui-monospace, monospace);
  font-size: 11px;
}

.invoke-req {
  font-size: 11px;
  font-weight: 600;
  color: #d97706;
}

.invoke-sources {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.invoke-sources button {
  display: inline-flex;
  gap: 5px;
  align-items: center;
  justify-content: center;
  font-size: 12px;
  min-height: 30px;
  padding: 4px 9px;
  border-radius: var(--am-radius-sm);
  border: 1px solid var(--am-border);
  background: var(--am-surface);
  color: var(--am-text);
  cursor: pointer;
}

.invoke-sources button[aria-pressed="true"],
.invoke-sources button:hover:not(:disabled) {
  color: var(--am-text-strong);
  border-color: var(--am-action-primary);
  background: var(--am-action-soft);
}

.invoke-sources button:disabled {
  opacity: .5;
  cursor: not-allowed;
}

.invoke-image-picker :deep(.file-picker__dropzone) {
  min-height: 68px;
  gap: 10px;
  padding: 10px 12px;
}

.invoke-image-picker.file-picker--has-file :deep(.file-picker__dropzone) {
  grid-template-columns: minmax(0, 1fr) auto;
}

.invoke-image-picker.file-picker--has-file :deep(.file-picker__icon) {
  display: none;
}

.invoke-image-preview {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  gap: 10px;
  align-items: center;
  min-width: 0;
}

.invoke-image-thumb {
  width: 60px;
  height: 44px;
  object-fit: contain;
  border-radius: 4px;
}

.invoke-image-meta {
  display: grid;
  gap: 4px;
  font-size: 12px;
  color: var(--am-text-muted);
}

.invoke-image-meta strong {
  color: var(--am-text-strong);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

@container (max-width: 910px) {
  .invoke-image-picker.file-picker--has-file :deep(.file-picker__dropzone) {
    grid-template-columns: minmax(0, 1fr);
  }
}

.invoke-field-hint {
  margin: 0;
  overflow-wrap: anywhere;
  line-height: 1.5;
  font-size: 12px;
  color: var(--am-text-muted);
}

.invoke-path,
.invoke-text-area,
.invoke-code-area {
  min-width: 0;
  width: 100%;
  box-sizing: border-box;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-sm);
  padding: 9px 11px;
  background: var(--am-input);
  color: var(--am-text-strong);
  font-size: 12px;
  resize: vertical;
}

.invoke-code-area {
  font-family: var(--am-font-mono, ui-monospace, monospace);
}

.invoke-code-area--tall {
  min-height: 220px;
}

.invoke-json-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
}

.invoke-actions {
  display: grid;
  gap: 8px;
  overflow-wrap: anywhere;
}

.invoke-form-footer {
  display: flex;
  align-items: center;
  gap: 10px;
  justify-content: flex-end;
  padding-top: 14px;
  border-top: 1px solid var(--am-border);
}

.invoke-form-footer [data-invoke-reset-btn] {
  order: -1;
}

.invoke-panel,
.invoke-context-card,
.invoke-done-state {
  grid-template-columns: minmax(0, 1fr);
}

.invoke-context-left, .invoke-context-right, .invoke-runtime-select,
.invoke-meta-side dd, .invoke-mono-copy, .invoke-result-json {
  min-width: 0;
  max-width: 100%;
  overflow-wrap: anywhere;
}

.invoke-runtime-select :deep(.ui-select) {
  width: 100%;
  min-width: 0;
}

.invoke-card__head small {
  margin-left: 6px;
  color: var(--am-text-muted);
  font-size: 12px;
  font-weight: 400;
}

.invoke-input-card {
  max-height: max(440px, calc(100dvh - 240px));
  grid-template-rows: auto minmax(0, 1fr) auto;
}

.invoke-input-card .invoke-form-body {
  align-content: start;
  overflow-y: auto;
  padding: 2px 5px 2px 2px;
  margin: -2px -5px -2px -2px;
}

@container (max-width: 945px) {
  .invoke-mode-group { order: 1; width: 100%; }
  .invoke-input-card { max-height: max(390px, calc(100dvh - 284px)); }
  .invoke-form-body { gap: 10px; }
  .invoke-input-group { gap: 7px; }
  .invoke-input-group + .invoke-input-group { padding-top: 10px; }
}

.invoke-panel {
  container-type: inline-size;
}

@container (max-width: 720px) {
  .invoke-grid { grid-template-columns: minmax(0, 1fr); }
  .invoke-input-card { max-height: none; }
  .invoke-unknown-actions { flex-wrap: wrap; }
  .invoke-record-pill { margin-left: 0; }
}

@container (max-width: 420px) {
  .invoke-sep { display: none; }
  .invoke-sources button { flex: 1; padding: 4px; white-space: nowrap; }
  .invoke-sources button :deep(svg) { display: none; }
  .invoke-card__head { padding-top: 10px; }
}

.invoke-result-badge {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 3px 10px;
  border-radius: 999px;
  font-size: 12px;
  font-weight: 600;
}

.invoke-result-badge.is-ok {
  background: var(--am-row-selected);
  color: var(--am-action-primary);
}

.invoke-result-badge.is-bad {
  background: rgba(220, 38, 38, 0.12);
  color: #dc2626;
}

.invoke-result-badge.is-warn {
  background: rgba(245, 158, 11, 0.12);
  color: #d97706;
}

.invoke-result-badge.is-neutral {
  background: var(--am-surface-soft);
  color: var(--am-text-muted);
}

.invoke-empty-result,
.invoke-unknown-state {
  padding: 48px 18px;
  text-align: center;
  display: grid;
  justify-items: center;
  gap: 8px;
}

.invoke-empty-icon {
  color: var(--am-text-muted);
  opacity: 0.45;
}

.invoke-empty-result strong,
.invoke-unknown-state h4 {
  margin: 0;
  font-size: 15px;
  color: var(--am-text-strong);
}

.invoke-empty-result p,
.invoke-unknown-state p {
  margin: 0;
  font-size: 13px;
  color: var(--am-text-muted);
  line-height: 1.5;
}

.invoke-unknown-icon {
  color: #d97706;
}

.invoke-unknown-actions {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-top: 8px;
}

.invoke-running-state {
  display: grid;
  gap: 16px;
  padding: 12px 0;
}

.invoke-running-spinner-row {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 10px;
  padding: 18px;
  font-size: 15px;
}

.invoke-spinner {
  width: 22px;
  height: 22px;
  border-radius: 50%;
  border: 2.5px solid var(--am-border);
  border-top-color: var(--am-action-primary);
  animation: invoke-spin 0.9s linear infinite;
}

@keyframes invoke-spin {
  to {
    transform: rotate(360deg);
  }
}

.invoke-kv {
  margin: 0;
  display: grid;
  gap: 4px;
}

.invoke-kv > div {
  display: grid;
  grid-template-columns: 84px minmax(0, 1fr);
  gap: 10px;
  font-size: 13px;
  padding: 4px 0;
}

.invoke-kv dt {
  color: var(--am-text-muted);
}

.invoke-kv dd {
  margin: 0;
  color: var(--am-text-strong);
}

.invoke-mono-copy {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-family: var(--am-font-mono, ui-monospace, monospace);
  font-size: 12px;
}

.invoke-copy-mini {
  border: none;
  background: transparent;
  padding: 2px;
  color: var(--am-text-muted);
  cursor: pointer;
}

.invoke-running-actions,
.invoke-result-footer {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  padding-top: 6px;
  border-top: 1px solid var(--am-border);
}

.invoke-notice-box {
  padding: 14px 16px;
  border-radius: var(--am-radius-sm);
  display: grid;
  gap: 4px;
  font-size: 13px;
}

.invoke-notice-box.is-warn {
  background: rgba(245, 158, 11, 0.12);
  color: #b45309;
}

.invoke-notice-box.is-bad {
  background: rgba(220, 38, 38, 0.08);
  color: #dc2626;
}

.invoke-notice-box p {
  margin: 0;
}

.invoke-done-state {
  display: grid;
  gap: 12px;
}

.invoke-result-split {
  display: grid;
  grid-template-columns: minmax(0, 1.4fr) minmax(160px, 1fr);
  gap: 12px;
  align-items: start;
}

@media (max-width: 1200px) {
  .invoke-result-split {
    grid-template-columns: minmax(0, 1fr);
  }
}

.invoke-meta-side {
  margin: 0;
  display: grid;
  gap: 8px;
  font-size: 12px;
}

.invoke-meta-side dt {
  color: var(--am-text-muted);
  margin-bottom: 2px;
}

.invoke-meta-side dd {
  margin: 0;
  color: var(--am-text-strong);
}

.invoke-err-detail {
  padding: 12px;
  border-radius: var(--am-radius-sm);
  background: rgba(220, 38, 38, 0.06);
  color: #dc2626;
  font-size: 12px;
}

.invoke-err-detail p {
  margin: 4px 0 0;
}

.invoke-truncate-hint {
  margin: 0 0 6px;
  font-size: 12px;
  color: #d97706;
}

.invoke-json-pre {
  margin: 0;
  padding: 10px 12px;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-sm);
  background: var(--am-surface-soft);
  font-family: var(--am-font-mono, ui-monospace, monospace);
  font-size: 12px;
  max-height: 300px;
  overflow: auto;
}

.invoke-confirm-box {
  display: grid;
  gap: 10px;
}

.invoke-confirm-target {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 9px 12px;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-sm);
  background: var(--am-surface-soft);
  font-size: 13px;
}

.invoke-confirm-warn {
  margin: 0;
  font-size: 13px;
  color: var(--am-text-strong);
}

.invoke-confirm-note {
  margin: 0;
  font-size: 12px;
  color: var(--am-text-muted);
}
</style>
