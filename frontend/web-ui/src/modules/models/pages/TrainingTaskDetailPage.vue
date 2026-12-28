<template>
  <section class="page-stack training-detail model-workspace">
    <PageHeader :title="detailTitle">
      <template #heading>
        <ButtonLink class="training-detail-back" variant="ghost" :to="modelTaskListLocation('training', taskType || undefined, route.query)">
          <ArrowLeft :size="16" />{{ t('trainingDetail.actions.backToModels') }}
        </ButtonLink>
        <div class="training-detail-title">
          <h1>{{ detailTitle }}</h1>
          <StatusBadge v-if="cancellingTraining" tone="warning" role="status">{{ zh ? '正在取消' : 'Cancelling' }}</StatusBadge>
          <StatusBadge v-else-if="task?.state === 'running' || task?.state === 'succeeded'" tone="success" with-dot>
            {{ t(task.state === 'running' ? 'tasks.status.running' : 'tasks.status.succeeded') }}
          </StatusBadge>
          <TaskStateBadge v-else-if="task" :state="task.state" />
        </div>
      </template>
      <template #actions>
        <ButtonLink
          v-if="task"
          size="sm"
          :to="`/tasks/${task.task_id}`"
        >
          <Activity :size="15" />
          {{ t('trainingDetail.actions.taskStatus') }}
        </ButtonLink>
        <Button
          v-if="task && canDeleteTask"
          size="sm"
          variant="danger"
          :disabled="loading || actionRunning !== null || cancellingTraining"
          :loading="actionRunning === 'delete'"
          @click="openDeleteDialog"
        >
          <Trash2 :size="15" />
          {{ t('trainingDetail.actions.delete') }}
        </Button>
        <Button v-if="task || !loading" size="sm" variant="secondary" :disabled="loading" :loading="loading" @click="refreshPage">
          <RefreshCw :size="15" />
          {{ t('common.refresh') }}
        </Button>
        <Button v-if="!recalibrating && (cancelledTraining || failedTraining)" size="sm" type="button" :disabled="loading || actionRunning !== null" @click="checkResume">
          <FileCheck :size="15" />
          {{ zh ? '检查恢复条件' : 'Check recovery conditions' }}
        </Button>
        <Button v-if="task?.state === 'succeeded' && task.model_version_id && !primaryVersionDeleted" size="sm" variant="primary" :loading="linkedModelLoading" @click="openLinkedModel">
          <Box :size="15" />{{ zh ? '查看模型版本' : 'View model version' }}
        </Button>
        <RecalibrateModel v-if="evaluationLocation && taskType === 'anomaly' && task?.model_version_id && task.task_id === taskId"
          :key="task.task_id" :project-id="task.project_id" :version-id="task.model_version_id" :dataset-id="task.dataset_version_id"
          :principal="sessionStore.currentUser?.principal_id" :label="detailTitle" />
        <ButtonLink v-if="evaluationLocation" size="sm" :to="evaluationLocation"><Play :size="15" />{{ zh ? '创建评估' : 'Create evaluation' }}</ButtonLink>
        <ButtonLink v-if="trainingCopyLocation" size="sm" :variant="task?.state === 'succeeded' ? 'secondary' : 'primary'" :to="trainingCopyLocation">
          <Play :size="15" />
          {{ failedTraining ? (zh ? '调整参数重新训练' : 'Adjust parameters and retrain') : (zh ? '按此配置新建训练' : 'Create training with this configuration') }}
        </ButtonLink>
        <Button v-if="visibleControlActions.includes('terminate')" size="sm" class="training-terminate" variant="secondary"
          :disabled="loading || actionRunning !== null || cancellingTraining" :loading="actionRunning === 'terminate'" @click="runAction('terminate')">
          <CircleStop :size="15" aria-hidden="true" />{{ recalibrating ? (zh ? '取消标定' : 'Cancel calibration') : (zh ? '取消训练' : 'Cancel training') }}
        </Button>
      </template>
    </PageHeader>
    <PageLoading v-if="!task && loading" />

    <InlineError :message="errorMessage" />
    <InlineError :message="linkedModelError" />
    <InlineMessage v-if="outputVersionDeleted" tone="info" :message="zh
      ? '输出模型版本已删除。训练记录和任务目录中的文件继续保留。'
      : 'The output model version was deleted. Training history and task-owned files are retained.'" />

    <template v-if="task && cancelledTraining">
      <dl v-if="cancelledContext.length" class="training-cancelled-context">
        <div v-for="field in cancelledContext" :key="field.label">
          <dt>{{ field.label }}</dt><dd>{{ field.value }}</dd>
        </div>
      </dl>
      <p v-if="!outputVersionDeleted" class="training-cancelled-note" role="status">
        <CircleAlert :size="18" aria-hidden="true" />
        {{ task.model_version_id || task.latest_checkpoint_model_version_id
          ? (zh ? '训练已取消。已登记的模型版本可在模型目录中查看。' : 'Training was cancelled. The registered version is available in the model catalog.')
          : (zh ? '训练已取消，未登记新的模型版本。' : 'Training was cancelled before a model version was registered.') }}
      </p>
      <InlineError v-if="task.error_message" :message="task.error_message" />
      <section class="resource-section training-cancelled-progress" :aria-label="t('trainingDetail.progressTitle')">
        <div class="training-cancelled-progress__status">
          <div class="training-cancelled-progress__counts">
            <strong>{{ terminationProgress }}</strong>
            <span v-if="stoppedAtEpoch">{{ stoppedAtEpoch }}</span>
          </div>
          <TaskProgress class="training-progress--cancelled" :percent="progressPercent" compact
            :aria-label="t('trainingDetail.progressTitle')" />
        </div>
        <dl v-if="task.started_at || task.finished_at" class="training-stop-times">
          <div v-if="task.started_at"><dt>{{ zh ? '开始时间' : 'Started at' }}</dt><dd>{{ formatSystemDateTime(task.started_at) }}</dd></div>
          <div v-if="task.finished_at"><dt>{{ zh ? '结束时间' : 'Finished at' }}</dt><dd>{{ formatSystemDateTime(task.finished_at) }}</dd></div>
          <div v-if="cancelledDuration"><dt>{{ zh ? '运行时长' : 'Duration' }}</dt><dd>{{ cancelledDuration }}</dd></div>
        </dl>
      </section>
      <TrainingMetricsCharts v-if="taskType" compact
        :task-type="taskType" :train-history="trainMetricHistory" :validation-history="validationMetricHistory"
        :learning-rate-history="learningRateHistory" :runtime-history="runtimeHistory" :runtime-empty-text="runtimeHistoryEmptyText" />
      <div v-if="taskType === 'detection' && canRegisterCheckpoint" class="table-actions">
        <Button size="sm" :disabled="loading || actionRunning !== null" :loading="actionRunning === 'register-model-version'" @click="registerCheckpoint">
          <UploadCloud :size="14" />{{ t('trainingDetail.actions.registerModelVersion') }}
        </Button>
      </div>
    </template>

    <template v-if="task && !cancelledTraining">
      <dl v-if="trainingContext.length" class="training-cancelled-context">
        <div v-for="field in trainingContext" :key="field.label">
          <dt>{{ field.label }}</dt><dd>{{ field.value }}</dd>
        </div>
      </dl>
      <div v-if="failedTraining" class="training-failed-note" role="alert">
        <CircleAlert :size="20" aria-hidden="true" />
        <div>
          <strong>{{ task.error_message || (task.state === 'timed_out' ? (zh ? '训练超时。' : 'Training timed out.') : (zh ? '训练失败，暂无错误说明。' : 'Training failed. No error details were recorded.')) }}</strong>
          <p v-if="savedCheckpointFile">{{ zh ? '最新检查点' : 'Latest checkpoint' }} · {{ resumeCheckpointName }}<template v-if="latestCheckpointEpoch"> · {{ zh ? `第 ${latestCheckpointEpoch} 轮` : `Epoch ${latestCheckpointEpoch}` }}</template></p>
        </div>
      </div>
      <section v-if="queuedTraining" class="resource-section training-queue" :aria-label="t('trainingDetail.progressTitle')">
        <Clock3 :size="20" aria-hidden="true" />
        <div role="status">
          <strong>{{ queueTitle }}</strong>
          <p>{{ queueDescription }}</p>
        </div>
        <time v-if="task.created_at" :datetime="task.created_at">{{ zh ? '提交于' : 'Submitted' }} {{ formatSystemDateTime(task.created_at, 'minutes') }}</time>
      </section>
      <section v-else class="resource-section training-overview-progress"
        :class="{ 'training-overview-progress--running': task.state === 'running' }"
        :aria-label="t('trainingDetail.progressTitle')">
        <dl class="training-progress-facts">
          <div v-if="showAnomalyStage"><dt>{{ zh ? '阶段' : 'Stage' }}</dt><dd>{{ anomalyStage }}</dd></div>
          <div v-else><dt>{{ zh ? '已完成' : 'Completed' }}</dt><dd><strong :class="{ 'is-failed': failedTraining }">{{ completedTrainingEpoch ?? (task.state === 'running' || failedTraining ? 0 : '—') }}</strong><template v-if="totalTrainingEpochs"> / {{ totalTrainingEpochs }}</template> {{ zh ? '轮' : 'epochs' }}</dd></div>
          <div v-if="activeEpoch"><dt>{{ epochLabel }}</dt><dd>{{ activeEpoch }}</dd></div>
          <div v-if="batchText"><dt>{{ zh ? '当前批次' : 'Current batch' }}</dt><dd>{{ batchText }}</dd></div>
          <div v-if="failedTraining && task.started_at"><dt>{{ zh ? '开始时间' : 'Started at' }}</dt><dd>{{ formatSystemDateTime(task.started_at) }}</dd></div>
          <div v-if="cancelledDuration"><dt>{{ zh ? (task.state === 'succeeded' ? '总用时' : '运行时长') : (task.state === 'succeeded' ? 'Total duration' : 'Duration') }}</dt><dd>{{ cancelledDuration }}</dd></div>
          <div v-if="task.finished_at"><dt>{{ task.state === 'succeeded' ? (zh ? '完成时间' : 'Completed at') : (zh ? '结束时间' : 'Finished at') }}</dt><dd>{{ formatSystemDateTime(task.finished_at) }}</dd></div>
        </dl>
        <TaskProgress :percent="progressPercent" compact :failed="failedTraining"
          :indeterminate="task.state === 'running'" :aria-label="t('trainingDetail.progressTitle')"
          :value-text="task.state === 'running' && progressPercent === null ? (zh ? '准备中' : 'Preparing') : undefined" />
        <dl v-if="task.state === 'running' && !showAnomalyStage" class="training-progress-eta">
          <dt>{{ trainingRoundsFinished ? (zh ? '阶段' : 'Stage') : (zh ? '预计剩余' : 'Estimated remaining') }}</dt>
          <dd>{{ estimatedDuration }}</dd>
        </dl>
      </section>
      <dl v-if="anomalyFacts.length" class="training-cancelled-context" data-anomaly-training-summary>
        <div v-for="field in anomalyFacts" :key="field.label">
          <dt>{{ field.label }}</dt><dd>{{ field.value }}</dd>
        </div>
      </dl>
      <InlineMessage v-for="warning in anomalyWarnings" :key="warning" tone="warning" :message="warning" />
      <TrainingMetricsCharts v-if="taskType && !queuedTraining && (taskType !== 'anomaly' || completedTrainHistory.length || completedValidationHistory.length)" compact :task-type="taskType" :train-history="completedTrainHistory"
        :validation-history="completedValidationHistory" :learning-rate-history="learningRateHistory" :runtime-history="runtimeHistory"
        :metrics-empty-text="task.state === 'running' ? (zh ? '等待本轮指标' : 'Waiting for epoch metrics') : undefined"
        :runtime-empty-text="runtimeHistoryEmptyText" :best-epoch="bestMetricEpoch" :primary-metric="chartMetric" />
    </template>

    <section v-if="task" class="resource-section training-output-section">
      <TabList :model-value="cancelledOutputTab" :tabs="cancelledOutputTabs" :label="t('trainingDetail.outputsTitle')" @update:model-value="selectOutputTab" />
      <InlineError :message="outputDownloadError" />
      <div v-if="cancelledTraining && cancelledOutputTab === 'events'" role="tabpanel" :aria-label="zh ? '运行日志' : 'Run log'">
        <ol v-if="task.events.length" class="training-run-log">
          <li v-for="event in task.events" :key="event.event_id">
            <time :datetime="event.created_at">{{ formatSystemDateTime(event.created_at) }}</time>
            <span>{{ event.message || event.event_type }}</span>
          </li>
        </ol>
        <EmptyState v-else :title="zh ? '暂无运行记录' : 'No run events recorded'" />
      </div>
      <div v-else-if="cancelledOutputTab === 'parameters'" role="tabpanel" :aria-label="zh ? '参数' : 'Parameters'">
        <pre class="json-view training-saved-parameters">{{ JSON.stringify(task.task_spec, null, 2) }}</pre>
      </div>
      <EmptyState v-else-if="outputFiles.length === 0" :title="t('trainingDetail.emptyOutputsTitle')"
        :description="queuedTraining ? (zh ? '训练开始后，生成的文件会显示在这里。' : 'Generated files will appear here after training starts.') : t('trainingDetail.emptyOutputsDescription')" />
      <div v-else class="training-output-layout">
        <div class="resource-table">
          <table>
            <colgroup><col style="width:24%"><col style="width:10%"><col style="width:10%"><col style="width:12%"><col style="width:8%"><col style="width:19%"><col style="width:17%"></colgroup>
            <thead>
              <tr>
                <th>{{ t('trainingDetail.columns.file') }}</th>
                <th>{{ zh ? '类型' : 'Type' }}</th>
                <th>{{ t('trainingDetail.columns.size') }}</th>
                <th>{{ zh ? '说明' : 'Description' }}</th>
                <th>{{ zh ? '轮次' : 'Epoch' }}</th>
                <th>{{ t('trainingDetail.columns.updatedAt') }}</th>
                <th>{{ t('trainingDetail.outputActions') }}</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="file in outputFiles"
                :key="file.file_name"
                :class="{ 'is-selected': file.file_name === selectedOutputFileName }"
              >
                <td>
                  <span class="training-output-file">
                    <Box v-if="file.file_kind === 'checkpoint'" :size="15" aria-hidden="true" />
                    <FileText v-else :size="15" aria-hidden="true" />
                    <strong>{{ file.object_key?.split('/').pop() || file.file_name }}</strong>
                  </span>
                </td>
                <td>{{ file.file_kind === 'checkpoint' ? (zh ? '权重' : 'Weights') : file.file_kind === 'text' ? (zh ? '文本' : 'Text') : 'JSON' }}</td>
                <td>{{ formatOutputSize(file.size_bytes) }}</td>
                <td>{{ outputFileDescriptions[file.file_name] || '—' }}</td>
                <td>{{ outputFileEpoch(file) ?? '—' }}</td>
                <td>{{ file.updated_at ? formatSystemDateTime(file.updated_at) : '—' }}</td>
                <td><div class="training-output-actions">
                  <Button v-if="file.file_kind !== 'checkpoint'" size="sm" variant="ghost" class="ui-button--row-view" :disabled="loading" @click="selectOutputFile(file.file_name)">{{ zh ? '查看' : 'View' }}</Button>
                  <Button size="sm" variant="ghost" :disabled="loading || !!outputDownloading" :loading="outputDownloading === file.file_name" @click.stop="downloadOutput(file)">{{ t('trainingDetail.actions.download') }}</Button>
                </div></td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </section>

    <details v-if="task && !cancelledTraining" class="resource-section training-more" @toggle="detailedChartsOpen = ($event.target as HTMLDetailsElement).open">
      <summary>
        <span>{{ zh ? '任务状态与详细指标' : 'Status and detailed metrics' }}</span>
        <ChevronRight :size="16" aria-hidden="true" />
      </summary>
      <div class="training-more__body">
        <section class="training-detail-group" aria-labelledby="training-diagnostics-title">
          <h2 id="training-diagnostics-title">{{ zh ? '训练状态' : 'Training status' }}</h2>
          <dl class="training-detail-facts">
            <div>
              <dt>{{ zh ? '状态' : 'Status' }}</dt>
              <dd><TaskStateBadge :state="progressStage !== '-' ? progressStage : task.state" /></dd>
            </div>
            <div v-if="progressEpochText !== '-'">
              <dt>{{ zh ? '轮次' : 'Epoch' }}</dt>
              <dd>{{ progressEpochText }}</dd>
            </div>
            <div v-if="outputVersionName || outputVersionDeleted || outputVersionRegistered">
              <dt>{{ zh ? '模型版本' : 'Model version' }}</dt>
              <dd>{{ outputVersionName || (outputVersionDeleted ? (zh ? '已删除' : 'Deleted') : (zh ? '已登记' : 'Registered')) }}</dd>
            </div>
            <div v-if="task.control_status.pending_action">
              <dt>{{ t('trainingDetail.fields.controlStatus') }}</dt>
              <dd>{{ t(`trainingDetail.actions.${task.control_status.pending_action}`) }} · {{ zh ? '待执行' : 'Pending' }}</dd>
            </div>
            <div v-if="currentMetricText !== '-'">
              <dt>{{ t('trainingDetail.fields.currentMetric') }}</dt>
              <dd>{{ currentMetricText }}</dd>
            </div>
            <div v-if="bestMetricText !== '-'">
              <dt>{{ t('trainingDetail.fields.bestMetric') }}</dt>
              <dd>{{ bestMetricText }}</dd>
            </div>
          </dl>
          <div v-if="detailControlActions.length || taskType === 'detection'" class="table-actions table-actions--wrap">
            <Button
              v-for="action in detailControlActions"
              :key="action"
              size="sm"
              variant="secondary"
              :disabled="loading || actionRunning !== null || cancellingTraining"
              :loading="actionRunning === action"
              @click="runAction(action)"
            >
              <component :is="actionIcon(action)" :size="14" />
              {{ t(`trainingDetail.actions.${action}`) }}
            </Button>
            <Button
              v-if="taskType === 'detection'"
              size="sm"
              variant="secondary"
              :disabled="loading || !canRegisterCheckpoint || actionRunning !== null"
              :loading="actionRunning === 'register-model-version'"
              @click="registerCheckpoint"
            >
              <UploadCloud :size="14" />
              {{ t('trainingDetail.actions.registerModelVersion') }}
            </Button>
          </div>
        </section>
        <section
          v-if="[actualOptimizerText, learningRateText, initialLearningRateText, finalLearningRateText].some(value => value !== '-')"
          class="training-detail-group" aria-labelledby="training-optimizer-title"
        >
          <h2 id="training-optimizer-title">{{ zh ? '优化器与学习率' : 'Optimizer and learning rate' }}</h2>
          <dl class="training-detail-facts">
            <div v-if="actualOptimizerText !== '-'">
              <dt>{{ t('trainingDetail.fields.optimizer') }}</dt>
              <dd>{{ actualOptimizerText }}</dd>
            </div>
            <div v-if="initialLearningRateText !== '-'">
              <dt>{{ t('trainingDetail.fields.initialLearningRate') }}</dt>
              <dd>{{ initialLearningRateText }}</dd>
            </div>
            <div v-if="finalLearningRateText !== '-'">
              <dt>{{ t('trainingDetail.fields.finalLearningRate') }}</dt>
              <dd>{{ finalLearningRateText }}</dd>
            </div>
            <div v-else-if="learningRateText !== '-'">
              <dt>{{ t('trainingDetail.fields.learningRate') }}</dt>
              <dd>{{ learningRateText }}</dd>
            </div>
          </dl>
        </section>
        <section class="training-detail-group" aria-labelledby="training-metrics-title">
          <h2 id="training-metrics-title">{{ zh ? '轮次指标' : 'Epoch metrics' }}</h2>
          <div class="training-metric-panels">
            <article class="training-metric-panel">
              <div>
                <h3>{{ t('trainingDetail.completedEpochMetricsTitle') }}</h3>
                <p class="training-metric-hint">{{ t('trainingDetail.completedEpochMetricsHint') }}</p>
                <p v-if="showsYoloSpatialLossHint" class="training-metric-hint">
                  {{ t('trainingDetail.yoloLossComponentsHint') }}
                </p>
              </div>
              <dl v-if="trainMetricEntries.length > 0" class="training-metric-list">
                <template v-for="metric in trainMetricEntries" :key="metric.name">
                  <dt>{{ metric.name }}</dt>
                  <dd>{{ metric.value }}</dd>
                </template>
              </dl>
              <span v-else class="training-muted-value">{{ zh ? '暂无轮次指标' : 'No epoch metrics yet' }}</span>
            </article>
            <article class="training-metric-panel">
              <h3>{{ t('trainingDetail.validationMetricsTitle') }}</h3>
              <dl v-if="validationMetricEntries.length > 0" class="training-metric-list">
                <template v-for="metric in validationMetricEntries" :key="metric.name">
                  <dt>{{ trainingMetricLabel(metric.name) }}</dt>
                  <dd>{{ metric.value }}</dd>
                </template>
              </dl>
              <span v-else class="training-muted-value">{{ zh ? '暂无验证指标' : 'No validation metrics yet' }}</span>
            </article>
            <article v-if="batchMetricEntries.length > 0" class="training-metric-panel">
              <div>
                <h3>{{ t('trainingDetail.currentBatchMetricsTitle') }}</h3>
                <p class="training-metric-hint">{{ t('trainingDetail.currentBatchMetricsHint') }}</p>
              </div>
              <dl class="training-metric-list">
                <template v-for="metric in batchMetricEntries" :key="metric.name">
                  <dt>{{ metric.name }}</dt>
                  <dd>{{ metric.value }}</dd>
                </template>
              </dl>
            </article>
          </div>
        </section>
        <section class="training-detail-group" aria-labelledby="training-runtime-title">
          <div class="training-chart-heading">
            <h2 id="training-runtime-title">{{ zh ? '学习率与运行监控' : 'Learning rate and runtime monitoring' }}</h2>
            <StatusBadge :tone="trainingStreamConnected ? 'success' : 'neutral'">
              {{ trainingStreamConnected ? t('trainingDetail.charts.live') : (zh ? '已记录' : 'Recorded') }}
            </StatusBadge>
          </div>
          <article v-if="runtimeMetricEntries.length > 0" class="training-metric-panel">
            <div>
              <h3>{{ t('trainingDetail.runtimeMetricsTitle') }}</h3>
              <p class="training-metric-hint">{{ t('trainingDetail.runtimeMetricsHint') }}</p>
            </div>
            <dl class="training-metric-list">
              <template v-for="metric in runtimeMetricEntries" :key="metric.name">
                <dt>{{ metric.name }}</dt>
                <dd>{{ metric.value }}</dd>
              </template>
            </dl>
          </article>
          <p v-if="runtimeHistory.length === 0" class="training-metric-hint">{{ runtimeHistoryEmptyText }}</p>
          <TrainingMetricsCharts
            v-if="taskType && detailedChartsOpen && (runtimeHistory.length || learningRateHistory.length)"
            diagnostics-only
            :task-type="taskType"
            :train-history="trainMetricHistory"
            :validation-history="validationMetricHistory"
            :learning-rate-history="learningRateHistory"
            :runtime-history="runtimeHistory"
            :runtime-empty-text="runtimeHistoryEmptyText"
          />
        </section>
      </div>
    </details>

    <TrainingRunLog v-if="task && !cancelledTraining" :open="runLogOpen" :task-id="task.task_id" :task-name="task.display_name"
      :events="task.events" :live="taskEvents.streamState.value?.connected === true" :zh="zh" @close="runLogOpen = false" />

    <TrainingOutputPreview
      :file="previewOutputFile" :detail="selectedOutputFile"
      :size-label="formatOutputSize(previewOutputFile?.size_bytes)"
      :epoch="previewOutputFile ? outputFileEpoch(previewOutputFile) : null"
      :loading="outputPreviewLoading" :error="outputPreviewError"
      :downloading="!!outputDownloading" :download-error="outputDownloadError"
      @close="closeOutputPreview" @retry="previewOutputFile && selectOutputFile(previewOutputFile.file_name)" @download="downloadOutput"
    />

    <SideDrawer
      :open="resumeDialogOpen"
      size="compact"
      :title="locale.startsWith('zh') ? '恢复训练检查' : 'Review training recovery'"
      :close-label="zh ? '关闭' : 'Close'"
      :busy="actionRunning === 'resume'"
      @close="closeResumeDialog"
    >
      <div class="training-resume">
        <p v-if="resumeChecking" role="status">{{ zh ? '正在检查原数据集和检查点…' : 'Checking the original dataset and checkpoint…' }}</p>
        <div v-else-if="resumeError" class="training-resume__warning" role="alert">
          <CircleAlert :size="18" aria-hidden="true" />
          <div><strong>{{ zh ? '无法恢复原训练状态' : 'Training cannot be resumed' }}</strong><p>{{ resumeError }}</p></div>
        </div>
        <h3>{{ task?.display_name || taskId }}</h3>
        <dl class="training-resume-summary">
          <dt>{{ zh ? '训练进度' : 'Training progress' }}</dt><dd>{{ terminationProgress }}</dd>
          <dt>{{ zh ? '检查点' : 'Checkpoint' }}</dt><dd>{{ resumeCheckpointName }}</dd>
          <dt>{{ zh ? '数据集导出' : 'Dataset export' }}</dt><dd>{{ resumePreview?.dataset_export_id || task?.dataset_export_id || '—' }}</dd>
        </dl>
        <div class="resource-table training-resume__checks">
          <table>
            <thead><tr><th scope="col">{{ zh ? '检查项' : 'Check' }}</th><th scope="col">{{ zh ? '状态' : 'Status' }}</th></tr></thead>
            <tbody><tr v-for="row in resumeRows" :key="row.key"><th scope="row">{{ row.label }}</th><td :class="{ 'training-resume__unavailable': row.key === resumeBlockedAt && row.key !== 'task' }">{{ row.status }}</td></tr></tbody>
          </table>
        </div>
        <p v-if="!cancelledTraining">{{ zh ? 'Worker 在恢复时验证检查点中的优化器、调度器与轮次状态。' : 'The worker verifies optimizer, scheduler and epoch state when resuming.' }}</p>
      </div>
      <template #footer>
        <div class="training-resume__actions">
          <Button type="button" :disabled="actionRunning === 'resume'" @click="closeResumeDialog">{{ zh ? '关闭' : 'Close' }}</Button>
          <Button v-if="resumeError && !cancelledTraining" type="button" @click="checkResume">{{ zh ? '重新检查' : 'Check again' }}</Button>
          <Button v-if="!cancelledTraining" type="button" variant="primary" :loading="actionRunning === 'resume'"
            :disabled="!resumePreview || !!resumeError || !task?.available_actions.includes('resume') || actionRunning === 'resume'" @click="runAction('resume', true)"
          >{{ zh ? '恢复训练' : 'Resume training' }}</Button>
        </div>
      </template>
    </SideDrawer>

    <ConfirmDialog
      v-if="terminateDialogOpen"
      :title="zh ? '取消训练？' : 'Cancel training?'"
      :message="zh ? '将请求停止当前训练。已写入的检查点和日志会保留；取消本身不会登记新的模型版本。' : 'This requests a stop. Saved checkpoints and logs are kept. Cancelling does not register a new model version.'"
      :details="task?.state === 'running' ? (zh ? '确认后显示正在取消，执行器确认停止后显示已取消。' : 'The task first shows Cancelling, then Cancelled once the worker stops.') : undefined"
      :confirm-label="zh ? '取消训练' : 'Cancel training'"
      :cancel-label="zh ? '继续训练' : 'Keep training'"
      :busy="actionRunning === 'terminate'"
      :confirm-disabled="cancellingTraining || !task?.available_actions.includes('terminate')"
      @cancel="closeTerminateDialog"
      @confirm="runAction('terminate', true)"
    >
      <template #title-icon><CircleAlert class="training-stop-icon" :size="23" /></template>
      <dl class="training-stop-summary">
        <div><dt>{{ zh ? '任务' : 'Task' }}</dt><dd>{{ task?.display_name || taskId }}</dd></div>
        <div><dt>{{ zh ? '进度' : 'Progress' }}</dt><dd>{{ terminationProgress }}</dd></div>
      </dl>
      <InlineError v-if="terminateError" :message="terminateError" />
    </ConfirmDialog>

    <ConfirmDialog
      v-if="deleteDialogOpen"
      :title="t('trainingDetail.deleteDialog.title')"
      :message="t('common.confirmDelete')"
      :details="t('trainingDetail.messages.confirmDelete')"
      :confirm-label="t('trainingDetail.actions.delete')"
      :cancel-label="t('common.cancel')"
      :busy="actionRunning === 'delete'"
      :confirm-disabled="loading || !canDeleteTask"
      confirm-variant="danger"
      @cancel="deleteDialogOpen = false"
      @confirm="deleteCurrentTask"
    />
  </section>
</template>

<script setup lang='ts'>
import { useTaskProject } from '../composables/useTaskProject'
import { formatAnomalyThreshold } from '@/shared/formatters/anomaly'
import PageLoading from '@/shared/ui/feedback/PageLoading.vue'
import { useCatalogVersionLabel } from '../composables/useCatalogVersionLabel'
import { formatLearningRate, formatModelNumber, formatTrainingMetric } from '../model-number-format'
import { estimateTrainingRemainingSeconds, readCompletedTrainingEpoch } from '../training-remaining-time'
import { computed, defineAsyncComponent, onBeforeUnmount, ref, watch } from 'vue'
import { Activity, ArrowLeft, Box, ChevronRight, CircleAlert, CircleStop, Clock3, FileCheck, FileText, Pause, Play, RefreshCw, Save, Square, Trash2, UploadCloud } from '@lucide/vue'
import { useRoute, useRouter } from 'vue-router'
import { modelTaskListLocation } from '../model-task-navigation'
import { isDeletedTrainingVersion } from '../model-version-action'
import { useI18n } from 'vue-i18n'
import { useSessionStore } from '@/app/stores/session.store'

import {
  deleteModelTrainingTask,
  downloadModelTrainingOutputFile,
  getModelTrainingOutputFileDetail,
  getModelTrainingTaskDetail,
  getTrainingWorkerStatus,
  listModelTrainingOutputFiles,
  listDeploymentSourceModels,
  registerModelTrainingLatestCheckpoint,
  requestModelTrainingTaskAction,
  previewModelTrainingResume,
  type ModelTrainingOutputFileDetail,
  type ModelTrainingOutputFileSummary,
  type ModelTrainingTaskActionName,
  type ModelTrainingTaskDetail,
  type ModelTaskType,
} from '../services/model.service'
import RecalibrateModel from '../components/RecalibrateModel.vue'
import Button from '@/shared/ui/components/Button.vue'
import ButtonLink from '@/shared/ui/components/ButtonLink.vue'
import ConfirmDialog from '@/shared/ui/components/ConfirmDialog.vue'
import SideDrawer from '@/shared/ui/components/SideDrawer.vue'
import { ApiError } from '@/shared/api/error'
import EmptyState from '@/shared/ui/feedback/EmptyState.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import InlineMessage from '@/shared/ui/feedback/InlineMessage.vue'
import StatusBadge from '@/shared/ui/data-display/StatusBadge.vue'
import PageHeader from '@/shared/ui/layout/PageHeader.vue'
import TabList from '@/shared/ui/navigation/TabList.vue'
import TrainingRunLog from '../components/TrainingRunLog.vue'
import TrainingOutputPreview from '../components/TrainingOutputPreview.vue'
import { getDatasetExportDetail } from '@/modules/datasets/services/dataset.service'
import { findTaskDatasetVersion, getDatasetWorkspace } from '@/modules/datasets/services/dataset-workspace.service'
import { formatSystemDateTime } from '@/shared/formatters/date-time'
import TaskProgress from '@/modules/tasks/components/TaskProgress.vue'
import TaskStateBadge from '@/modules/tasks/components/TaskStateBadge.vue'
import { useTaskEvents } from '@/modules/tasks/composables/useTaskEvents'
import type { TaskEvent } from '@/shared/contracts'
import { useModelTaskScope, type ModelTaskTarget } from '../composables/useModelTaskScope'
import {
  useTrainingTelemetry,
  type TrainingTelemetryPayload,
} from '../composables/useTrainingTelemetry'
import {
  appendTrainingMetricPoint,
  appendTrainingRuntimePoint,
  appendTrainingScalarPoint,
  buildLearningRatePointFromProgress,
  buildMetricPointFromProgress,
  buildRuntimePoint,
  formatTrainingMetricLabel,
  matchingTrainingMetricEpochs,
  readLegacyRfdetrMetricHistory,
  readPersistedLearningRateHistory,
  readPersistedMetricHistory,
  readPersistedRuntimeHistory,
  resolveTrainingBestCheckpointEpoch,
  type TrainingMetricPoint,
  type TrainingRuntimePoint,
  type TrainingScalarPoint,
} from '../training-metric-history'

const TrainingMetricsCharts = defineAsyncComponent(
  () => import('../components/TrainingMetricsCharts.vue'),
)

const route = useRoute()
const router = useRouter()
const { t, locale } = useI18n()

const task = ref<ModelTrainingTaskDetail | null>(null)
useTaskProject(task)
const outputVersionName = useCatalogVersionLabel(() => [task.value?.project_id, String(route.params.taskType ?? ''), task.value?.model_version_id || task.value?.latest_checkpoint_model_version_id])
const primaryVersionDeleted = computed(() => isDeletedTrainingVersion(task.value, task.value?.model_version_id))
const outputVersionDeleted = computed(() => isDeletedTrainingVersion(task.value, task.value?.model_version_id || task.value?.latest_checkpoint_model_version_id))
const outputVersionRegistered = computed(() => !!(task.value?.model_version_id || task.value?.latest_checkpoint_model_version_id))
const outputFiles = ref<ModelTrainingOutputFileSummary[]>([])
const selectedOutputFile = ref<ModelTrainingOutputFileDetail | null>(null)
const selectedOutputFileName = ref<string | null>(null)
const previewOutputFile = computed(() => outputFiles.value.find(file => file.file_name === selectedOutputFileName.value) ?? null)
const outputPreviewLoading = ref(false)
const outputPreviewError = ref<string | null>(null)
const outputDownloading = ref('')
const outputDownloadError = ref<string | null>(null)
function formatOutputSize(size: number | null | undefined): string {
  if (size == null || !Number.isFinite(size)) return '—'
  if (size < 1024) return `${size} B`
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`
  return `${(size / (1024 * 1024)).toFixed(1)} MB`
}
const loading = ref(false)
const actionRunning = ref<string | null>(null)
const deleteDialogOpen = ref(false)
const resumeDialogOpen = ref(false)
const terminateDialogOpen = ref(false)
const terminateError = ref<string | null>(null)
const terminateRequested = ref(false)
const resumeChecking = ref(false)
const resumeError = ref('')
const resumePreview = ref<Awaited<ReturnType<typeof previewModelTrainingResume>> | null>(null)
const resumeBlockedAt = ref<'task' | 'checkpoint' | 'dataset' | null>(null)
let resumeRequest: AbortController | null = null
const errorMessage = ref<string | null>(null)
const trainingMetricsPayload = ref<Record<string, unknown>>({})
const validationMetricsPayload = ref<Record<string, unknown>>({})
const runtimeMetricsPayload = ref<Record<string, unknown>>({})
const trainMetricHistory = ref<TrainingMetricPoint[]>([])
const validationMetricHistory = ref<TrainingMetricPoint[]>([])
const learningRateHistory = ref<TrainingScalarPoint[]>([])
const runtimeHistory = ref<TrainingRuntimePoint[]>([])
const latestTaskEventCursor = ref<string | null>(null)
let snapshotRefreshTimer: ReturnType<typeof window.setTimeout> | null = null
let outputFilesRefreshTimer: ReturnType<typeof window.setTimeout> | null = null
let taskStateRefreshTimer: ReturnType<typeof window.setTimeout> | null = null

const taskId = computed(() => String(route.params.taskId ?? ''))
const taskType = computed<ModelTaskType | null>(() => {
  const value = String(route.params.taskType ?? '')
  return ['detection', 'classification', 'segmentation', 'pose', 'obb', 'anomaly'].includes(value)
    ? value as ModelTaskType
    : null
})
const taskScope = useModelTaskScope(() => taskType.value, () => taskId.value)
let deleteTarget: ModelTaskTarget | null = null
const zh = computed(() => locale.value.startsWith('zh'))
const detailTitle = computed(() => task.value?.display_name || task.value?.task_id || (zh.value ? '训练详情' : 'Training details'))
const sessionStore = useSessionStore()
const recalibrating = computed(() => task.value?.task_spec?.operation === 'recalibrate')
const calibrationSource = useCatalogVersionLabel(() => [
  task.value?.project_id, 'anomaly', recalibrating.value ? String(task.value?.task_spec.model_version_id ?? '') : undefined,
])
const trainingCopyLocation = computed(() => {
  const source = task.value
  if (recalibrating.value) return null
  if (!taskType.value || source?.task_id !== taskId.value || !['cancelled', 'failed', 'timed_out', 'succeeded'].includes(source.state)
    || !sessionStore.hasScopes(['models:read', 'tasks:read', 'tasks:write'])) return null
  return { path: '/models', query: { tab: 'training', task: taskType.value, trainingFrom: source.task_id } }
})
const cancelledTraining = computed(() => task.value?.state === 'cancelled')
const queuedTraining = computed(() => task.value?.state === 'queued')
const workerStatus = ref<Awaited<ReturnType<typeof getTrainingWorkerStatus>>['status']>()
const queueTitle = computed(() => {
  if (cancellingTraining.value) return zh.value ? '正在取消排队' : 'Cancelling queued training'
  if (workerStatus.value === 'unavailable') return zh.value ? '训练 Worker 未就绪' : 'Training worker unavailable'
  if (workerStatus.value === 'starting') return zh.value ? '训练 Worker 正在启动' : 'Training worker starting'
  return zh.value ? '等待训练 Worker 领取' : 'Waiting for a training worker'
})
const queueDescription = computed(() => cancellingTraining.value
  ? (zh.value ? '正在确认任务是否已取消。' : 'Checking whether the task has been cancelled.')
  : (zh.value ? '任务已进入队列，训练 Worker 就绪并空闲时会自动领取。'
    : 'The task is queued and will start when a training worker is ready and available.'))
const failedTraining = computed(() => ['failed', 'timed_out'].includes(task.value?.state ?? ''))
const epochLabel = computed(() => {
  if (task.value?.state === 'timed_out') return zh.value ? '超时轮次' : 'Timed-out epoch'
  return failedTraining.value ? (zh.value ? '失败轮次' : 'Failed epoch') : (zh.value ? '当前轮次' : 'Current epoch')
})
const cancelledOutputTab = ref('files')
const runLogOpen = ref(false)
const detailedChartsOpen = ref(false)
const linkedModelLoading = ref(false)
const linkedModelError = ref('')
const trainingDatasetName = ref('')
const trainingDatasetSplits = ref<Record<string, unknown>>({})
const cancelledOutputTabs = computed(() => [
  { id: 'files', label: zh.value ? '输出文件' : 'Output files' },
  { id: 'events', label: zh.value ? '运行日志' : 'Run log' },
  { id: 'parameters', label: zh.value ? '参数' : 'Parameters' },
])
const outputFileDescriptions = computed<Record<string, string>>(() => zh.value ? {
  'train-metrics': '训练指标',
  'validation-metrics': '验证指标',
  'runtime-metrics': '运行指标',
  'test-metrics': '测试指标',
  summary: '训练摘要',
  labels: '类别名单',
  'best-checkpoint': '最佳权重',
  'latest-checkpoint': '最新权重',
} : {
  'train-metrics': 'Training metrics',
  'validation-metrics': 'Validation metrics',
  'runtime-metrics': 'Runtime metrics',
  'test-metrics': 'Test metrics',
  summary: 'Training summary',
  labels: 'Class labels',
  'best-checkpoint': 'Best weights',
  'latest-checkpoint': 'Latest weights',
})
const cancelledContext = computed(() => {
  const spec = task.value?.task_spec ?? {}
  const input = readRecord(spec.input_size)
  const options = readRecord(spec.extra_options)
  const device = options.resolved_device || options.requested_device || options.device
  const splits = readRecord(task.value?.training_summary?.split_counts)
  const splitCounts = ['train', 'val', 'test'].flatMap(name => {
    const count = readNumber(splits[name])
    return count === null ? [] : [`${name} ${count.toLocaleString(locale.value)}`]
  }).join(' / ')
  return [
    { label: zh.value ? '数据集导出' : 'Dataset export', value: task.value?.dataset_export_id },
    { label: zh.value ? '数据划分' : 'Dataset splits', value: splitCounts },
    { label: zh.value ? '训练设备' : 'Device', value: typeof device === 'string' ? device : '' },
    { label: zh.value ? '输入尺寸' : 'Input size', value: readNumber(input.width) && readNumber(input.height) ? `${input.width} × ${input.height}` : '' },
  ].filter(field => field.value)
})
const trainingContext = computed(() => {
  const summary = task.value?.training_summary ?? {}
  const spec = task.value?.task_spec ?? {}
  const config = readRecord(summary.training_config)
  const options = readRecord(spec.extra_options)
  const input = readRecord(summary.input_size ?? config.input_size ?? spec.input_size)
  const device = summary.device ?? config.device ?? options.device ?? options.requested_device
  const splitCounts = { ...trainingDatasetSplits.value, ...readRecord(summary.split_counts) }
  const trainCount = readNumber(summary.training_sample_count)
  const valCount = readNumber(readRecord(summary.validation).sample_count)
  const splits = [
    ['train', trainCount ?? readNumber(splitCounts.train)],
    ['val', valCount ?? readNumber(splitCounts.val)],
    ['test', readNumber(splitCounts.test)],
  ].filter((entry): entry is [string, number] => typeof entry[1] === 'number')
    .map(([name, count]) => `${name} ${count.toLocaleString(locale.value)}`).join(' / ')
  return [
    { label: zh.value ? '数据集版本' : 'Dataset version', value: trainingDatasetName.value || task.value?.dataset_export_id || task.value?.dataset_version_id },
    { label: zh.value ? '源模型版本' : 'Source version', value: recalibrating.value ? calibrationSource.value : '' },
    { label: zh.value ? '数据划分' : 'Dataset splits', value: recalibrating.value ? 'val' : splits },
    { label: recalibrating.value ? (zh.value ? '标定设备' : 'Calibration device') : (zh.value ? '训练设备' : 'Device'),
      value: recalibrating.value ? 'CPU' : typeof device === 'string' ? device : '' },
    { label: zh.value ? '输入尺寸' : 'Input size', value: readNumber(input.width) && readNumber(input.height) ? `${input.width} × ${input.height}` : '' },
  ].filter(field => field.value)
})
watch([() => task.value?.project_id, () => task.value?.dataset_export_id, () => task.value?.dataset_version_id, cancelledTraining], async ([projectId, exportId, versionId, cancelled], _, onCleanup) => {
  trainingDatasetName.value = ''
  trainingDatasetSplits.value = {}
  if (!projectId || (!exportId && !versionId) || cancelled || !sessionStore.hasScopes(['datasets:read'])) return
  const request = new AbortController()
  onCleanup(() => request.abort())
  try {
    if (!exportId) {
      const version = versionId && await findTaskDatasetVersion(projectId, versionId, request.signal)
      if (version && !request.signal.aborted) {
        trainingDatasetName.value = `${version.display_name} · v${version.version_number}`
        trainingDatasetSplits.value = version.split_counts
      }
      return
    }
    const data = await getDatasetExportDetail(exportId, request.signal)
    if (request.signal.aborted || data.project_id !== projectId) return
    trainingDatasetName.value = data.display_name ?? ''
    trainingDatasetSplits.value = readRecord(data.metadata.split_counts ?? data.metadata.split_sample_counts)
    const version = await getDatasetWorkspace(data.dataset_id, data.dataset_version_id, request.signal)
    if (!request.signal.aborted && version.project_id === projectId) {
      trainingDatasetName.value = `${version.dataset.display_name} · v${version.version_number}`
    }
  } catch { /* 数据集或历史导出不可读时保留训练任务保存的引用。 */ }
})
const evaluationLocation = computed(() => {
  const source = task.value
  if (!taskType.value || source?.state !== 'succeeded' || !source.model_version_id || primaryVersionDeleted.value
    || !sessionStore.hasScopes(['models:read', 'datasets:read', 'tasks:read', 'tasks:write'])) return null
  return { path: '/models', query: { tab: 'evaluation', evaluation: taskType.value, evaluationFrom: source.model_version_id, datasetFrom: (taskType.value === 'anomaly' ? source.dataset_version_id : source.dataset_export_id) ?? undefined } }
})
function selectOutputTab(tab: string): void {
  if (tab === 'events' && !cancelledTraining.value) {
    runLogOpen.value = true
    return
  }
  cancelledOutputTab.value = tab
}
async function openLinkedModel(): Promise<void> {
  const request = taskScope.startRead('linked-model')
  const versionId = task.value?.model_version_id
  const projectId = task.value?.project_id
  if (!request || !versionId || !projectId || primaryVersionDeleted.value) return
  linkedModelLoading.value = true
  linkedModelError.value = ''
  try {
    const models = await listDeploymentSourceModels(projectId, request.taskType, request.signal)
    if (!request.isCurrent()) return
    const model = models.find(item => item.project_id === projectId && item.scope_kind === 'project'
      && item.available_versions.some(version => version.model_version_id === versionId))
    if (!model) throw new Error('model not found')
    await router.push({ path: '/models', query: { tab: 'versions', model: model.model_id, version: versionId } })
  } catch {
    if (request.isCurrent()) linkedModelError.value = zh.value ? '无法读取训练登记的模型版本。' : 'Could not open the registered model version.'
  } finally { if (request.isCurrent()) linkedModelLoading.value = false }
}
const cancellingTraining = computed(() => Boolean(task.value
  && (isActiveTrainingState(task.value.state) || task.value.state === 'paused')
  && (terminateRequested.value || task.value.control_status.pending_action === 'terminate')))
const trainingRounds = computed<{ taskId: string; attempt: number; completed: number | null; total: number | null } | null>((previous) => {
  const current = task.value
  if (!current) return null
  const attempt = current.current_attempt_no
  const sameAttempt = previous?.taskId === current.task_id && previous.attempt === attempt ? previous : null
  const progress = progressSnapshot.value
  const epoch = readNumber(progress.epoch)
  const total = readNumber(current.task_spec.max_epochs) ?? readNumber(progress.max_epochs) ?? sameAttempt?.total ?? null
  const eventEpoch = latestCompletedEventEpoch.value
  const fileEpoch = (attempt <= 1 || current.state === 'succeeded')
    ? readNumber(completedEpochMetrics.value.epoch) ?? trainMetricHistory.value.at(-1)?.epoch ?? null
    : null
  // A newer training batch also confirms that the preceding epoch finished.
  const batchEpoch = progress.granularity === 'batch' && epoch !== null ? Math.max(0, epoch - 1) : null
  const resultEpoch = current.state === 'succeeded' && progress.granularity !== 'batch' ? epoch : null
  const completed = Math.max(sameAttempt?.completed ?? -1, eventEpoch ?? -1,
    readCompletedTrainingEpoch(progress) ?? -1, fileEpoch ?? -1, batchEpoch ?? -1, resultEpoch ?? -1)
  return { taskId: current.task_id, attempt, completed: completed >= 0 ? Math.min(completed, total ?? completed) : null, total }
})
const latestCompletedEventEpoch = computed(() => {
  const current = task.value
  if (!current) return null
  let latest: number | null = null
  for (const event of current.events) {
    if (event.event_type !== 'progress' || (event.payload.attempt_no ?? 1) !== current.current_attempt_no) continue
    const epoch = readCompletedTrainingEpoch(event.payload.progress)
    if (epoch !== null && (latest === null || epoch > latest)) latest = epoch
  }
  return latest
})
const completedTrainingEpoch = computed(() => trainingRounds.value?.completed ?? null)
const totalTrainingEpochs = computed(() => trainingRounds.value?.total ?? null)
const terminationProgress = computed(() => {
  const completed = completedTrainingEpoch.value
  const total = totalTrainingEpochs.value
  if (completed === null) return '—'
  const count = total == null ? `${completed}` : `${completed} / ${total}`
  return zh.value ? `已完成 ${count} 轮` : `${count} epochs completed`
})
const stoppedAtEpoch = computed(() => {
  const epoch = readNumber(progressSnapshot.value.epoch)
  const completed = completedTrainingEpoch.value
  if (epoch === null || completed !== null && epoch <= completed) return ''
  return zh.value ? `停止在第 ${epoch} 轮` : `Stopped in epoch ${epoch}`
})
const cancelledDuration = computed(() => {
  const start = Date.parse(task.value?.started_at ?? '')
  const end = Date.parse(task.value?.finished_at ?? '')
  if (!Number.isFinite(start) || !Number.isFinite(end) || end < start) return ''
  return formatDuration(Math.round((end - start) / 1000))
})
function formatDuration(seconds: number): string {
  const units = [
    { value: Math.floor(seconds / 3600), unit: 'hour' },
    { value: Math.floor(seconds / 60) % 60, unit: 'minute' },
    { value: seconds % 60, unit: 'second' },
  ]
  return units.filter(({ value, unit }) => value > 0 || (seconds === 0 && unit === 'second'))
    .map(({ value, unit }) => new Intl.NumberFormat(locale.value, { style: 'unit', unit, unitDisplay: 'short' }).format(value))
    .join(' ')
}
const resumeCheckpointName = computed(() => {
  const key = task.value?.control_status.resume_checkpoint_object_key || task.value?.latest_checkpoint_object_key
  return resumePreview.value?.checkpoint_name || key?.split(/[\\/]/).pop() || '—'
})
const resumeRows = computed(() => {
  const unavailable = zh.value ? '不可用' : 'Unavailable'
  const pending = zh.value ? '待确认' : 'Unconfirmed'
  const allowed = task.value?.available_actions.includes('resume') && resumeBlockedAt.value !== 'task' && !cancelledTraining.value
  return [
    { key: 'task', label: zh.value ? '任务状态' : 'Task state', status: allowed ? (zh.value ? '允许检查恢复' : 'Eligible for recovery checks') : unavailable },
    { key: 'checkpoint', label: zh.value ? '权重文件' : 'Checkpoint file',
      status: resumeBlockedAt.value === 'checkpoint' ? unavailable : resumePreview.value || resumeBlockedAt.value === 'dataset' ? (zh.value ? '可读取' : 'Readable') : pending },
    { key: 'dataset', label: zh.value ? '原数据集导出' : 'Original dataset export',
      status: resumeBlockedAt.value === 'dataset' ? unavailable : resumePreview.value ? (zh.value ? '可用' : 'Available') : pending },
  ]
})
const visibleControlActions = computed(() => task.value?.available_actions.filter((action) => action !== 'delete') ?? [])
const detailControlActions = computed(() => visibleControlActions.value.filter(action => action !== 'terminate'))
const showsYoloSpatialLossHint = computed(() => (
  ['yolov8', 'yolo11', 'yolo26'].includes(String(task.value?.model_type ?? '').toLowerCase())
  && ['detection', 'segmentation', 'pose', 'obb'].includes(String(taskType.value ?? ''))
))
const canDeleteTask = computed(() => task.value?.available_actions.includes('delete') ?? false)
const canRegisterCheckpoint = computed(() => Boolean(task.value?.latest_checkpoint_object_key || task.value?.control_status.resume_checkpoint_object_key))
const progressSnapshot = computed(() => task.value?.progress ?? {})
const showAnomalyStage = computed(() => taskType.value === 'anomaly' && completedTrainingEpoch.value === null)
const anomalyStage = computed(() => {
  if (task.value?.state === 'succeeded') return zh.value ? '已完成' : 'Completed'
  if (failedTraining.value) return zh.value ? '失败' : 'Failed'
  const labels: Record<string, [string, string]> = {
    preflight_completed: ['数据检查完成', 'Data checked'],
    extracting_features: ['提取特征', 'Feature extraction'],
    subsampling_coreset: ['筛选代表特征', 'Coreset selection'],
    mh_patchcore_pca: ['特征降维', 'Feature reduction'],
    mh_patchcore_covariance: ['估计协方差', 'Covariance estimation'],
    mh_patchcore_memory_bank: ['构建特征库', 'Building feature bank'],
    training: ['训练', 'Training'],
    calibrating: ['标定阈值', 'Threshold calibration'],
  }
  return labels[String(progressSnapshot.value.stage)]?.[zh.value ? 0 : 1] ?? (zh.value ? '准备中' : 'Preparing')
})
const anomalyFacts = computed(() => {
  if (taskType.value !== 'anomaly' || !task.value) return []
  const p = progressSnapshot.value
  const result = task.value.result
  const thresholds = readRecord(result?.active_thresholds)
  const summary = readRecord(result?.calibration_summary)
  const bestValidation = readRecord(result?.best_validation)
  const bestEpoch = readNumber(bestValidation.epoch)
  const bestAuroc = readNumber(bestValidation.image_auroc)
  const byPixel = result?.checkpoint_selection === 'pixel_f1'
  const bestScore = byPixel ? readNumber(bestValidation.pixel_f1) : bestAuroc
  const checkpointEpoch = readNumber(result?.checkpoint_epoch)
  const calibration = readRecord(result?.raw_calibration)
  const fraction = readNumber(summary.score_fraction)
  const areaGain = readNumber(summary.area_gain)
  const background = readNumber(summary.background_fraction)
  const relativeDetail = summary.relative_detail === true && summary.image_metric === 'local_detail'
  const metric = summary.image_metric === 'detail' ? (zh.value ? '浅层细节' : 'Detail features')
    : summary.image_metric === 'local_detail' ? (zh.value ? '局部细节' : 'Local detail')
    : summary.image_metric === 'unit' ? (zh.value ? '单位向量距离' : 'Unit-vector distance')
      : summary.image_metric === 'euclidean' ? (zh.value ? '多层欧氏距离' : 'Multiscale Euclidean') : ''
  const location = summary.localization ?? calibration.localization
  const localization = location === 'conditional-contrast' ? (zh.value ? '图内对比度' : 'Local contrast')
    : location === 'conditional' && (summary.contrast_fallback || calibration.contrast_threshold != null)
      ? (zh.value ? '绝对响应，空掩膜时按对比度定位' : 'Absolute with contrast fallback')
      : location === 'conditional' ? (zh.value ? '异常图绝对响应' : 'Absolute on anomalies')
        : location === 'absolute' ? (zh.value ? '绝对响应' : 'Absolute') : ''
  const misses = readNumber(summary.false_negatives)
  const falseAlarms = readNumber(summary.false_positives)
  const candidate = readNumber(summary.recall_candidate_threshold)
  const maximum = readNumber(summary.normal_max)
  const second = readNumber(summary.normal_second_max)
  const train = readNumber(p.train_sample_count)
  const normal = readNumber(summary.normal_count) ?? readNumber(p.val_normal_count)
  const abnormal = readNumber(summary.anomaly_count) ?? readNumber(p.val_anomaly_count)
  const val = normal !== null && abnormal !== null ? normal + abnormal : readNumber(p.val_sample_count)
  const split = String(result?.validation_split_used ?? p.validation_split_used ?? '')
  const splitLabel = split === 'train_split' ? (zh.value ? '训练集留出' : 'Training holdout')
    : split === 'train_self' ? (zh.value ? '复用训练样本' : 'Training samples reused')
      : split === 'test' ? (zh.value ? '复用测试集' : 'Test split reused') : split
  const selected = readNumber(p.coreset_selected)
  const total = readNumber(p.coreset_total)
  return [
    { label: byPixel ? (zh.value ? '验证集最高像素 F1' : 'Best validation pixel F1')
      : (zh.value ? '验证集最高 AUROC' : 'Best validation AUROC'), value: bestEpoch && bestScore !== null
      ? `${bestScore.toFixed(4)} · ${zh.value ? '第 ' + bestEpoch + ' 轮' : 'Epoch ' + bestEpoch}` : undefined },
    { label: zh.value ? '保存权重轮次' : 'Checkpoint epoch', value: checkpointEpoch?.toString() },
    { label: zh.value ? '训练样本' : 'Training samples', value: train?.toLocaleString(locale.value) },
    { label: zh.value ? '已选代表特征' : 'Selected features', value: selected == null || total == null
      ? '' : selected.toLocaleString(locale.value) + ' / ' + total.toLocaleString(locale.value) },
    { label: zh.value ? '标定样本' : 'Calibration samples', value: val === null ? '' : [splitLabel, val].filter(x => x !== '').join(' · ') },
    { label: zh.value ? '标定集正常 / 异常' : 'Normal / anomalous', value: normal === null || abnormal === null ? '' : normal + ' / ' + abnormal },
    { label: zh.value ? '标定依据' : 'Calibration basis', value: summary.normal_upper_bound === true
      ? (zh.value ? '正常样本不足以估计尾部分位数，采用正常最高分上界，需另验召回率' : 'Too few samples for the tail quantile. Using the normal upper bound. Check recall independently.') : '' },
    { label: zh.value ? '正常最高分样本' : 'Highest scoring normal sample', value: summary.normal_upper_bound && maximum != null
      ? [summary.normal_max_file, maximum.toFixed(4), second != null ? (zh.value ? '次高 ' : 'Second ') + second.toFixed(4) : ''].filter(Boolean).join(' · ') : '' },
    { label: zh.value ? '图像缩放' : 'Image resizing', value: summary.resize_mode === 'antialias'
      ? (zh.value ? '浮点抗锯齿' : 'Float antialiasing') : summary.resize_mode === 'linear' ? (zh.value ? '双线性' : 'Bilinear') : '' },
    { label: zh.value ? '标定集漏检 / 误报' : 'Calibration misses / false alarms', value: misses === null || falseAlarms === null ? '' : (abnormal === 0 ? '—' : misses) + ' / ' + (normal === 0 ? '—' : falseAlarms) },
    { label: zh.value ? '整图评分' : 'Image scoring', value: fraction == null ? '' : fraction === 0
      ? (zh.value ? '峰值' : 'Peak') : (zh.value ? `最高 ${fraction * 100}% 响应均值` : `Top ${fraction * 100}% mean`) },
    { label: zh.value ? '区域定位' : 'Localization', value: localization },
    { label: zh.value ? '整图特征' : 'Image features', value: relativeDetail
      ? (zh.value ? '局部细节（去除整图偏移）' : 'Local detail (mean centered)') : metric },
    { label: zh.value ? '稳定背景占比' : 'Stable background', value: background != null && background > 0
      ? (background * 100).toFixed(1) + '%' : '' },
    { label: zh.value ? '连续区域评分' : 'Area scoring', value: areaGain != null && areaGain > 0
      ? (zh.value ? '与局部评分取较大值 · 系数 ' : 'Max with local score · gain ') + areaGain.toFixed(2) : '' },
    { label: zh.value ? '标定分数分布' : 'Calibration scores', value: (readNumber(summary.separation) ?? 1) <= 0
      ? (zh.value ? '正常与异常分数重叠，建议复核样本' : 'Scores overlap. Review samples.') : '' },
    { label: zh.value ? '优先召回候选阈值（未应用）' : 'Recall candidate (not applied)', value: candidate?.toFixed(4) },
    { label: zh.value ? '生效阈值（整图 / 像素）' : 'Active thresholds (image / pixel)', value: thresholds.image_threshold == null ? ''
      : formatAnomalyThreshold(thresholds.image_threshold) + ' / ' + formatAnomalyThreshold(thresholds.pixel_threshold) },
  ].filter(field => field.value)
})
const anomalyWarnings = computed<string[]>(() => {
  if (taskType.value !== 'anomaly') return []
  const warnings = task.value?.result?.warnings ?? progressSnapshot.value.warnings
  return Array.isArray(warnings) ? [...new Set(warnings.filter((w): w is string => typeof w === 'string' && !!w.trim()))] : []
})
const progressPercent = computed(() => {
  if (taskType.value === 'anomaly') {
    if (task.value?.state === 'succeeded') return 100
    const percent = readNumber(progressSnapshot.value.percent)
    if (percent !== null) return Math.min(100, Math.max(0, percent))
  }
  const completed = completedTrainingEpoch.value
  const total = totalTrainingEpochs.value
  if (completed === null || total === null || total <= 0) return null
  return completed / total * 100
})
const activeEpoch = computed(() => {
  if (task.value?.state === 'succeeded') return null
  const epoch = readNumber(progressSnapshot.value.epoch)
  return epoch !== null && (completedTrainingEpoch.value === null || epoch > completedTrainingEpoch.value) ? epoch : null
})
const batchText = computed(() => {
  const batch = readNumber(progressSnapshot.value.iteration ?? progressSnapshot.value.batch)
  const total = readNumber(progressSnapshot.value.max_iterations ?? progressSnapshot.value.total_batches)
  return activeEpoch.value !== null && batch !== null && total ? `${batch} / ${total}` : ''
})
const trainingRoundsFinished = computed(() => {
  const completed = completedTrainingEpoch.value
  const total = totalTrainingEpochs.value
  return completed !== null && total !== null && completed >= total
})
const estimatedDuration = computed(() => {
  const current = task.value
  const completed = completedTrainingEpoch.value
  const total = totalTrainingEpochs.value
  if (!current || current.state !== 'running') return ''
  if (trainingRoundsFinished.value) return zh.value ? '正在整理产物' : 'Saving outputs'
  const seconds = completed !== null && total !== null
    ? estimateTrainingRemainingSeconds(current.events, current.current_attempt_no, completed, total,
      current.evaluation_interval ?? readNumber(progressSnapshot.value.evaluation_interval))
    : null
  if (seconds === null) return zh.value ? '估算中' : 'Estimating'
  const resolution = seconds < 120 ? 5 : seconds < 600 ? 15 : 60
  const duration = formatDuration(Math.max(resolution, Math.round(seconds / resolution) * resolution))
  return zh.value ? `约 ${duration}` : `About ${duration}`
})
const completedTrainHistory = computed(() => trainMetricHistory.value.filter(point => completedTrainingEpoch.value === null || point.epoch <= completedTrainingEpoch.value))
const completedValidationHistory = computed(() => validationMetricHistory.value.filter(point => completedTrainingEpoch.value === null || point.epoch <= completedTrainingEpoch.value))
const bestMetricEpochs = computed(() => matchingTrainingMetricEpochs(
  completedValidationHistory.value, task.value?.best_metric_name, task.value?.best_metric_value,
))
const bestCheckpointEpoch = computed(() => resolveTrainingBestCheckpointEpoch(
  task.value, bestMetricEpochs.value, outputFiles.value.find(file => file.file_name === 'best-checkpoint')?.epoch,
))
const chartMetric = computed(() => {
  if (taskType.value !== 'anomaly') return task.value?.best_metric_name
  const choice = task.value?.result?.checkpoint_selection ?? readRecord(task.value?.task_spec.extra_options).checkpoint_selection
  return choice === 'pixel_f1' ? 'pixel_f1' : 'image_auroc'
})
const bestMetricEpoch = computed(() => {
  if (taskType.value === 'anomaly') return readNumber(readRecord(task.value?.result?.best_validation).epoch) ?? undefined
  return bestCheckpointEpoch.value ?? (task.value?.state === 'succeeded' ? undefined : bestMetricEpochs.value.at(-1))
})
const latestCheckpointEpoch = computed(() => readNumber(task.value?.training_summary.latest_checkpoint_epoch)
  ?? readNumber(task.value?.result.latest_checkpoint_epoch) ?? readNumber(task.value?.control_status.last_save_epoch)
  ?? (task.value?.state === 'succeeded' ? completedTrainingEpoch.value : null))
const savedCheckpointFile = computed(() => outputFiles.value.find(file => file.file_name === 'latest-checkpoint' && file.file_status === 'ready'))
function outputFileEpoch(file: ModelTrainingOutputFileSummary): number | null | undefined {
  if (file.epoch != null) return file.epoch
  if (file.file_name === 'test-metrics') return null
  if (file.file_name === 'best-checkpoint' || file.checkpoint_role === 'best') return bestCheckpointEpoch.value
  if (file.file_name === 'latest-checkpoint' || file.checkpoint_role === 'latest') return latestCheckpointEpoch.value
  return null
}
const progressStage = computed(() => formatPlainValue(progressSnapshot.value.stage))
const progressEpochText = computed(() => {
  const epoch = readNumber(progressSnapshot.value.epoch)
  const maxEpochs = readNumber(progressSnapshot.value.max_epochs)
  if (epoch === null && maxEpochs === null) return '-'
  return `${epoch ?? '-'} / ${maxEpochs ?? '-'}`
})
const learningRateText = computed(() => formatMetricValue(progressSnapshot.value.learning_rate, 'learning_rate'))
const optimizerPayload = computed(() => readRecord(trainingMetricsPayload.value.optimizer))
const actualOptimizerText = computed(() => formatPlainValue(
  optimizerPayload.value?.name ?? trainingMetricsPayload.value.optimizer,
))
const initialLearningRateText = computed(() => formatMetricValue(
  trainingMetricsPayload.value.initial_learning_rate
    ?? optimizerPayload.value?.initial_learning_rate, 'learning_rate',
))
const finalLearningRateText = computed(() => formatMetricValue(
  trainingMetricsPayload.value.final_learning_rate
    ?? optimizerPayload.value?.final_learning_rate, 'learning_rate',
))
const currentMetricText = computed(() => {
  const name = formatPlainValue(progressSnapshot.value.current_metric_name)
  const value = formatMetricValue(progressSnapshot.value.current_metric_value, name)
  if (name === '-' && value === '-') return '-'
  return `${trainingMetricLabel(name)} · ${value}`
})
const bestMetricText = computed(() => {
  const name = task.value?.best_metric_name || formatPlainValue(progressSnapshot.value.best_metric_name)
  const value = task.value?.best_metric_value ?? progressSnapshot.value.best_metric_value
  if (!name || name === '-') return '-'
  return `${trainingMetricLabel(name)} · ${formatMetricValue(value, name)}`
})
const completedEpochMetrics = computed(() => {
  const persistedMetrics = readRecord(trainingMetricsPayload.value.final_metrics)
  if (Object.keys(persistedMetrics).length > 0) return persistedMetrics
  return readRecord(progressSnapshot.value.train_metrics)
})
const trainMetricEntries = computed(() => buildMetricEntries(completedEpochMetrics.value))
const batchMetricEntries = computed(() => {
  const explicitBatchMetrics = readRecord(progressSnapshot.value.batch_metrics)
  return buildMetricEntries(explicitBatchMetrics)
})
const validationMetricEntries = computed(() => buildMetricEntries(
  validationMetricHistory.value.at(-1)?.metrics ?? progressSnapshot.value.validation_metrics,
))
const runtimeMetricEntries = computed(() => buildRuntimeMetricEntries(progressSnapshot.value.runtime))
const taskEvents = useTaskEvents(
  () => taskId.value,
  handleTaskEvent,
  () => latestTaskEventCursor.value,
)
const trainingTelemetry = useTrainingTelemetry(
  () => taskId.value,
  handleTrainingTelemetry,
  scheduleSnapshotRefresh,
)
const trainingStreamConnected = computed(() => (
  trainingTelemetry.streamState.value?.connected === true
))
const runtimeHistoryEmptyText = computed(() => {
  if (runtimeHistory.value.length > 0) return t('common.noValue')
  const runtimeFile = outputFiles.value.find((file) => file.file_name === 'runtime-metrics')
  return !isActiveTrainingState(task.value?.state) && runtimeFile?.file_status !== 'ready'
    ? t('trainingDetail.charts.legacyRuntimeUnavailable')
    : t('trainingDetail.charts.runtimePending')
})

function clearRefreshTimers(): void {
  if (snapshotRefreshTimer !== null) {
    window.clearTimeout(snapshotRefreshTimer)
    snapshotRefreshTimer = null
  }
  if (outputFilesRefreshTimer !== null) {
    window.clearTimeout(outputFilesRefreshTimer)
    outputFilesRefreshTimer = null
  }
}

function clearTaskStateRefresh(): void {
  if (taskStateRefreshTimer !== null) window.clearTimeout(taskStateRefreshTimer)
  taskStateRefreshTimer = null
  taskScope.cancelRead('state')
  taskScope.cancelRead('worker-status')
}

watch([queuedTraining, cancellingTraining], ([queued, cancelling]) => {
  clearTaskStateRefresh()
  workerStatus.value = undefined
  if (queued && !cancelling) void refreshTrainingWorkerStatus()
  if (queued || cancelling) scheduleTaskStateRefresh()
})

watch([() => route.params.taskType, () => route.params.taskId], () => {
  taskScope.invalidate()
  taskEvents.stop()
  trainingTelemetry.stop()
  clearRefreshTimers()
  clearTaskStateRefresh()
  task.value = null
  workerStatus.value = undefined
  outputFiles.value = []
  cancelledOutputTab.value = 'files'
  runLogOpen.value = false
  detailedChartsOpen.value = false
  linkedModelLoading.value = false
  linkedModelError.value = ''
  closeOutputPreview()
  outputDownloading.value = ''
  outputDownloadError.value = null
  trainingMetricsPayload.value = {}
  validationMetricsPayload.value = {}
  runtimeMetricsPayload.value = {}
  trainMetricHistory.value = []
  validationMetricHistory.value = []
  learningRateHistory.value = []
  runtimeHistory.value = []
  latestTaskEventCursor.value = null
  actionRunning.value = null
  deleteDialogOpen.value = false
  closeResumeDialog()
  closeTerminateDialog()
  terminateRequested.value = false
  deleteTarget = null
  errorMessage.value = null
  loading.value = false
  void refreshPage()
}, { immediate: true, flush: 'sync' })

onBeforeUnmount(() => { clearRefreshTimers(); clearTaskStateRefresh(); closeResumeDialog() })

function actionIcon(action: ModelTrainingTaskActionName) {
  if (action === 'save') return Save
  if (action === 'pause') return Pause
  if (action === 'resume') return Play
  if (action === 'terminate') return Square
  return Trash2
}

async function refreshPage(): Promise<void> {
  const request = taskScope.startRead('snapshot')
  if (!request) {
    if (taskType.value && taskId.value) return
    errorMessage.value = t('trainingDetail.messages.taskTypeRequired')
    return
  }
  taskScope.cancelRead('files')
  clearRefreshTimers()
  loading.value = true
  errorMessage.value = null
  try {
    const [taskDetail, fileRecords] = await Promise.all([
      getModelTrainingTaskDetail(request.taskType, request.taskId, request.signal, !task.value || runLogOpen.value),
      listModelTrainingOutputFiles(request.taskType, request.taskId, request.signal),
    ])
    if (!request.isCurrent()) return
    const current = task.value
    if (current?.task_id === taskDetail.task_id) {
      if (taskDetail.current_attempt_no < current.current_attempt_no
        || (taskDetail.current_attempt_no === current.current_attempt_no
          && isActiveTrainingState(taskDetail.state)
          && (current.state === 'succeeded' || current.state === 'cancelled'))) return
      const received = new Set(taskDetail.events.map(event => event.event_id))
      taskDetail.events = [...taskDetail.events, ...current.events.filter(event => !received.has(event.event_id))]
      if (taskDetail.current_attempt_no === current.current_attempt_no && taskDetail.state === 'running'
        && current.state === 'running' && (!shouldApplyTaskEventSnapshot({}, taskDetail.progress)
          || (taskDetail.progress.epoch == null && current.progress.epoch != null))) {
        taskDetail.progress = current.progress
      }
    }
    task.value = taskDetail
    latestTaskEventCursor.value = buildLatestTaskEventCursor(taskDetail.events)
    const files = fileRecords.filter(file => file.file_status === 'ready')
    outputFiles.value = files
    if (selectedOutputFileName.value && !previewOutputFile.value) closeOutputPreview()
    const metricsFile = files.find((file) => file.file_name === 'train-metrics')
    const validationMetricsFile = files.find((file) => file.file_name === 'validation-metrics')
    const runtimeMetricsFile = files.find((file) => file.file_name === 'runtime-metrics')
    const [trainMetricsDetail, validationMetricsDetail, runtimeMetricsDetail] = await Promise.all([
      metricsFile
        ? getModelTrainingOutputFileDetail(request.taskType, request.taskId, metricsFile.file_name, request.signal)
        : Promise.resolve(null),
      validationMetricsFile
        ? getModelTrainingOutputFileDetail(request.taskType, request.taskId, validationMetricsFile.file_name, request.signal)
        : Promise.resolve(null),
      runtimeMetricsFile
        ? getModelTrainingOutputFileDetail(request.taskType, request.taskId, runtimeMetricsFile.file_name, request.signal)
        : Promise.resolve(null),
    ])
    if (!request.isCurrent()) return
    trainingMetricsPayload.value = trainMetricsDetail?.payload ?? {}
    validationMetricsPayload.value = validationMetricsDetail?.payload ?? {}
    runtimeMetricsPayload.value = runtimeMetricsDetail?.payload ?? {}
    mergePersistedHistories()
    appendProgressHistory(taskDetail.progress)
    taskDetail.events.forEach((event) => {
      appendProgressHistory(readRecord(event.payload).progress)
    })
  } catch (error) {
    if (request.isCurrent()) {
      errorMessage.value = error instanceof Error ? error.message : t('trainingDetail.messages.loadFailed')
    }
  } finally {
    if (request.isCurrent()) {
      loading.value = false
      syncTaskEventSubscription()
    }
  }
}

function captureLoadedTask(): ModelTaskTarget | null {
  const target = taskScope.capture()
  return target && task.value?.task_id === target.taskId && !loading.value && actionRunning.value === null
    ? target
    : null
}

function closeResumeDialog(): void {
  resumeRequest?.abort()
  resumeRequest = null
  resumeDialogOpen.value = false
  resumePreview.value = null
  resumeBlockedAt.value = null
  resumeError.value = ''
  resumeChecking.value = false
}

async function checkResume(): Promise<void> {
  const target = captureLoadedTask()
  if (!target) return
  if (cancelledTraining.value) {
    closeResumeDialog()
    resumeDialogOpen.value = true
    resumeBlockedAt.value = 'task'
    resumeError.value = zh.value ? '任务已取消。可在详情中查看已写入的检查点和日志。' : 'This task was cancelled. Checkpoints and logs are listed in task details.'
    return
  }
  if (!task.value?.available_actions.includes('resume')) {
    if (!failedTraining.value) return
    closeResumeDialog()
    resumeDialogOpen.value = true
    resumeBlockedAt.value = 'task'
    resumeError.value = zh.value ? '此任务没有可恢复的执行状态。' : 'The task has no recoverable execution state.'
    return
  }
  closeResumeDialog()
  const controller = new AbortController()
  resumeRequest = controller
  resumeDialogOpen.value = true
  resumeChecking.value = true
  try {
    const result = await previewModelTrainingResume(target.taskType, target.taskId, controller.signal)
    if (!controller.signal.aborted && target.isCurrent()) resumePreview.value = result
  } catch (error) {
    if (!controller.signal.aborted && target.isCurrent()) {
      const check = error instanceof ApiError ? (error.details as { resume_check?: unknown } | undefined)?.resume_check : null
      if (check === 'task' || check === 'checkpoint' || check === 'dataset') resumeBlockedAt.value = check
      resumeError.value = error instanceof Error ? error.message : t('trainingDetail.messages.actionFailed')
    }
  } finally {
    if (resumeRequest === controller) resumeChecking.value = false
  }
}

function closeTerminateDialog(): void {
  terminateDialogOpen.value = false
  terminateError.value = null
}

async function runAction(action: ModelTrainingTaskActionName, confirmed = false): Promise<void> {
  const target = captureLoadedTask()
  if (!target || actionRunning.value || cancellingTraining.value || !task.value?.available_actions.includes(action)) return
  if (action === 'delete') {
    openDeleteDialog()
    return
  }
  if (action === 'terminate') {
    if (!confirmed) {
      terminateError.value = null
      terminateDialogOpen.value = true
      return
    }
    if (!terminateDialogOpen.value) return
    terminateError.value = null
  }
  if (action === 'resume' && !confirmed) {
    await checkResume()
    return
  }
  if (action === 'resume' && (!resumeDialogOpen.value || !resumePreview.value || resumeError.value)) return
  actionRunning.value = action
  errorMessage.value = null
  try {
    const response = await requestModelTrainingTaskAction(target.taskType, target.taskId, action)
    if (target.isCurrent()) {
      if (action === 'resume') closeResumeDialog()
      if (action === 'terminate') {
        terminateRequested.value = true
        if ('state' in response && task.value) {
          task.value = { ...task.value, state: response.state, control_status: response.control_status, available_actions: response.available_actions }
        }
        closeTerminateDialog()
      }
      await refreshPage()
    }
  } catch (error) {
    if (target.isCurrent()) {
      const message = error instanceof Error ? error.message : t('trainingDetail.messages.actionFailed')
      if (action === 'resume') resumeError.value = message
      else if (action === 'terminate') terminateError.value = message
      else errorMessage.value = message
    }
  } finally {
    if (target.isCurrent()) actionRunning.value = null
  }
}

function handleTaskEvent(event: TaskEvent): void {
  const target = taskScope.capture()
  if (!target || task.value?.task_id !== target.taskId || event.task_id !== target.taskId) return
  const data = readRecord(event.payload)
  const attempt = readNumber(data.attempt_no) ?? task.value.current_attempt_no
  if (attempt < task.value.current_attempt_no) return
  const timestamp = event.created_at ?? event.occurred_at
  if (event.event_id && timestamp && !task.value.events.some(item => item.event_id === event.event_id)) {
    task.value.events.push({ event_id: event.event_id, task_id: target.taskId, event_type: event.event_type ?? 'status',
      created_at: timestamp, message: event.message ?? '', payload: data })
  }
  const progress = readRecord(data.progress)
  const shouldApplySnapshot = shouldApplyTaskEventSnapshot(data, progress)
  const shouldApplyCompletedEpoch = shouldApplySnapshot
    || shouldApplyRecentCompletedEpochMetrics(progress)
  if (task.value && Object.keys(data).length > 0 && shouldApplySnapshot) {
    const nextState = typeof data.state === 'string' ? data.state : task.value.state
    const previousProgress = attempt === task.value.current_attempt_no ? task.value.progress : {}
    const mergedProgress = { ...previousProgress, ...progress }
    if (readCompletedTrainingEpoch(progress) !== null && progress.granularity == null) mergedProgress.granularity = 'epoch'
    const nextBestMetricName = typeof progress.best_metric_name === 'string'
      ? progress.best_metric_name
      : task.value.best_metric_name
    const nextBestMetricValue = readNumber(progress.best_metric_value) ?? task.value.best_metric_value
    task.value = {
      ...task.value,
      state: nextState,
      current_attempt_no: attempt,
      progress: mergedProgress,
      result: { ...task.value.result, ...readRecord(data.result) },
      metadata: { ...task.value.metadata, ...readRecord(data.metadata) },
      best_metric_name: nextBestMetricName,
      best_metric_value: nextBestMetricValue,
    }
  }
  if (task.value && shouldApplyCompletedEpoch) {
    const nextBestMetricName = typeof progress.best_metric_name === 'string'
      ? progress.best_metric_name
      : task.value.best_metric_name
    const nextBestMetricValue = readNumber(progress.best_metric_value)
      ?? task.value.best_metric_value
    task.value = {
      ...task.value,
      best_metric_name: nextBestMetricName,
      best_metric_value: nextBestMetricValue,
    }
    mergeCompletedEpochMetricPayloads(progress)
  }
  appendProgressHistory(progress)
  if (event.event_type === 'result' || event.event_type === 'status') {
    scheduleSnapshotRefresh()
  }
  if (shouldApplySnapshot && !isActiveTrainingState(task.value?.state)) {
    taskEvents.stop()
    trainingTelemetry.stop()
  }
}

function shouldApplyRecentCompletedEpochMetrics(
  incomingProgress: Record<string, unknown>,
): boolean {
  const trainMetrics = readRecord(incomingProgress.train_metrics)
  const validationMetrics = readRecord(incomingProgress.validation_metrics)
  if (Object.keys(trainMetrics).length === 0 && Object.keys(validationMetrics).length === 0) {
    return false
  }
  const incomingEpoch = readNumber(incomingProgress.epoch)
  if (incomingEpoch === null) return false
  const persistedEpoch = Math.max(
    readNumber(trainingMetricsPayload.value.epoch) ?? -1,
    readNumber(validationMetricsPayload.value.epoch) ?? -1,
  )
  if (incomingEpoch <= persistedEpoch) return false
  const currentEpoch = readNumber(task.value?.progress.epoch)
  return currentEpoch === null || incomingEpoch >= currentEpoch - 1
}

function mergeCompletedEpochMetricPayloads(progress: Record<string, unknown>): void {
  const trainMetrics = readRecord(progress.train_metrics)
  if (Object.keys(trainMetrics).length > 0) {
    trainingMetricsPayload.value = {
      ...trainingMetricsPayload.value,
      epoch: readNumber(progress.epoch) ?? trainingMetricsPayload.value.epoch,
      epoch_index: readNumber(progress.epoch_index) ?? trainingMetricsPayload.value.epoch_index,
      max_epochs: readNumber(progress.max_epochs) ?? trainingMetricsPayload.value.max_epochs,
      final_metrics: trainMetrics,
    }
  }
  const validationMetrics = readRecord(progress.validation_metrics)
  if (Object.keys(validationMetrics).length > 0) {
    validationMetricsPayload.value = {
      ...validationMetricsPayload.value,
      epoch: readNumber(progress.epoch) ?? validationMetricsPayload.value.epoch,
      epoch_index: readNumber(progress.epoch_index) ?? validationMetricsPayload.value.epoch_index,
      max_epochs: readNumber(progress.max_epochs) ?? validationMetricsPayload.value.max_epochs,
      final_metrics: validationMetrics,
    }
  }
}

function handleTrainingTelemetry(payload: TrainingTelemetryPayload): void {
  const target = taskScope.capture()
  if (!target || payload.task_id !== target.taskId) return
  const currentTask = task.value
  if (currentTask === null || payload.task_id !== currentTask.task_id) return
  if (payload.attempt_no < currentTask.current_attempt_no) return
  const currentProgress = payload.attempt_no === currentTask.current_attempt_no ? currentTask.progress : {}
  const currentEpoch = readNumber(currentProgress.epoch)
  const currentStep = readNumber(currentProgress.global_step ?? currentProgress.global_iteration)
  if (currentEpoch !== null && payload.epoch != null && payload.epoch < currentEpoch) return
  if (currentStep !== null && payload.global_step != null && payload.global_step < currentStep) return
  if (!isActiveTrainingState(currentTask.state) && payload.attempt_no === currentTask.current_attempt_no) return
  const nextProgress: Record<string, unknown> = {
    ...currentProgress,
    stage: payload.stage,
    granularity: payload.granularity,
  }
  assignTelemetryValue(nextProgress, 'percent', payload.progress_percent)
  assignTelemetryValue(nextProgress, 'epoch', payload.epoch)
  assignTelemetryValue(nextProgress, 'epoch_index', payload.epoch_index)
  assignTelemetryValue(nextProgress, 'max_epochs', payload.max_epochs)
  assignTelemetryValue(nextProgress, 'iteration', payload.step)
  assignTelemetryValue(nextProgress, 'max_iterations', payload.steps_per_epoch)
  assignTelemetryValue(nextProgress, 'global_iteration', payload.global_step)
  assignTelemetryValue(nextProgress, 'total_iterations', payload.total_steps)
  assignTelemetryValue(nextProgress, 'input_size', payload.input_size)
  assignTelemetryValue(nextProgress, 'learning_rate', payload.learning_rate)
  if (payload.granularity === 'batch') nextProgress.batch_metrics = payload.metrics
  if (Object.keys(payload.runtime).length > 0) nextProgress.runtime = payload.runtime
  runtimeHistory.value = appendTrainingRuntimePoint(
    runtimeHistory.value,
    buildRuntimePoint(
      payload.global_step,
      payload.timestamp,
      payload.runtime,
      payload.attempt_no,
    ),
  )
  task.value = {
    ...currentTask,
    current_attempt_no: payload.attempt_no,
    progress: nextProgress,
  }
  if (
    payload.epoch !== null
    && payload.epoch !== undefined
    && (currentEpoch === null || payload.epoch > currentEpoch)
  ) {
    scheduleOutputFilesRefresh()
  }
}

function assignTelemetryValue(
  target: Record<string, unknown>,
  name: string,
  value: unknown,
): void {
  if (value !== null && value !== undefined) target[name] = value
}

function shouldApplyTaskEventSnapshot(
  data: Record<string, unknown>,
  incomingProgress: Record<string, unknown>,
): boolean {
  const currentTask = task.value
  if (currentTask === null) return true
  const incomingAttempt = readNumber(data.attempt_no)
  if (incomingAttempt !== null && incomingAttempt !== currentTask.current_attempt_no) return incomingAttempt > currentTask.current_attempt_no
  const incomingState = typeof data.state === 'string' ? data.state : null
  if (!isActiveTrainingState(currentTask.state) && isActiveTrainingState(incomingState)) {
    return false
  }
  if (incomingState !== null && !isActiveTrainingState(incomingState)) return true
  const currentProgress = currentTask.progress
  const currentGlobalStep = readNumber(
    currentProgress.global_step ?? currentProgress.global_iteration,
  )
  const incomingGlobalStep = readNumber(
    incomingProgress.global_step ?? incomingProgress.global_iteration,
  )
  if (
    currentGlobalStep !== null
    && incomingGlobalStep !== null
    && incomingGlobalStep < currentGlobalStep
  ) {
    return false
  }
  const currentEpoch = readNumber(currentProgress.epoch)
  const incomingEpoch = readNumber(incomingProgress.epoch)
  return currentEpoch === null || incomingEpoch === null || incomingEpoch >= currentEpoch
}

function buildLatestTaskEventCursor(
  events: ModelTrainingTaskDetail['events'],
): string | null {
  const latestEvent = [...events].sort((left, right) => (
    left.created_at.localeCompare(right.created_at)
    || left.event_id.localeCompare(right.event_id)
  )).at(-1)
  return latestEvent ? `${latestEvent.created_at}|${latestEvent.event_id}` : null
}

function isActiveTrainingState(state: string | null | undefined): boolean {
  return state === 'queued' || state === 'running'
}

function syncTaskEventSubscription(): void {
  const target = taskScope.capture()
  if (target && task.value?.task_id === target.taskId && isActiveTrainingState(task.value?.state)) {
    taskEvents.start()
    trainingTelemetry.start()
    return
  }
  taskEvents.stop()
  trainingTelemetry.stop()
}

function appendProgressHistory(value: unknown): void {
  const progress = readRecord(value)
  if (Object.keys(progress).length === 0 || progress.granularity === 'batch') return
  trainMetricHistory.value = appendTrainingMetricPoint(
    trainMetricHistory.value,
    buildMetricPointFromProgress(progress, 'train_metrics'),
  )
  validationMetricHistory.value = appendTrainingMetricPoint(
    validationMetricHistory.value,
    buildMetricPointFromProgress(progress, 'validation_metrics'),
  )
  learningRateHistory.value = appendTrainingScalarPoint(
    learningRateHistory.value,
    buildLearningRatePointFromProgress(progress),
  )
}

function mergePersistedHistories(): void {
  const legacyRfdetr = readLegacyRfdetrMetricHistory(trainingMetricsPayload.value)
  const trainHistory = [...legacyRfdetr.train, ...readPersistedMetricHistory(trainingMetricsPayload.value)]
  const validationHistory = [...legacyRfdetr.validation, ...readPersistedMetricHistory(validationMetricsPayload.value)]
  trainHistory.forEach((point) => {
    trainMetricHistory.value = appendTrainingMetricPoint(trainMetricHistory.value, point)
  })
  validationHistory.forEach((point) => {
    validationMetricHistory.value = appendTrainingMetricPoint(validationMetricHistory.value, point)
  })
  readPersistedLearningRateHistory(trainingMetricsPayload.value).forEach((point) => {
    learningRateHistory.value = appendTrainingScalarPoint(learningRateHistory.value, point)
  })
  readPersistedRuntimeHistory(runtimeMetricsPayload.value).forEach((point) => {
    runtimeHistory.value = appendTrainingRuntimePoint(runtimeHistory.value, point)
  })
}

async function refreshTrainingWorkerStatus(): Promise<void> {
  const request = taskScope.startRead('worker-status')
  if (!request) return
  try {
    const result = await getTrainingWorkerStatus(request.signal)
    if (request.isCurrent() && queuedTraining.value) workerStatus.value = result.status
  } catch {
    if (request.isCurrent()) workerStatus.value = undefined
  }
}

function scheduleTaskStateRefresh(): void {
  const target = taskScope.capture()
  if (!target || taskStateRefreshTimer !== null || (!queuedTraining.value && !cancellingTraining.value)) return
  taskStateRefreshTimer = window.setTimeout(async () => {
    taskStateRefreshTimer = null
    if (!target.isCurrent()) return
    try {
      if (loading.value) return
      if (queuedTraining.value && !cancellingTraining.value) void refreshTrainingWorkerStatus()
      const request = taskScope.startRead('state')
      if (!request) return
      const detail = await getModelTrainingTaskDetail(request.taskType, request.taskId, request.signal, false)
      if (!request.isCurrent() || loading.value) return
      if (cancellingTraining.value
        ? !isActiveTrainingState(detail.state) && detail.state !== 'paused'
        : queuedTraining.value && detail.state !== 'queued') {
        await refreshPage()
      }
    } catch {
      // 状态查询失败时保留页面数据，在下一轮继续读取。
    } finally {
      if (target.isCurrent()) scheduleTaskStateRefresh()
    }
  }, cancellingTraining.value ? 3000 : 5000)
}

function scheduleSnapshotRefresh(): void {
  const target = taskScope.capture()
  if (!target || snapshotRefreshTimer !== null) return
  snapshotRefreshTimer = window.setTimeout(() => {
    snapshotRefreshTimer = null
    if (target.isCurrent()) void refreshPage()
  }, 300)
}

function scheduleOutputFilesRefresh(): void {
  const target = taskScope.capture()
  if (!target || outputFilesRefreshTimer !== null) return
  outputFilesRefreshTimer = window.setTimeout(() => {
    outputFilesRefreshTimer = null
    if (target.isCurrent()) void refreshOutputFiles()
  }, 300)
}

async function refreshOutputFiles(): Promise<void> {
  if (loading.value) return
  const request = taskScope.startRead('files')
  if (!request) return
  try {
    const files = (await listModelTrainingOutputFiles(request.taskType, request.taskId, request.signal))
      .filter(file => file.file_status === 'ready')
    if (!request.isCurrent()) return
    outputFiles.value = files
    if (selectedOutputFileName.value && !previewOutputFile.value) closeOutputPreview()
  } catch {
    // 后台状态同步失败不覆盖页面已有数据，后续 epoch 或手动刷新会再次获取。
  }
}

function openDeleteDialog(): void {
  const target = captureLoadedTask()
  if (!target || !canDeleteTask.value) return
  deleteTarget = target
  deleteDialogOpen.value = true
}

async function deleteCurrentTask(): Promise<void> {
  const target = deleteTarget
  if (!deleteDialogOpen.value || !target?.isCurrent() || !captureLoadedTask() || !canDeleteTask.value) return
  actionRunning.value = 'delete'
  errorMessage.value = null
  try {
    await deleteModelTrainingTask(target.taskType, target.taskId)
    if (target.isCurrent()) await router.replace(modelTaskListLocation('training', target.taskType, route.query))
  } catch (error) {
    if (target.isCurrent()) errorMessage.value = error instanceof Error ? error.message : t('trainingDetail.messages.actionFailed')
  } finally {
    if (target.isCurrent()) {
      actionRunning.value = null
      deleteDialogOpen.value = false
      deleteTarget = null
    }
  }
}

async function registerCheckpoint(): Promise<void> {
  const target = captureLoadedTask()
  if (!target || target.taskType !== 'detection' || !canRegisterCheckpoint.value) return
  actionRunning.value = 'register-model-version'
  errorMessage.value = null
  try {
    const detail = await registerModelTrainingLatestCheckpoint(target.taskType, target.taskId)
    if (!target.isCurrent()) return
    task.value = detail
    await refreshPage()
  } catch (error) {
    if (target.isCurrent()) errorMessage.value = error instanceof Error ? error.message : t('trainingDetail.messages.registerFailed')
  } finally {
    if (target.isCurrent()) actionRunning.value = null
  }
}

async function downloadOutput(file: ModelTrainingOutputFileSummary): Promise<void> {
  if (outputDownloading.value || file.file_status !== 'ready') return
  const request = taskScope.startRead('download')
  if (!request) return
  outputDownloading.value = file.file_name
  outputDownloadError.value = null
  try {
    const blob = await downloadModelTrainingOutputFile(request.taskType, request.taskId, file.file_name, request.signal)
    if (!request.isCurrent()) return
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = (file.object_key?.split(/[\\/]/).pop() || file.file_name).replace(/[\\/:*?"<>|\x00-\x1f]/g, '_') || 'training-output'
    link.click()
    window.setTimeout(() => URL.revokeObjectURL(url), 1000)
  } catch {
    if (request.isCurrent()) outputDownloadError.value = t('trainingDetail.messages.downloadFailed')
  } finally {
    if (request.isCurrent()) outputDownloading.value = ''
  }
}

async function selectOutputFile(fileName: string): Promise<void> {
  if (!outputFiles.value.some((file) => file.file_name === fileName)) return
  const request = taskScope.startRead('preview')
  if (!request) return
  selectedOutputFileName.value = fileName
  selectedOutputFile.value = null
  outputPreviewLoading.value = true
  outputPreviewError.value = null
  outputDownloadError.value = null
  try {
    const detail = await getModelTrainingOutputFileDetail(request.taskType, request.taskId, fileName, request.signal)
    if (!request.isCurrent()) return
    if (detail.file_status !== 'ready') {
      outputPreviewError.value = t('trainingDetail.messages.outputFailed')
      return
    }
    selectedOutputFile.value = detail
  } catch (error) {
    if (request.isCurrent()) outputPreviewError.value = error instanceof Error ? error.message : t('trainingDetail.messages.outputFailed')
  } finally {
    if (request.isCurrent()) outputPreviewLoading.value = false
  }
}

function closeOutputPreview(): void {
  taskScope.cancelRead('preview')
  selectedOutputFileName.value = null
  selectedOutputFile.value = null
  outputPreviewLoading.value = false
  outputPreviewError.value = null
}

function trainingMetricLabel(name: string): string {
  return formatTrainingMetricLabel(name, taskType.value, completedValidationHistory.value)
}

function buildMetricEntries(value: unknown): Array<{ name: string; value: string }> {
  const metrics = readRecord(value)
  const aliases: Record<string, string> = {
    'metrics/accuracy_top1': 'top1_accuracy',
    'metrics/accuracy_top5': 'top5_accuracy',
  }
  return Object.entries(metrics)
    .filter(([, metricValue]) => metricValue !== null && metricValue !== undefined)
    .filter(([name]) => name !== 'epoch' && name !== 'epoch_index' && metrics[aliases[name]] == null)
    .map(([name, metricValue]) => ({ name, value: formatMetricValue(metricValue, name) }))
}

function buildRuntimeMetricEntries(value: unknown): Array<{ name: string; value: string }> {
  const runtime = readRecord(value)
  const orderedNames = [
    'device',
    'batch_size',
    'batch_resolution_mode',
    'oom_recovery_count',
    'samples_per_second',
    'steps_per_second',
    'step_time_ms',
    'forward_loss_host_time_ms',
    'backward_optimizer_host_time_ms',
    'batch_compute_host_time_ms',
    'epoch_elapsed_seconds',
    'elapsed_seconds',
    'gpu_utilization_percent',
    'gpu_memory_used_percent',
    'gpu_memory_allocated_bytes',
    'gpu_memory_reserved_bytes',
  ]
  return orderedNames.flatMap((name) => {
    const runtimeValue = runtime[name]
    if (runtimeValue === null || runtimeValue === undefined) return []
    return [{ name, value: formatRuntimeValue(name, runtimeValue) }]
  })
}

function formatRuntimeValue(name: string, value: unknown): string {
  if (typeof value !== 'number' || !Number.isFinite(value)) return formatPlainValue(value)
  if (name.endsWith('_bytes')) return `${(value / (1024 ** 3)).toFixed(3)} GiB`
  if (name.endsWith('_percent')) return `${Number(value.toFixed(2))}%`
  if (name.endsWith('_ms')) return `${formatModelNumber(value, 0)} ms`
  if (name.endsWith('_seconds')) return `${Number(value.toFixed(1))} s`
  if (name.endsWith('_per_second')) return Number(value.toFixed(2)).toString()
  return formatMetricValue(value)
}

function readRecord(value: unknown): Record<string, unknown> {
  if (value && typeof value === 'object' && !Array.isArray(value)) {
    return value as Record<string, unknown>
  }
  return {}
}

function readNumber(value: unknown): number | null {
  if (typeof value === 'number' && Number.isFinite(value)) return value
  return null
}

function formatMetricValue(value: unknown, name = ''): string {
  if (typeof value === 'number' && Number.isFinite(value)) {
    if (name.endsWith('learning_rate')) return formatLearningRate(value)
    return name.endsWith('_ms') ? formatModelNumber(value, 0) : formatTrainingMetric(value)
  }
  return formatPlainValue(value)
}

function formatPlainValue(value: unknown): string {
  if (typeof value === 'string' && value.trim()) return value
  if (typeof value === 'number' && Number.isFinite(value)) return String(value)
  if (typeof value === 'boolean') return value ? 'true' : 'false'
  return '-'
}
</script>

<style scoped>
.training-stop-icon { color:var(--am-warning-icon); }
.training-stop-summary { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:12px; margin:0; padding:12px; border:1px solid var(--am-border); border-radius:var(--am-radius-sm); background:var(--am-surface); }
.training-stop-summary > div + div { padding-inline-start:12px; border-inline-start:1px solid var(--am-border); }
.training-stop-summary dt { color:var(--am-text-muted); }
.training-stop-summary dd { margin:4px 0 0; overflow-wrap:anywhere; }
.training-resume-summary { display:grid; grid-template-columns: minmax(95px, auto) minmax(0, 1fr); gap:8px 14px; margin:0; }
.training-resume-summary dt { color:var(--am-text-muted); }
.training-resume-summary dd { margin:0; overflow-wrap:anywhere; }
.training-cancelled-note { display:flex; align-items:flex-start; gap:8px; margin:0; padding:11px; border:1px solid var(--am-border); border-radius:6px; background:var(--am-surface); }
.training-cancelled-note svg,.training-resume__warning svg { flex:none; }
.training-detail-title { display:flex; align-items:center; flex-wrap:wrap; gap:8px 12px; min-width:0; }
.training-detail-title h1 { overflow-wrap:anywhere; }
.training-detail-back { justify-self:start; align-self:flex-start; margin-inline-start:-8px; margin-bottom:3px; }
.training-detail :deep(.page-header) { align-items:flex-end; }
.training-detail :deep(.page-actions) { max-width:none; flex:none; flex-wrap:nowrap; gap:8px; justify-content:flex-end; }
.training-detail :deep(.page-actions > *) { white-space:nowrap; }
.training-detail :deep(.page-header__heading) { flex:1 1 200px; min-width:0; }
.training-terminate.ui-button--secondary { color:var(--am-danger-text); border-color:var(--am-danger-border); }
.training-terminate.ui-button--secondary:hover:not(:disabled) { color:var(--am-danger-text); border-color:var(--am-danger-icon); background:var(--am-danger-surface); }
.training-queue { display:flex; align-items:center; flex-wrap:wrap; gap:10px 12px; }
.training-queue > svg { color:var(--am-warning-icon); flex:none; }
.training-queue > div { flex:1 1 240px; min-width:0; }
.training-queue p { margin:4px 0 0; color:var(--am-text-muted); }
.training-queue time { margin-inline-start:auto; color:var(--am-text-muted); white-space:nowrap; }
.training-overview-progress { display:grid; grid-template-columns:minmax(0,1.35fr) minmax(132px,1fr); align-items:center; gap:12px 20px; padding:16px 20px; }
.training-overview-progress--running { grid-template-columns:minmax(0,1.35fr) minmax(132px,1fr) minmax(0,14rem); }
.training-overview-progress .task-progress { width:100%; grid-template-columns:minmax(0,1fr) 7ch; }
.training-overview-progress :deep(.task-progress__track) { height:10px; }
.training-overview-progress :deep(.task-progress__compact-value) { font-size:14px; overflow-wrap:anywhere; }
.training-progress-facts { display:flex; flex-wrap:wrap; align-items:center; gap:8px 16px; margin:0; }
.training-progress-facts div { display:flex; align-items:center; flex-wrap:wrap; gap:4px 8px; }
.training-progress-facts div:not(:last-child) { padding-inline-end:16px; border-inline-end:1px solid var(--am-border); }
.training-progress-eta { display:flex; align-items:center; flex-wrap:wrap; gap:4px 8px; margin:0; padding-inline-start:16px; border-inline-start:1px solid var(--am-border); }
.training-progress-facts dt,.training-progress-eta dt { color:var(--am-text-muted); }
.training-progress-facts dd,.training-progress-eta dd { margin:0; font-variant-numeric:tabular-nums; }
.training-progress-facts dd strong { color:var(--am-success-text); font-size:19px; }
.training-progress-facts dd strong.is-failed { color:var(--am-danger-text); }
.training-failed-note { display:flex; gap:10px; padding:13px 16px; border:1px solid var(--am-danger-border); background:var(--am-danger-surface); border-radius:var(--am-radius-md); color:var(--am-danger-text); overflow-wrap:anywhere; }
.training-failed-note svg { flex:none; }
.training-failed-note p { margin:6px 0 0; color:var(--am-text); }
.training-more { display:block; padding:0; }
.training-more > summary {
  display:flex;
  align-items:center;
  justify-content:space-between;
  gap:8px;
  padding:14px var(--am-space-2xl);
  cursor:pointer;
  font-weight:600;
  list-style:none;
}
.training-more > summary::-webkit-details-marker { display:none; }
.training-more > summary svg { flex:none; color:var(--am-text-muted); }
.training-more[open] > summary { border-block-end:1px solid var(--am-border); }
.training-more[open] > summary svg { rotate:90deg; }
.training-more__body { display:grid; min-width:0; padding:0 var(--am-space-2xl); }
.training-detail-group { display:grid; gap:12px; min-width:0; padding-block:16px; }
.training-detail-group + .training-detail-group { border-block-start:1px solid var(--am-border); }
.training-detail-group h2 { margin:0; font-size:14px; }
.training-detail-facts {
  display:grid;
  grid-template-columns:repeat(auto-fit,minmax(min(150px,100%),1fr));
  gap:8px;
  margin:0;
}
.training-detail-facts > div {
  display:grid;
  justify-items:start;
  align-content:start;
  gap:4px;
  min-width:0;
  padding:8px 10px;
  border-radius:var(--am-radius-md);
  background:var(--am-surface-soft);
}
.training-detail-facts dt { color:var(--am-text-muted); }
.training-detail-facts dd { margin:0; font-weight:600; font-variant-numeric:tabular-nums; overflow-wrap:anywhere; }
.training-cancelled-context { display:grid; grid-template-columns:minmax(0,1.15fr) minmax(0,1.65fr) repeat(2,minmax(0,1fr)); gap:12px 22px; margin:0; padding:14px 20px; border:1px solid var(--am-border); border-radius:var(--am-radius-md); background:var(--am-surface); }
.training-cancelled-context > div { display:grid; min-width:0; gap:4px; padding-inline-end:18px; }
.training-cancelled-context > div:not(:last-child) { border-inline-end:1px solid var(--am-border); }
.training-cancelled-context dt { font-size:12px; color:var(--am-text-muted); }
.training-cancelled-context dd { margin:0; overflow-wrap:anywhere; }
.training-cancelled-progress { display:flex; align-items:center; flex-wrap:wrap; gap:14px 22px; padding:14px 16px; }
.training-cancelled-progress__status { display:grid; grid-template-columns:auto minmax(100px,1fr); align-items:center; gap:12px; flex:1 1 320px; min-width:0; }
.training-cancelled-progress__counts { display:flex; align-items:center; flex-wrap:wrap; gap:4px 12px; }
.training-cancelled-progress__counts span { color:var(--am-text-muted); }
.training-progress--cancelled.task-progress { width:100%; --am-progress-fill:var(--am-text-muted); --am-progress-text:var(--am-text-muted); }
.training-stop-times { display:grid; gap:4px; margin:0; padding-inline-start:14px; border-inline-start:1px solid var(--am-border); color:var(--am-text-muted); font-size:12px; }
.training-stop-times > div { display:flex; flex-wrap:wrap; gap:4px 8px; }
.training-stop-times dd { margin:0; color:var(--am-text); }
.training-resume { display:grid; gap:16px; min-width:0; }
.training-resume :is(h3,p) { margin:0; overflow-wrap:anywhere; }
.training-resume__warning { display:flex; gap:8px; padding:12px; border:1px solid var(--am-warning-border); border-radius:6px; background:var(--am-warning-surface); color:var(--am-warning-text); }
.training-resume__warning p { margin-block-start:4px; }
.training-resume__checks table { width:100%; min-width:0; table-layout:fixed; }
.training-resume__checks :is(th,td) { white-space:normal; overflow-wrap:anywhere; text-align:start; }
.training-resume__unavailable { color:var(--am-danger-text); }
.training-resume__actions { display:flex; flex-wrap:wrap; justify-content:flex-end; gap:8px; width:100%; }
.training-detail :deep(.page-header h1) { display: block; }
.training-detail > .resource-section:first-of-type .summary-grid strong { font-size:14px; overflow-wrap:anywhere; }
.training-output-layout { display:grid; gap:16px; min-width:0; }
.training-output-layout table { table-layout:fixed; width:100%; }
.training-output-layout :is(td,th) { white-space:normal; overflow-wrap:anywhere; padding-inline:8px; }
.training-output-file { display:flex; align-items:center; gap:8px; min-width:0; }
.training-output-file svg { flex:none; color:var(--am-text-muted); }
.training-output-file strong { min-width:0; }
.training-output-actions { display:flex; align-items:center; flex-wrap:wrap; gap:2px; }
.training-output-actions .ui-button { color:var(--am-success-text); padding-inline:6px; }
.training-output-section :deep(.local-tabs) { margin-block-start:-4px; }
.training-output-section :deep(.local-tabs__tab) { border-radius:0; border-bottom:2px solid transparent; }
.training-output-section :deep(.local-tabs__tab.is-active) { background:transparent; border-bottom-color:var(--am-brand-primary); color:var(--am-success-text); }
.training-run-log { display:grid; gap:8px; margin:0; padding:0; list-style:none; }
.training-run-log li { display:flex; flex-wrap:wrap; gap:4px 14px; padding-block:6px; overflow-wrap:anywhere; }
.training-run-log time { color:var(--am-text-muted); font-variant-numeric:tabular-nums; }
.training-saved-parameters { max-height:420px; margin:0; white-space:pre-wrap; overflow-wrap:anywhere; }
.training-metric-panels {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

.training-metric-panel {
  display: grid;
  align-content: start;
  gap: 10px;
  min-width: 0;
  padding: 12px;
  background: var(--am-surface-soft);
  border: 1px solid var(--am-border);
  border-radius: 8px;
}

.training-metric-panel h3 {
  margin: 0;
  color: var(--am-text);
  font-size: 13px;
}

.training-chart-heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.training-metric-hint {
  margin: 4px 0 0;
  color: var(--am-text-muted);
  font-size: 12px;
  line-height: 1.5;
}

.training-metric-list {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, max-content);
  gap: 7px 12px;
  margin: 0;
}

.training-metric-list dt,
.training-metric-list dd {
  min-width: 0;
  margin: 0;
  overflow-wrap: anywhere;
}

.training-metric-list dt {
  color: var(--am-text-muted);
}

.training-metric-list dd {
  color: var(--am-text);
  font-weight: 700;
  font-variant-numeric: tabular-nums;
  text-align: right;
}

.training-muted-value {
  color: var(--am-text-muted);
  font-weight: 700;
}

@media (max-width: 720px) {
  .training-metric-panels {
    grid-template-columns: 1fr;
  }
}
@media (max-width: 1160px) {
  .training-detail :deep(.page-header) { display:grid; grid-template-columns:minmax(0,1fr); gap:10px; }
  .training-detail :deep(.page-actions) { width:100%; max-width:100%; flex-wrap:wrap; justify-content:flex-end; }
}
@media (max-width: 720px) {
  .training-cancelled-context { grid-template-columns:repeat(2,minmax(0,1fr)); }
  .training-cancelled-context > div:nth-child(even) { border-inline-end:0; }
  .training-overview-progress,
  .training-overview-progress--running { grid-template-columns:minmax(0,1fr); }
  .training-progress-eta { padding-inline-start:0; border-inline-start:0; }
}
</style>
