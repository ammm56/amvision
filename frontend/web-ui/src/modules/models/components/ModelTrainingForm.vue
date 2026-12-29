<template>
  <form ref="wizard" class="model-ops-form training-wizard" @submit.prevent="submitStep">
    <div class="training-wizard__heading">
      <Button type="button" variant="ghost" @click="$emit('cancel')"><ChevronLeft :size="16" aria-hidden="true" />{{ zh ? '返回' : 'Back' }}</Button>
      <span>{{ zh ? '训练任务' : 'Training tasks' }}</span>
      <slot name="submission-warning" />
    </div>
    <h2 class="training-wizard__title">{{ zh ? '创建训练' : 'Create training' }}</h2>
    <ol class="training-wizard__steps" :aria-label="zh ? '创建训练步骤' : 'Training steps'">
      <li v-for="(label, index) in stepLabels" :key="label" :class="{ 'is-current': step === index + 1, 'is-complete': step > index + 1 }" :aria-current="step === index + 1 ? 'step' : undefined">
        <span><Check v-if="step > index + 1" :size="17" aria-hidden="true" /><template v-else>{{ index + 1 }}</template></span><strong>{{ label }}</strong>
      </li>
    </ol>
    <div class="form-grid model-ops-form__grid">
      <div v-if="step === 1" class="training-stage-panel field--wide">
        <section class="training-stage-section">
          <h3>{{ zh ? '任务信息' : 'Task information' }}</h3>
          <label class="training-field-row">
            <span>{{ zh ? '训练任务名称（可选）' : 'Task name (optional)' }}</span>
            <span class="training-counted-input">
              <input :value="trainingDisplayName" maxlength="50" @input="emitString('update:trainingDisplayName', $event)" />
              <small aria-hidden="true">{{ trainingDisplayName.length }}/50</small>
            </span>
          </label>
        </section>
        <section class="training-stage-section">
          <h3>{{ zh ? '模型选择' : 'Model selection' }}</h3>
          <div v-if="projectOutputModels.length || selectedOutputModelId" class="training-field-row">
            <span>{{ zh ? '输出模型' : 'Output model' }}</span>
            <div class="training-output-choice">
              <SelectField :model-value="selectedOutputModelId" :options="outputModelOptions" :aria-label="zh ? '选择输出模型' : 'Select output model'" @update:model-value="selectOutputModel" />
              <Button v-if="selectedOutputModelId" size="sm" variant="ghost" @click="selectOutputModel('')"><Plus :size="16" aria-hidden="true" />{{ zh ? '新建模型' : 'New model' }}</Button>
            </div>
          </div>
          <label v-if="!selectedOutputModel" class="training-field-row"><span>{{ t('modelOps.fields.outputModelName') }}</span><input :value="outputModelName" maxlength="128" @input="emitString('update:outputModelName', $event)" /></label>
          <p v-if="outputSelectionError" class="training-wizard__error" role="status">{{ outputSelectionError }}</p>
        </section>
        <section class="training-stage-section">
          <h3>{{ zh ? '基础资源' : 'Base resources' }}</h3>
          <div class="training-selection-strip" :class="{ 'is-selected': trainingSelectedModelSummary }">
            <Box :size="20" aria-hidden="true" />
            <strong>{{ baseModelLabel }}</strong>
            <span v-if="trainingSelectedModelSummary" class="training-selection-strip__state">
              {{ evaluationTypes[selectedTaskType][zh ? 0 : 1] }} · {{ initializationSummaryLabel }}
            </span>
            <Button size="sm" variant="ghost" @click="$emit('open-base-model-picker')">{{ t('modelOps.actions.chooseBaseModel') }}</Button>
          </div>
          <p class="training-wizard__hint">{{ selectedOutputModel
            ? (zh ? '训练完成后，在所选模型下登记新版本。' : 'Training registers a new version of the selected model.')
            : (zh ? '训练完成后，登记新模型的首个版本。' : 'Training registers the first version of the new model.') }}</p>
        </section>
      </div>

      <div v-if="step === 2" class="training-stage-data field--wide">
        <div class="training-selection-strip" :class="{ 'is-selected': selectedTrainingDatasetExport }">
          <Database :size="20" aria-hidden="true" />
          <strong>{{ selectedTrainingDatasetExport ? datasetVersionLabel : t('modelOps.trainingDatasetExportEmptyTitle') }}</strong>
          <template v-if="selectedTrainingDatasetExport">
            <span>{{ datasetFormatLabel(selectedTrainingDatasetExport.format_id) }}</span>
            <span>{{ selectedTrainingDatasetExport.category_names.length }} {{ zh ? '类' : 'classes' }}</span>
          </template>
          <Button size="sm" variant="secondary" :disabled="loading" @click="$emit('open-training-dataset-export-picker')">
            {{ selectedTrainingDatasetExport ? t('modelOps.actions.changeTrainingDatasetExport') : t('modelOps.actions.chooseTrainingDatasetExport') }}
          </Button>
        </div>
        <p v-if="!selectedTrainingDatasetExport" class="training-wizard__hint">
          {{ trainingDatasetExportsCount ? t('modelOps.trainingDatasetExportEmptyDescription') : (zh ? '选择已导入或由标注生成的版本，可直接准备训练数据。' : 'Choose an imported or annotated version to prepare training data.') }}
        </p>
        <div v-else class="training-stage-panel">
          <section class="training-stage-section training-splits">
            <div class="training-splits__heading"><h3>{{ zh ? '数据集划分' : 'Dataset splits' }}</h3><span>{{ zh ? '使用所选导出中的固定划分。' : 'Uses the selected export’s fixed splits.' }}</span></div>
            <div class="training-splits__counts">
              <div v-for="split in exportSplits" :key="split.name"><span>{{ split.label }} ({{ split.name }})</span><strong>{{ split.value }}</strong></div>
              <div><span>{{ zh ? '总样本数' : 'Total samples' }}</span><strong>{{ selectedTrainingDatasetExport.sample_count?.toLocaleString() ?? '—' }}</strong></div>
            </div>
            <p v-if="validationSplitNote" class="training-wizard__hint">{{ validationSplitNote }}</p>
          </section>
          <section class="training-stage-section">
            <h3>{{ zh ? '类别信息' : 'Categories' }} ({{ selectedTrainingDatasetExport.category_names.length }})</h3>
            <div class="resource-table training-categories"><table><thead><tr><th>{{ zh ? '类别 ID' : 'Category ID' }}</th><th>{{ zh ? '类别名称' : 'Category name' }}</th></tr></thead><tbody><tr v-for="(name, index) in selectedTrainingDatasetExport.category_names" :key="index"><td>{{ index }}</td><td>{{ name }}</td></tr></tbody></table></div>
          </section>
          <section class="training-stage-section">
            <h3>{{ zh ? '数据集导出' : 'Dataset export' }}</h3>
            <p v-if="selectionError" role="alert" class="training-wizard__error">{{ selectionError }}</p>
            <div class="resource-table training-export-record"><table>
              <thead><tr><th>{{ zh ? '生成时间' : 'Created' }}</th><th>{{ zh ? '格式' : 'Format' }}</th><th>{{ zh ? '状态' : 'Status' }}</th><th>{{ zh ? '操作' : 'Actions' }}</th></tr></thead>
              <tbody><tr><td>{{ formatSystemDateTime(selectedTrainingDatasetExport.created_at, 'minutes') }}</td><td>{{ datasetFormatLabel(selectedTrainingDatasetExport.format_id) }}</td>
                <td>{{ selectionError ? (zh ? '不可用于训练' : 'Unavailable for training') : (zh ? '已完成' : 'Completed') }}</td>
                <td class="training-export-record__links">
                  <RouterLink v-if="selectedTrainingDatasetExport.dataset_id && selectedTrainingDatasetExport.dataset_version_id" :to="datasetVersionPath(selectedTrainingDatasetExport.dataset_id, selectedTrainingDatasetExport.dataset_version_id)" target="_blank">{{ zh ? '查看数据' : 'View data' }}</RouterLink>
                  <RouterLink :to="'/datasets/exports/' + encodeURIComponent(selectedTrainingDatasetExport.dataset_export_id)" target="_blank">{{ zh ? '导出详情' : 'Export details' }}</RouterLink>
                </td></tr></tbody>
            </table></div>
            <p v-if="selectedDatasetError && !selectedTrainingDatasetExport.display_name" class="training-wizard__hint" role="status">{{ zh ? '来源名称暂不可用，使用数据集 ID。' : 'Dataset name unavailable; showing its ID.' }} <button type="button" class="training-retry" @click="datasetSourceRetry++">{{ zh ? '重试' : 'Retry' }}</button></p>
          </section>
        </div>
      </div>

      <section v-if="step === 3" class="training-initialization field--wide" :aria-label="zh ? '初始化方式' : 'Initialization'">
        <h3 class="sr-only">{{ zh ? '初始化方式' : 'Initialization' }}</h3>
        <div v-if="isAnomalyTask" class="training-choice is-selected" data-anomaly-init-card>
          <Box :size="18" aria-hidden="true" />
          <div class="training-choice__content">
            <div class="training-choice__heading"><strong>{{ zh ? '本地预置预训练骨干初始化' : 'Local offline pretrained backbone' }}</strong></div>
            <small>{{ zh ? '自动加载本地离线预置骨干权重，无需联网；异常检测任务不支持外部权重热启动或中断恢复。' : 'Automatically loads local offline pretrained backbone weights without internet access. Warm-start and interrupted-task resume are not used for anomaly models.' }}</small>
          </div>
        </div>
        <template v-else>
        <label class="training-choice" :class="{ 'is-selected': !warmStartModelVersionId }">
          <input type="radio" name="training-initialization" :checked="!warmStartModelVersionId" @change="$emit('clear-training-warm-start')" />
          <span><strong>{{ zh ? '从头训练' : 'Train from scratch' }}</strong><small>{{ zh ? '使用随机初始化的模型权重。' : 'Start with randomly initialized weights.' }}</small></span>
        </label>
        <div class="training-choice" :class="{ 'is-selected': !!warmStartModelVersionId }">
          <input type="radio" name="training-initialization" :aria-label="zh ? '使用权重初始化' : 'Initialize from weights'" :disabled="loading || !trainingTaskSupportsWarmStart" :checked="!!warmStartModelVersionId" @click.prevent="$emit('open-training-weight-picker')" />
          <div class="training-choice__content">
            <div class="training-choice__heading"><strong>{{ zh ? '使用权重初始化' : 'Initialize from weights' }}</strong><Button size="sm" :disabled="loading || !trainingTaskSupportsWarmStart" @click="$emit('open-training-weight-picker')">{{ zh ? '选择权重' : 'Choose weights' }}</Button></div>
            <template v-if="warmStartModelVersionId">
              <dl class="training-weight-summary">
                <div><dt>{{ zh ? '权重来源' : 'Weight source' }}</dt><dd>{{ warmStartSource || '—' }}</dd></div>
                <div>
                  <dt>{{ zh ? '目标类别' : 'Target classes' }}</dt>
                  <dd>
                    <TrainingCategoryList :categories="selectedTrainingDatasetExport?.category_names" :label="zh ? '目标类别' : 'Target classes'" />
                  </dd>
                </div>
                <div><dt>{{ zh ? '模型版本' : 'Model version' }}</dt><dd>{{ warmStartLabel || '—' }}</dd></div>
                <div><dt>{{ zh ? '本地权重' : 'Local weights' }}</dt><dd>{{ warmStartFileName || '—' }} <small v-if="warmStartFileStatus">{{ warmStartFileStatus }}</small></dd></div>
              </dl>
              <p class="training-wizard__hint">{{ zh ? '权重初始化不会恢复优化器状态或训练进度。' : 'Initializing weights does not resume optimizer state or training progress.' }}</p>
            </template>
          </div>
        </div>
        <div class="training-choice training-choice--resume"><History :size="18" aria-hidden="true" />
          <div class="training-choice__content">
            <div class="training-choice__heading"><strong>{{ zh ? '恢复中断任务' : 'Resume an interrupted task' }}</strong><Button size="sm" @click="$emit('view-training-tasks')">{{ zh ? '查看训练任务' : 'View training tasks' }}</Button></div>
            <small>{{ zh ? '暂停或失败的任务可在任务详情中检查 checkpoint 并恢复；已取消的任务不能恢复。' : 'Paused or failed tasks can be resumed from their detail page after checking the checkpoint; cancelled tasks cannot be resumed.' }}</small>
          </div>
        </div>
        </template>
      </section>

      <section v-if="step === 4" class="training-parameter-summary field--wide" :aria-label="zh ? '训练配置摘要' : 'Training configuration summary'">
        <dl>
          <div>
            <dt class="visually-hidden">{{ zh ? '基础模型' : 'Base model' }}</dt>
            <dd><Box :size="20" aria-hidden="true" /><strong>{{ baseModelLabel }}</strong></dd>
          </div>
          <div>
            <dt class="visually-hidden">{{ zh ? '任务类型' : 'Task type' }}</dt>
            <dd><Target :size="20" aria-hidden="true" /><span>{{ evaluationTypes[selectedTaskType][zh ? 0 : 1] }}</span></dd>
          </div>
          <div>
            <dt class="visually-hidden">{{ zh ? '数据集版本' : 'Dataset version' }}</dt>
            <dd><FileText :size="20" aria-hidden="true" /><span>{{ datasetVersionLabel }}</span></dd>
          </div>
          <div>
            <dt class="visually-hidden">{{ zh ? '初始化方式' : 'Initialization' }}</dt>
            <dd>
              <Database :size="20" aria-hidden="true" />
              <span>{{ initializationSummaryLabel }}</span>
            </dd>
          </div>
        </dl>
      </section>
      <TrainingTaskRules v-if="step === 4 && selectedTaskType !== 'detection'" :task-type="selectedTaskType" :dataset-export="selectedTrainingDatasetExport" :workspace="selectedDatasetWorkspace">
        <template v-if="taskRuleField">
          <label class="field training-rule-parameter">
            <span>{{ localizeTrainingParameterLabel(taskRuleField) }}</span>
            <input
              :value="trainingModelParameterValues[taskRuleField.key] ?? ''"
              type="number"
              :min="taskRuleField.min"
              :max="taskRuleField.max"
              :step="taskRuleField.step"
              :disabled="taskRuleFieldDisabled"
              @input="emitModelParameterValue(taskRuleField.key, $event)"
              @blur="normalizeModelParameterNumber(taskRuleField, $event)"
            />
          </label>
          <p class="training-rule-hint" v-if="selectedTaskType === 'segmentation'">{{ locale.startsWith('zh') ? '掩码损失与边界框损失分别计算和配置。' : 'Mask and bounding-box loss are calculated and configured separately.' }}</p>
          <p class="training-rule-hint" v-else-if="!trainingAugmentationEnabled">{{ locale.startsWith('zh') ? '数据增强已关闭。可在高级参数中启用。' : 'Augmentation is off. Enable it in the advanced parameters.' }}</p>
        </template>
      </TrainingTaskRules>
      <div v-if="step === 4" class="training-standard-parameters field--wide">
        <section class="training-parameter-group">
          <h3>{{ locale.startsWith('zh') ? '基础参数' : 'Basic parameters' }}</h3>
          <p v-if="anomalyModelNotice" class="training-wizard__hint" role="note">{{ anomalyModelNotice }}</p>
          <div class="training-parameter-grid form-grid">
            <label class="field">
              <span>{{ t('modelOps.fields.outputModelName') }}</span>
              <input :value="outputModelLabel" :readonly="!!selectedOutputModel" maxlength="128" @input="emitString('update:outputModelName', $event)" />
            </label>
            <label v-if="hoistedTrainingModeField" class="field" data-anomaly-basic-training-mode>
              <span>{{ localizeTrainingParameterLabel(hoistedTrainingModeField) }}</span>
              <SelectField
                :model-value="trainingModelParameterValues[hoistedTrainingModeField.key] ?? 'unsupervised'"
                :options="localizeTrainingParameterOptions(hoistedTrainingModeField)"
                @update:model-value="$emit('update:trainingModelParameterValue', hoistedTrainingModeField.key, normalizeSelectValue($event))"
              />
            </label>
            <label v-if="hoistedCalibrationModeField" class="field" data-anomaly-basic-calibration-mode>
              <span>{{ localizeTrainingParameterLabel(hoistedCalibrationModeField) }}</span>
              <SelectField
                :model-value="trainingModelParameterValues[hoistedCalibrationModeField.key] ?? 'dataset'"
                :options="localizeTrainingParameterOptions(hoistedCalibrationModeField)"
                @update:model-value="$emit('update:trainingModelParameterValue', hoistedCalibrationModeField.key, normalizeSelectValue($event))"
              />
            </label>
            <label class="field">
              <span>{{ t('modelOps.fields.maxEpochs') }}<template v-if="fixedAnomalyEpochsHint">（{{ fixedAnomalyEpochsHint }}）</template></span>
              <input
                :value="fixedAnomalyEpochs ?? maxEpochs"
                type="number"
                min="1"
                step="1"
                :readonly="fixedAnomalyEpochs !== null"
                @input="fixedAnomalyEpochs === null && emitNumber('update:maxEpochs', $event)"
              />
            </label>
            <template v-if="isAnomalyTask">
              <label class="field" data-anomaly-input-mode>
                <span>{{ zh ? '图像处理方式' : 'Image processing' }}</span>
                <SelectField
                  :model-value="tiled ? 'true' : 'false'"
                  :options="[
                    { value: 'false', label: zh ? '整图缩放' : 'Resize whole image' },
                    { value: 'true', label: zh ? '滑窗切片' : 'Sliding windows' },
                  ]"
                  @update:model-value="setTiling($event)"
                />
              </label>
              <label class="field" data-anomaly-size-preset>
                <span>{{ zh ? '尺寸预设' : 'Size preset' }}</span>
                <SelectField :placeholder="zh ? '自定义尺寸' : 'Custom size'" :model-value="activePreset" :options="sizeOptions" @update:model-value="applySize" />
              </label>
              <label v-if="tiled" class="field" data-anomaly-overlap>
                <span>{{ zh ? '切片重叠比例' : 'Tile overlap' }}</span>
                <SelectField :placeholder="zh ? '自定义步长' : 'Custom stride'" :model-value="activeOverlap" :options="overlapOptions" @update:model-value="applyOverlap($event)" />
                <small>{{ tileSummary }}</small>
              </label>
            </template>
            <div class="field training-size">
              <span>{{ locale.startsWith('zh') ? '输入尺寸' : 'Input size' }}</span>
              <div>
                <input :aria-label="t('modelOps.fields.inputWidth')" :value="inputWidth" type="number" :min="inputSizeMin" max="8192" :step="inputSizeStep" @input="emitNumber('update:inputWidth', $event)" />
                <span aria-hidden="true">×</span>
                <input :aria-label="t('modelOps.fields.inputHeight')" :value="inputHeight" type="number" :min="inputSizeMin" max="8192" :step="inputSizeStep" @input="emitNumber('update:inputHeight', $event)" />
              </div>
            </div>
            <label class="field">
              <span>{{ t('modelOps.trainingParameters.device') }}</span>
              <SelectField
                :model-value="trainingDevice"
                :options="trainingDeviceOptions"
                @update:model-value="$emit('update:trainingDevice', normalizeSelectValue($event))"
              />
            </label>
          </div>
          <p v-if="anomalyVfmCpuNotice" class="training-wizard__hint" role="note" data-anomalyvfm-cpu-hint>{{ anomalyVfmCpuNotice }}</p>
        </section>
        <section class="training-parameter-group">
          <h3>{{ isAnomalyTask && !anomalyPrecision ? (zh ? '批次大小' : 'Batch size') : (zh ? '批次与精度' : 'Batch and precision') }}</h3>
          <div v-if="isAnomalyTask && selectedAnomalyModelType === 'efficient-ad'" class="training-parameter-grid form-grid">
            <label class="field" data-anomaly-efficientad-fixed-batch>
              <span>{{ t('modelOps.fields.batchSize') }}</span>
              <input :value="zh ? '1（EfficientAD 算法约束，单图蒸馏）' : '1 (Fixed by EfficientAD algorithm)'" type="text" readonly />
            </label>
          </div>
          <div v-else class="training-parameter-grid form-grid">
            <label class="field">
              <span>{{ t('modelOps.fields.batchMode') }}</span>
              <SelectField
                :model-value="batchMode"
                :options="batchModeOptions"
                @update:model-value="$emit('update:batchMode', normalizeSelectValue($event) === 'fixed' ? 'fixed' : 'auto')"
              />
            </label>
            <label v-if="batchMode === 'fixed'" class="field">
              <span>{{ t('modelOps.fields.batchSize') }}</span>
              <input :value="batchSize" type="number" min="1" step="1" @input="emitNumber('update:batchSize', $event)" />
            </label>
            <label v-if="batchMode === 'auto'" class="field">
              <span>{{ t('modelOps.fields.batchTargetMemoryFraction') }}</span>
              <span class="training-percent">
                <input :value="Math.round(batchTargetMemoryFraction * 100)" type="number" min="10" max="95" step="5" @input="emitNumber('update:batchTargetMemoryFraction', $event, 0.01)" />
                <span aria-hidden="true">%</span>
              </span>
            </label>
            <label v-if="anomalyPrecision" class="field" data-anomaly-precision>
              <span>{{ zh ? '训练精度' : 'Training precision' }}</span>
              <SelectField
                :model-value="anomalyPrecision"
                :options="anomalyPrecisionOptions"
                @update:model-value="setAnomalyPrecision"
              />
            </label>
            <label v-else-if="!isAnomalyTask" class="field">
              <span>{{ t('modelOps.fields.ampMode') }}</span>
              <SelectField
                :model-value="ampMode"
                :options="ampModeOptions"
                @update:model-value="$emit('update:ampMode', normalizeSelectValue($event))"
              />
            </label>
            <label v-if="!isAnomalyTask && ampMode !== 'disabled'" class="field">
              <span>{{ t('modelOps.fields.ampDtype') }}</span>
              <SelectField
                :model-value="ampDtype"
                :options="ampDtypeOptions"
                @update:model-value="$emit('update:ampDtype', normalizeSelectValue($event))"
              />
            </label>
            <label v-if="batchMode === 'auto'" class="field training-runtime-switch">
              <span>{{ t('modelOps.fields.batchRecoverOnOom') }}</span>
              <input
                type="checkbox"
                :checked="batchRecoverOnOom"
                @change="emitBoolean('update:batchRecoverOnOom', $event)"
              />
            </label>
            <label v-if="batchMode === 'auto' && batchRecoverOnOom" class="field">
              <span>{{ t('modelOps.fields.batchMaxOomRetries') }}</span>
              <input
                :value="batchMaxOomRetries"
                type="number"
                min="0"
                max="10"
                step="1"
                @input="emitNumber('update:batchMaxOomRetries', $event)"
              />
            </label>
          </div>
        </section>
        <section v-if="checkpointField || !isAnomalyTask" class="training-parameter-group">
          <h3>{{ locale.startsWith('zh') ? '保存设置' : 'Save settings' }}</h3>
          <div class="training-parameter-grid form-grid">
            <label v-if="checkpointField" class="field" data-checkpoint-selection>
              <span>{{ zh ? '保存权重' : 'Save weights' }}</span>
              <SelectField :model-value="checkpointSelection" :options="checkpointOptions"
                @update:model-value="$emit('update:trainingModelParameterValue', 'checkpoint_selection', normalizeSelectValue($event))" />
            </label>
            <label v-if="showValidationInterval" class="field">
              <span>{{ t('modelOps.fields.evaluationInterval') }}</span>
              <input :value="evaluationInterval" type="number" min="1" step="1" @input="emitNumber('update:evaluationInterval', $event)" />
            </label>
            <label v-if="!isAnomalyTask" class="field">
              <span>{{ t('modelOps.fields.checkpointInterval') }}</span>
              <input :value="checkpointInterval" type="number" min="1" step="1" @input="emitNumber('update:checkpointInterval', $event)" />
            </label>
          </div>
          <p v-if="checkpointField && checkpointSelection !== 'last'" class="training-wizard__hint">
            {{ checkpointSelection === 'pixel_f1'
              ? (zh ? '验证集需同时包含正常图和异常图，每张异常图需有区域标注。' : 'Validation requires normal images and annotated defects.')
              : (zh ? '独立验证集需同时包含正常图和异常图。' : 'Validation requires both normal and anomalous images.') }}
          </p>
        </section>
      </div>

      <details v-if="step === 4 && (advancedModelFields.length > 0 || trainingSupportsAugmentationToggle)" class="training-advanced field field--wide" :open="advancedOpen" @toggle="rememberAdvancedState">
      <summary>{{ isAnomalyTask ? (zh ? '高级参数（验证标定、滑窗切片与模型参数）' : 'Advanced parameters (calibration, tiling & model)') : (locale.startsWith('zh') ? '高级参数（数据增强、优化器等）' : 'Advanced parameters') }}</summary>
      <section v-if="advancedModelFields.length > 0" class="training-parameter-section field field--wide">
        <div class="training-parameter-section__header">
          <div>
            <h3>{{ trainingModelParameterSectionTitle }}</h3>
          </div>
        </div>
        <div class="form-grid training-parameter-grid">
          <label
            v-for="field in advancedModelFields"
            :key="field.key"
            class="field"
            :class="{
              'field--wide': field.wide,
              'field--disabled': isModelFieldDisabled(field),
            }"
          >
            <span>{{ localizeTrainingParameterLabel(field) }}</span>
            <SelectField
              v-if="field.inputKind === 'select'"
              :model-value="trainingModelParameterValues[field.key] ?? ''"
              :options="localizeTrainingParameterOptions(field)"
              :disabled="isModelFieldDisabled(field)"
              @update:model-value="$emit('update:trainingModelParameterValue', field.key, normalizeSelectValue($event))"
            />
            <input
              v-else
              :value="trainingModelParameterValues[field.key] ?? ''"
              :type="field.inputKind"
              :min="field.min"
              :max="field.max"
              :step="field.step"
              :placeholder="field.placeholder"
              :disabled="isModelFieldDisabled(field)"
              @input="emitModelParameterValue(field.key, $event)"
              @blur="normalizeModelParameterNumber(field, $event)"
            />
          </label>
        </div>
      </section>

      <section
        v-if="trainingSupportsAugmentationToggle"
        class="training-parameter-section field field--wide"
      >
        <div class="training-parameter-section__header">
          <div>
            <h3>{{ t('modelOps.trainingParameters.augmentation') }}</h3>
          </div>
          <label class="training-augmentation-switch">
            <input
              type="checkbox"
              :checked="trainingAugmentationEnabled"
              @change="emitBoolean('update:trainingAugmentationEnabled', $event)"
            />
            <span>{{ trainingAugmentationEnabled ? t('modelOps.trainingParameters.augmentationEnabled') : t('modelOps.trainingParameters.augmentationDisabled') }}</span>
          </label>
        </div>
        <div class="form-grid training-parameter-grid">
          <label
            v-for="field in advancedAugmentationFields"
            :key="field.key"
            class="field"
            :class="{
              'field--wide': field.wide,
              'field--disabled': isAugmentationFieldDisabled(field),
            }"
          >
            <span>{{ localizeTrainingParameterLabel(field) }}</span>
            <SelectField
              v-if="field.inputKind === 'select'"
              :model-value="trainingModelParameterValues[field.key] ?? ''"
              :options="localizeTrainingParameterOptions(field)"
              :disabled="isAugmentationFieldDisabled(field)"
              @update:model-value="$emit('update:trainingModelParameterValue', field.key, normalizeSelectValue($event))"
            />
            <input
              v-else
              :value="trainingModelParameterValues[field.key] ?? ''"
              :type="field.inputKind"
              :min="field.min"
              :max="field.max"
              :step="field.step"
              :placeholder="field.placeholder"
              :disabled="isAugmentationFieldDisabled(field)"
              @input="emitModelParameterValue(field.key, $event)"
              @blur="normalizeModelParameterNumber(field, $event)"
            />
          </label>
        </div>
      </section>
      </details>
      <div v-if="step === 5" class="training-review field--wide">
        <section v-for="(group, index) in reviewGroups" :key="group.step" class="training-review__card">
          <h3><component :is="group.icon" :size="18" aria-hidden="true" />{{ index + 1 }}. {{ group.title }}</h3>
          <Button v-if="!trainingSubmissionUncertain" variant="ghost" size="sm" type="button" :aria-label="`${locale.startsWith('zh') ? '编辑' : 'Edit'} ${group.title}`" :disabled="trainingSubmitting" @click="step = group.step">
            <Pencil :size="14" />{{ locale.startsWith('zh') ? '编辑' : 'Edit' }}
          </Button>
          <dl><div v-for="[label, value] in group.fields" :key="label"><dt>{{ label }}</dt><dd>{{ value }}</dd></div></dl>
          <p v-if="group.step === 1" class="training-review__initial">
            {{ zh ? '初始化' : 'Initialization' }} · {{ isAnomalyTask ? initializationSummaryLabel : (warmStartModelVersionId ? ([warmStartLabel, warmStartFileName].filter(Boolean).join(' · ') || '—') : (zh ? '从头训练' : 'From scratch')) }}
          </p>
        </section>
        <TrainingPreflightResults
          :checks="previewChecks" :loading="previewLoading" :passed="previewPassed" :error="configurationError || previewError"
          :warm-start="!!warmStartModelVersionId" :skipped-initialization-label="isAnomalyTask ? initializationSummaryLabel : undefined"
          :editable="!trainingSubmitting && !trainingSubmissionUncertain && !lastTrainingSubmission"
          :zh="zh" @retry="previewRetry++" @edit="step = $event"
        />
        <p v-if="validationSplitNote" class="training-wizard__hint">{{ validationSplitNote }}</p>
      </div>
    </div>
    <p v-if="stepError" class="training-wizard__error" role="alert">{{ stepError }}</p>
    <slot name="submission-result" />
    <TaskSubmissionNotice
      v-if="lastTrainingSubmission"
      :title="t('modelOps.messages.trainingSubmitted')"
      :identifier="lastTrainingSubmission.task_id"
      :detail-to="`/models/${selectedTaskType}/training-tasks/${lastTrainingSubmission.task_id}`"
    />
    <WizardFooter class="training-wizard__actions">
      <template #start>
        <Button v-if="step > 1" type="button" variant="secondary" :disabled="trainingSubmitting || trainingSubmissionUncertain" @click="step--; stepError = ''">{{ (zh ? '上一步：' : 'Previous: ') + stepLabels[step - 2] }}</Button>
        <Button type="button" variant="secondary" @click="$emit('cancel')">{{ trainingSubmissionUncertain ? (locale.startsWith('zh') ? '返回任务列表' : 'Back to tasks') : (locale.startsWith('zh') ? '取消' : 'Cancel') }}</Button>
      </template>
      <Button
        variant="primary"
        type="submit"
        :disabled="!canWriteTasks || trainingSubmitting || !!lastTrainingSubmission || trainingSubmissionUncertain || (step === 2 && !!selectedTrainingDatasetExport && !!selectionError) || (step === 5 && (!!configurationError || (previewTraining && !previewPassed)))"
        :loading="trainingSubmitting"
      >
        <Play v-if="step === 5" :size="16" />
        {{ step < 5 ? (zh ? '下一步：' : 'Next: ') + stepLabels[step] : trainingSubmitting ? t('modelOps.actions.submitting') : zh ? '开始训练' : 'Start training' }}
      </Button>
    </WizardFooter>
  </form>
</template>

<script setup lang="ts">
import { Box, Check, ChevronLeft, Database, FileText, History, Pencil, Play, Plus, Settings, Target } from '@lucide/vue'
import { evaluationTypes, modelTaskLabel } from '../model-evaluation-types'
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { RouterLink } from 'vue-router'

import { datasetFormatLabel } from '@/modules/datasets/dataset-workspace'
import type { DatasetExportSummary } from '@/modules/datasets/services/dataset.service'
import { datasetVersionPath, getDatasetWorkspace, type DatasetWorkspace } from '@/modules/datasets/services/dataset-workspace.service'
import { ApiError } from '@/shared/api/error'
import type {
  ModelTaskType,
  ModelTrainingPreflightCheck,
  ModelTrainingTaskSubmissionResponse,
  PlatformBaseModelSummary,
} from '../services/model.service'
import type {
  TrainingParameterField,
  TrainingParameterFieldOption,
  TrainingParameterValues,
} from '../training-parameter-support'
import {
  anomalyAmpMode,
  isTrainingAugmentationParameterDisabled,
  isTrainingModelParameterDisabled,
  normalizeTrainingParameterNumber,
} from '../training-parameter-support'
import { formatSystemDateTime } from '@/shared/formatters/date-time'
import Button from '@/shared/ui/components/Button.vue'
import WizardFooter from '@/shared/ui/components/WizardFooter.vue'
import SelectField from '@/shared/ui/components/Select.vue'
import TaskSubmissionNotice from '@/modules/tasks/components/TaskSubmissionNotice.vue'
import TrainingCategoryList from './TrainingCategoryList.vue'
import TrainingTaskRules from './TrainingTaskRules.vue'
import TrainingPreflightResults from './TrainingPreflightResults.vue'
import { modelDisplayName } from '../model-display-name'

type SelectValue = string | number | boolean | null
type UpdateNumberEvent =
  | 'update:maxEpochs'
  | 'update:batchSize'
  | 'update:batchTargetMemoryFraction'
  | 'update:batchMaxOomRetries'
  | 'update:evaluationInterval'
  | 'update:checkpointInterval'
  | 'update:inputWidth'
  | 'update:inputHeight'
type UpdateStringEvent =
  | 'update:outputModelName'
  | 'update:trainingDisplayName'
type UpdateBooleanEvent =
  | 'update:trainingAugmentationEnabled'
  | 'update:batchRecoverOnOom'

const props = defineProps<{
  selectedTaskType: ModelTaskType
  loading: boolean
  baseCatalog?: PlatformBaseModelSummary[]
  projectModels?: PlatformBaseModelSummary[]
  trainingSelectedModelSummary: PlatformBaseModelSummary | null
  selectedTrainingDatasetExport: DatasetExportSummary | null
  trainingDatasetExportsCount: number
  trainingDeviceOptions: TrainingParameterFieldOption[]
  outputModelName: string
  outputModelNameTaken?: boolean
  maxEpochs: number
  batchMode: 'auto' | 'fixed'
  batchSize: number
  batchTargetMemoryFraction: number
  batchRecoverOnOom: boolean
  batchMaxOomRetries: number
  trainingDevice: string
  evaluationInterval: number
  ampMode: 'auto' | 'enabled' | 'disabled'
  ampDtype: 'auto' | 'fp16' | 'bf16'
  checkpointInterval: number
  inputWidth: number
  inputHeight: number
  trainingDisplayName: string
  warmStartModelVersionId: string
  warmStartLabel?: string
  warmStartSource?: string
  warmStartFileName?: string
  warmStartFileStatus?: string
  trainingTaskSupportsWarmStart: boolean
  trainingModelParameterFields: TrainingParameterField[]
  trainingAugmentationParameterFields: TrainingParameterField[]
  trainingAugmentationEnabled: boolean
  trainingSupportsAugmentationToggle: boolean
  trainingModelParameterValues: TrainingParameterValues
  trainingModelParameterSectionTitle: string
  batchModeOptions: Array<{ label: string; value: string }>
  ampModeOptions: Array<{ label: string; value: string }>
  ampDtypeOptions: Array<{ label: string; value: string }>
  canWriteTasks: boolean
  trainingSubmitting: boolean
  previewTraining?: (signal: AbortSignal) => Promise<unknown>
  trainingSubmissionUncertain?: boolean
  configurationError?: string | null
  selectionError?: string | null
  lastTrainingSubmission: ModelTrainingTaskSubmissionResponse | null
}>()

const emit = defineEmits<{
  'view-training-tasks': []
  submit: []
  cancel: []
  'open-base-model-picker': []
  'open-training-weight-picker': []
  'open-training-dataset-export-picker': []
  'clear-training-warm-start': []
  'update:outputModelName': [value: string]
  'dataset-name-resolved': [name: string]
  'update:maxEpochs': [value: number]
  'update:batchMode': [value: 'auto' | 'fixed']
  'update:batchSize': [value: number]
  'update:batchTargetMemoryFraction': [value: number]
  'update:batchRecoverOnOom': [value: boolean]
  'update:batchMaxOomRetries': [value: number]
  'update:trainingDevice': [value: string]
  'update:evaluationInterval': [value: number]
  'update:ampMode': [value: string]
  'update:ampDtype': [value: string]
  'update:checkpointInterval': [value: number]
  'update:inputWidth': [value: number]
  'update:inputHeight': [value: number]
  'update:trainingDisplayName': [value: string]
  'update:trainingModelParameterValue': [key: string, value: string]
  'update:trainingAugmentationEnabled': [value: boolean]
}>()

const { t, locale } = useI18n()
const zh = computed(() => locale.value.startsWith('zh'))
const wizard = ref<HTMLFormElement | null>(null)
const isAnomalyTask = computed(() => props.selectedTaskType === 'anomaly')
const selectedAnomalyModelType = computed(() =>
  isAnomalyTask.value
    ? String(props.trainingSelectedModelSummary?.model_type ?? '').trim().toLowerCase()
    : '',
)
const anomalyPrecision = computed(() =>
  anomalyAmpMode(selectedAnomalyModelType.value, props.trainingDevice, props.ampMode, props.ampDtype),
)
const anomalyPrecisionOptions = computed(() => [
  { label: zh.value ? '自动' : 'Auto', value: 'auto' },
  { label: 'FP32', value: 'disabled' },
  ...(props.trainingDevice === 'cpu' ? [] : [{ label: zh.value ? 'BF16 混合精度' : 'BF16 mixed', value: 'enabled' }]),
])
function setAnomalyPrecision(value: SelectValue) {
  const mode = normalizeSelectValue(value)
  emit('update:ampMode', mode)
  emit('update:ampDtype', mode === 'enabled' ? 'bf16' : 'auto')
}
const selectedAnomalyModelScale = computed(() =>
  isAnomalyTask.value
    ? String(props.trainingSelectedModelSummary?.model_scale ?? '').trim().toLowerCase()
    : '',
)
const initializationSummaryLabel = computed(() => {
  if (isAnomalyTask.value) {
    return zh.value ? '本地预置骨干' : 'Local pretrained backbone'
  }
  return props.warmStartModelVersionId
    ? (props.warmStartLabel || props.warmStartSource || (zh.value ? '使用权重初始化' : 'Initialize from weights'))
    : (zh.value ? '从头训练' : 'From scratch')
})
const fixedAnomalyEpochs = computed<number | null>(() => {
  if (!isAnomalyTask.value) return null
  if (selectedAnomalyModelType.value === 'patchcore') return 1
  if (selectedAnomalyModelType.value === 'mh-patchcore') return 3
  if (selectedAnomalyModelType.value === 'anomalyvfm') return 1
  return null
})
const fixedAnomalyEpochsHint = computed(() => {
  if (selectedAnomalyModelType.value === 'patchcore') return zh.value ? '单次建库' : '1-pass build'
  if (selectedAnomalyModelType.value === 'mh-patchcore') return zh.value ? '3 阶段流式建库' : '3-pass streaming'
  if (selectedAnomalyModelType.value === 'anomalyvfm') return zh.value ? '零样本单遍标定，不训练权重' : 'Zero-shot 1-pass calibration'
  return ''
})
const checkpointField = computed(() => isAnomalyTask.value
  ? props.trainingModelParameterFields.find(field => field.key === 'checkpoint_selection')
  : undefined)
const checkpointSelection = computed(() => String(props.trainingModelParameterValues.checkpoint_selection || 'last'))
const checkpointOptions = computed(() => checkpointField.value ? localizeTrainingParameterOptions(checkpointField.value) : [])
const showValidationInterval = computed(() => !isAnomalyTask.value || !!anomalyPrecision.value || checkpointSelection.value !== 'last')
const hoistedTrainingModeField = computed(() =>
  isAnomalyTask.value && selectedAnomalyModelType.value === 'supersimplenet'
    ? props.trainingModelParameterFields.find(field => field.key === 'training_mode')
    : undefined,
)
const hoistedCalibrationModeField = computed(() =>
  isAnomalyTask.value && selectedAnomalyModelType.value === 'anomalyvfm'
    ? props.trainingModelParameterFields.find(field => field.key === 'calibration_mode')
    : undefined,
)
const ANOMALY_TILING_SUBFIELD_KEYS = new Set([
  'tiling_tile_width',
  'tiling_tile_height',
  'tiling_stride_width',
  'tiling_stride_height',
  'tiling_image_score_aggregation',
])
const inputSizeStep = computed(() => {
  const modelType = selectedAnomalyModelType.value
  if (modelType === 'dinomaly' || modelType === 'inp-former') return 14
  if (modelType === 'foundad') return selectedAnomalyModelScale.value === 'dinov3-base' ? 16 : 14
  if (modelType === 'anomalyvfm' || modelType === 'glass') return 16
  if (props.selectedTaskType === 'anomaly') return 1
  return 32
})
const tiled = computed(() => String(props.trainingModelParameterValues.tiling_enabled) === 'true')
const sizeOptions = computed(() => {
  const sizes = inputSizeStep.value === 14 ? [392, 518, 784, 1036] : [256, 512, 768, 1024]
  const labels = zh.value ? ['快速', '均衡', '精细', '高精度'] : ['Fast', 'Balanced', 'Fine', 'High resolution']
  return sizes.map((size, i) => ({ value: String(size), label: `${labels[i]} · ${size} × ${size}` }))
})
const activePreset = computed(() => props.inputWidth === props.inputHeight
  && sizeOptions.value.some(item => item.value === String(props.inputWidth)) ? String(props.inputWidth) : '')
const overlapOptions = [0, 15, 20, 25, 50].map(percent => ({ value: String(percent), label: percent + '%' }))
const tileDimensions = computed(() => {
  const params = props.trainingModelParameterValues
  const width = Number(params.tiling_tile_width || props.inputWidth)
  const height = Number(params.tiling_tile_height || props.inputHeight)
  const strideX = Number(params.tiling_stride_width || Math.max(32, Math.floor(width / 2)))
  const strideY = Number(params.tiling_stride_height || Math.max(32, Math.floor(height / 2)))
  return { width, height, strideX, strideY }
})
const tileSummary = computed(() => {
  const { width, height, strideX, strideY } = tileDimensions.value
  return `${width} × ${height} · ${zh.value ? '步长' : 'Stride'} ${strideX} × ${strideY}`
})
function strideFor(size: number, overlap: number) {
  return Math.max(32, Math.floor(size * (100 - overlap) / 100))
}
const activeOverlap = computed(() => {
  const { width, height, strideX, strideY } = tileDimensions.value
  return overlapOptions.find(({ value }) => strideFor(width, Number(value)) === strideX
    && strideFor(height, Number(value)) === strideY)?.value ?? ''
})
function applyOverlap(value: SelectValue, size?: number) {
  if (value == null || value === '') return
  const { width, height } = tileDimensions.value
  const params = props.trainingModelParameterValues
  const percent = Number(value)
  emit('update:trainingModelParameterValue', 'tiling_stride_width', String(strideFor(Number(params.tiling_tile_width || size || width), percent)))
  emit('update:trainingModelParameterValue', 'tiling_stride_height', String(strideFor(Number(params.tiling_tile_height || size || height), percent)))
}
function setTiling(value: SelectValue) {
  const params = props.trainingModelParameterValues
  if (String(value) === 'true' && !params.tiling_stride_width && !params.tiling_stride_height) {
    applyOverlap('20')
  }
  emit('update:trainingModelParameterValue', 'tiling_enabled', normalizeSelectValue(value))
}
function applySize(value: SelectValue) {
  if (!value) return
  const size = Number(value)
  if (activeOverlap.value && (tiled.value || props.trainingModelParameterValues.tiling_stride_width)) applyOverlap(activeOverlap.value, size)
  emit('update:inputWidth', size)
  emit('update:inputHeight', size)
}
const inputSizeMin = computed(() => {
  const modelType = selectedAnomalyModelType.value
  if (modelType === 'efficient-ad') return 256
  if (modelType === 'fre') return 64
  if (modelType === 'dinomaly' || modelType === 'inp-former') return 28
  if (modelType === 'foundad') return selectedAnomalyModelScale.value === 'dinov3-base' ? 32 : 28
  return 32
})
const anomalyModelNotice = computed(() => {
  if (props.selectedTaskType !== 'anomaly') return ''
  const modelType = selectedAnomalyModelType.value
  if (modelType === 'supersimplenet') {
    const mode = String(props.trainingModelParameterValues.training_mode ?? 'unsupervised')
    if (mode === 'supervised') {
      return zh.value
        ? 'SuperSimpleNet 监督模式要求 train 划分同时包含正常图和带像素掩膜的异常图。'
        : 'SuperSimpleNet supervised mode requires both normal images and pixel-masked anomaly images in train.'
    }
    return zh.value
      ? 'SuperSimpleNet 无监督模式使用正常图与特征空间 Perlin 噪声合成异常；可直接在此切换为监督模式。'
      : 'SuperSimpleNet unsupervised mode trains on normal images with Perlin feature synthesis; switch to supervised above.'
  }
  if (modelType === 'efficient-ad') {
    return zh.value
      ? 'EfficientAD 要求固定批大小 batch_size = 1 且输入最小边 ≥ 256（推荐 512×512）。'
      : 'EfficientAD requires fixed batch_size = 1 and minimum image side >= 256 (recommended 512x512).'
  }
  if (modelType === 'dinomaly') {
    return zh.value
      ? 'Dinomaly 要求输入宽高均为 14 的倍数（推荐 518×518），支持多 SKU 统一训练与上下文中心化选项。'
      : 'Dinomaly requires width and height divisible by 14 (recommended 518x518) and supports multi-SKU unified training.'
  }
  if (modelType === 'inp-former') {
    return zh.value
      ? 'INP-Former 要求输入宽高均为 14 的倍数（推荐 518×518），通过单图动态内生正常原型抵抗强光照波动与跨批次色差漂移。'
      : 'INP-Former requires width and height divisible by 14 (recommended 518x518) and uses intrinsic normal prototypes to resist lighting drift.'
  }
  if (modelType === 'fre') {
    return zh.value
      ? 'FRE（浅层绑定线性自编码器）适合无独立 GPU 的纯 CPU 工控机极速训练与推理，要求输入最小边 ≥ 64（推荐 512×512）。'
      : 'FRE (shallow tied linear autoencoder) is optimized for fast pure-CPU workstation training and inference (minimum side >= 64, recommended 512x512).'
  }
  if (modelType === 'foundad') {
    if (selectedAnomalyModelScale.value === 'dinov3-base') {
      return zh.value
        ? 'FoundAD (DINOv3-Base) 面向 1–8 张正常图少样本冷启动，要求输入宽高均为 16 的倍数（推荐 512×512），投影维度 pred_emb_dim 须为 12 的倍数（默认 384）。'
        : 'FoundAD (DINOv3-Base) targets 1–8 shot cold start; width/height must be divisible by 16 (recommended 512x512) and pred_emb_dim divisible by 12.'
    }
    return zh.value
      ? 'FoundAD 面向 1–8 张正常图少样本冷启动，要求输入宽高均为 14 的倍数（推荐 518×518），极少样本无验证集时自动启用防抽空标定保护。'
      : 'FoundAD targets 1–8 shot cold start; width/height must be divisible by 14 (recommended 518x518), with train-self calibration protection when val/test are empty.'
  }
  if (modelType === 'anomalyvfm') {
    return zh.value
      ? 'AnomalyVFM 为零样本视觉基础模型，不训练权重，仅执行 1 轮单遍标定即可发布；仅支持 PyTorch 直接部署，不支持 ONNX / OpenVINO / TensorRT 静态导出。'
      : 'AnomalyVFM is a zero-shot vision foundation model that runs a single calibration pass without weight training; PyTorch deployment only (no static export).'
  }
  if (modelType === 'glass') {
    return zh.value
      ? 'GLASS 结合全局梯度上升（GAS）与本地 DTD 纹理合成（LAS）输出精细缺陷边界，要求输入宽高均为 16 的倍数（推荐 512×512）。'
      : 'GLASS combines GAS and local DTD texture synthesis (LAS) for sharp defect boundaries; width/height must be divisible by 16 (recommended 512x512).'
  }
  if (modelType === 'patchcore' || modelType === 'mh-patchcore') {
    return zh.value
      ? '记忆库类异常模型仅需少量 epoch 即可建库（PatchCore 1 轮，MH-PatchCore 3 阶段流式建库），train 中异常样本会自动过滤。'
      : 'Memory-bank anomaly models build in a few epochs (PatchCore 1 pass, MH-PatchCore 3 streaming passes); train anomaly images are auto-filtered.'
  }
  return ''
})
const anomalyVfmCpuNotice = computed(() => {
  if (!isAnomalyTask.value || selectedAnomalyModelType.value !== 'anomalyvfm') return ''
  const selectedDevice = String(props.trainingDevice ?? '').trim().toLowerCase()
  const hasCudaOption = props.trainingDeviceOptions.some(option => String(option.value ?? '').trim().toLowerCase().startsWith('cuda'))
  if (selectedDevice === 'cpu' || (!selectedDevice && !hasCudaOption)) {
    return zh.value
      ? '提示：AnomalyVFM 在纯 CPU 上单图标定与推理耗时较长（仍允许提交执行），建议在配备 NVIDIA GPU 的设备上优先选择 CUDA。'
      : 'Note: AnomalyVFM calibration and inference are slow on CPU (submission is still allowed). Prefer CUDA when an NVIDIA GPU is available.'
  }
  return ''
})
const taskRuleField = computed(() => {
  if (props.selectedTaskType === 'segmentation') return props.trainingModelParameterFields.find(field => field.key === 'mask_loss_weight')
  if (props.selectedTaskType === 'obb') return props.trainingAugmentationParameterFields.find(field => field.key === 'degrees')
  return undefined
})
const taskRuleFieldDisabled = computed(() => {
  const field = taskRuleField.value
  if (!field) return false
  return props.selectedTaskType === 'obb' ? isAugmentationFieldDisabled(field) : isModelFieldDisabled(field)
})
const advancedModelFields = computed(() => {
  const tilingEnabled = String(props.trainingModelParameterValues.tiling_enabled ?? 'false') === 'true'
  return props.trainingModelParameterFields.filter((field) => {
    if (field === taskRuleField.value) return false
    if (field === hoistedTrainingModeField.value || field === checkpointField.value) return false
    if (field === hoistedCalibrationModeField.value) return false
    if (isAnomalyTask.value && field.key === 'tiling_enabled') return false
    if (isAnomalyTask.value && !tilingEnabled && ANOMALY_TILING_SUBFIELD_KEYS.has(field.key)) return false
    return true
  })
})
const advancedAugmentationFields = computed(() => props.trainingAugmentationParameterFields.filter(field => field !== taskRuleField.value))
const step = ref(1)
watch(step, () => wizard.value?.scrollIntoView?.({ block: 'start' }), { flush: 'post' })
const advancedOpen = ref(false)
function rememberAdvancedState(event: Event): void {
  advancedOpen.value = (event.currentTarget as HTMLDetailsElement).open
}
const stepError = ref('')
const previewLoading = ref(false)
const previewError = ref('')
const previewPassed = ref(false)
const previewRetry = ref(0)
const previewChecks = ref<ModelTrainingPreflightCheck[]>([])

function readPreviewChecks(value: unknown): ModelTrainingPreflightCheck[] {
  if (!value || typeof value !== 'object' || !('checks' in value) || !Array.isArray(value.checks)) return []
  return value.checks.filter((item): item is ModelTrainingPreflightCheck =>
    item && ['dataset_export', 'initialization', 'environment', 'output_model'].includes(item.check)
      && ['passed', 'failed', 'skipped', 'deferred'].includes(item.status)
      && (item.message === undefined || typeof item.message === 'string')
      && (item.missing_files === undefined || (Array.isArray(item.missing_files) && item.missing_files.every((name: unknown) => typeof name === 'string'))),
  )
}

watch(() => [
  step.value, props.configurationError, previewRetry.value, props.selectedTaskType,
  props.trainingSelectedModelSummary?.model_id, props.selectedTrainingDatasetExport?.dataset_export_id,
  props.selectedTrainingDatasetExport?.manifest_object_key, props.warmStartModelVersionId, props.outputModelName,
] as const, async ([currentStep, error], _previous, onCleanup) => {
  previewPassed.value = false
  previewError.value = ''
  previewChecks.value = []
  previewLoading.value = false
  if (currentStep !== 5 || error || !props.previewTraining) return
  const controller = new AbortController()
  onCleanup(() => controller.abort())
  previewLoading.value = true
  try {
    const result = await props.previewTraining(controller.signal)
    if (controller.signal.aborted) return
    previewChecks.value = readPreviewChecks(result)
    previewPassed.value = !previewChecks.value.some(check => check.status === 'failed')
    if (!previewPassed.value) previewError.value = locale.value.startsWith('zh') ? '训练检查失败' : 'Training check failed'
  } catch (cause) {
    if (controller.signal.aborted) return
    if (cause instanceof ApiError) previewChecks.value = readPreviewChecks(cause.details)
    previewError.value = cause instanceof Error ? cause.message : (locale.value.startsWith('zh') ? '训练检查失败' : 'Training check failed')
  } finally {
    if (!controller.signal.aborted) previewLoading.value = false
  }
})
const selectedDatasetWorkspace = ref<DatasetWorkspace | null>(null)
const selectedDatasetError = ref(false)
const datasetSourceRetry = ref(0)
const selectedDatasetName = computed(() => selectedDatasetWorkspace.value?.dataset?.display_name || props.selectedTrainingDatasetExport?.display_name || props.selectedTrainingDatasetExport?.dataset_id || props.selectedTrainingDatasetExport?.dataset_export_id || '—')
const selectedDatasetVersion = computed(() => selectedDatasetWorkspace.value?.version_number || props.selectedTrainingDatasetExport?.version_number || null)
const datasetVersionLabel = computed(() => selectedDatasetName.value + (selectedDatasetVersion.value ? ` · v${selectedDatasetVersion.value}` : ''))
const baseModelLabel = computed(() => {
  const model = props.trainingSelectedModelSummary
  if (model?.model_type && model.model_scale) return `${model.model_type.toUpperCase()}-${model.model_scale}`
  return model ? modelDisplayName(model) : t('modelOps.baseModelEmptyTitle')
})
const selectedOutputModelId = ref('')
const projectOutputModels = computed(() => (props.projectModels ?? []).filter(model => model.scope_kind === 'project'
  && (props.baseCatalog ?? []).some(base => base.model_type === model.model_type && base.model_scale === model.model_scale)))
const selectedOutputModel = computed(() => projectOutputModels.value.find(model => model.model_id === selectedOutputModelId.value))
const outputSelectionError = computed(() => {
  const model = selectedOutputModel.value
  const base = props.trainingSelectedModelSummary
  if (model && base && (model.model_type !== base.model_type || model.model_scale !== base.model_scale)) {
    return zh.value ? '请在基础模型对话框中选择与输出模型匹配的系列和规格。'
      : 'Choose a matching family and size in the base model dialog.'
  }
  if (selectedOutputModelId.value && !model && !props.loading) {
    return zh.value ? '所选输出模型已不可用，请重新选择。' : 'The selected output model is unavailable. Choose a model again.'
  }
  if (!selectedOutputModelId.value && props.outputModelNameTaken) {
    return zh.value ? '已有同名模型。请换个名称，或选择已有模型以登记新版本。'
      : 'A model with this name already exists. Enter another name or select the existing model to register a new version.'
  }
  return ''
})
const outputModelLabel = computed(() => selectedOutputModel.value ? modelDisplayName(selectedOutputModel.value) : props.outputModelName)
const outputModelOptions = computed(() => [
  { value: '', label: zh.value ? '新建模型' : 'New model' },
  ...projectOutputModels.value.map(model => ({ value: model.model_id, label: modelDisplayName(model) })),
])

function selectOutputModel(value: SelectValue): void {
  selectedOutputModelId.value = normalizeSelectValue(value)
  emit('update:outputModelName', selectedOutputModel.value?.model_name ?? '')
}
watch(() => props.selectedTaskType, () => {
  if (selectedOutputModelId.value) selectOutputModel('')
  step.value = 1
  stepError.value = ''
})
watch(() => selectedDatasetWorkspace.value?.dataset?.display_name || props.selectedTrainingDatasetExport?.display_name || '', name => {
  emit('dataset-name-resolved', name)
}, { immediate: true })
watch([() => props.selectedTrainingDatasetExport?.dataset_id, () => props.selectedTrainingDatasetExport?.dataset_version_id, datasetSourceRetry],
  async ([datasetId, versionId], _previous, onCleanup) => {
    selectedDatasetWorkspace.value = null
    selectedDatasetError.value = false
    if (!datasetId || !versionId) return
    const controller = new AbortController()
    onCleanup(() => controller.abort())
    try {
      const workspace = await getDatasetWorkspace(datasetId, versionId, controller.signal)
      if (!controller.signal.aborted) {
        if (workspace.dataset_id === datasetId && workspace.dataset_version_id === versionId) selectedDatasetWorkspace.value = workspace
        else selectedDatasetError.value = true
      }
    } catch { if (!controller.signal.aborted) selectedDatasetError.value = true }
  }, { immediate: true })
const stepLabels = computed(() => locale.value.startsWith('zh')
  ? ['任务与模型', '数据', '初始化', '参数', '检查']
  : ['Task and model', 'Data', 'Initialization', 'Parameters', 'Review'])
const exportSplits = computed(() => {
  const data = props.selectedTrainingDatasetExport
  const names = Array.isArray(data?.split_names) ? data.split_names : []
  const counts = data?.metadata?.split_counts
  const bySplit = counts && typeof counts === 'object' && !Array.isArray(counts) ? counts as Record<string, unknown> : {}
  const chinese = locale.value.startsWith('zh')
  return (['train', 'val', 'test'] as const).map((name, index) => {
    const count = bySplit[name]
    const value = typeof count === 'number' && Number.isSafeInteger(count) && count >= 0
      ? count.toLocaleString() : names.length && !names.includes(name) ? (chinese ? '未包含' : 'Not included') : '—'
    return { name, value, label: (chinese ? ['训练集', '验证集', '测试集'] : ['Training', 'Validation', 'Test'])[index] }
  })
})
const validationSplitNote = computed(() => {
  const splits = props.selectedTrainingDatasetExport?.split_names ?? []
  if (!splits.includes('val') || splits.includes('test')) return ''
  return zh.value ? '所选导出未包含 test，训练验证使用 val。' : 'The selected export has no test split. Training validation uses val.'
})
const reviewGroups = computed(() => {
  const chinese = locale.value.startsWith('zh')
  const text = (zh: string, en: string) => chinese ? zh : en
  const model = props.trainingSelectedModelSummary
  const device = props.trainingDeviceOptions.find(option => option.value === props.trainingDevice)?.label
  return [
    { step: 1, icon: Box, title: stepLabels.value[0], fields: [
      [text('训练任务名称', 'Task name'), props.trainingDisplayName || '—'],
      [text('基础模型', 'Base model'), model?.model_type ? `${model.model_type.toUpperCase()}-${model.model_scale}` : model?.model_name || '—'],
      [text('任务类型', 'Task type'), modelTaskLabel(props.selectedTaskType, chinese)],
      [text('输出到', 'Output model'), outputModelLabel.value],
    ] },
    { step: 2, icon: Database, title: stepLabels.value[1], fields: [
      [text('数据集', 'Dataset'), datasetVersionLabel.value],
      [text('数据划分', 'Splits'), exportSplits.value.map(split => `${split.name} ${split.value}`).join(' / ')],
      [text('类别数量', 'Classes'), props.selectedTrainingDatasetExport?.category_names?.length ?? '—'],
      [text('导出格式', 'Export format'), datasetFormatLabel(props.selectedTrainingDatasetExport?.format_id)],
    ] },
    { step: 4, icon: Settings, title: stepLabels.value[3], fields: isAnomalyTask.value
      ? [
          ...(hoistedTrainingModeField.value
            ? [[
                text('训练模式', 'Training mode'),
                String(props.trainingModelParameterValues.training_mode ?? 'unsupervised') === 'supervised'
                  ? text('监督（需带掩膜异常图）', 'Supervised')
                  : text('无监督（仅正常图）', 'Unsupervised'),
              ]]
            : []),
          ...(hoistedCalibrationModeField.value
            ? [[
                text('标定方式', 'Calibration mode'),
                String(props.trainingModelParameterValues.calibration_mode ?? 'dataset') === 'sigmoid_default'
                  ? text('原生 Sigmoid 默认标尺', 'Sigmoid default')
                  : text('按数据集单遍标定', 'Dataset 1-pass calibration'),
              ]]
            : []),
          [text('最大轮数', 'Epochs'), fixedAnomalyEpochs.value ?? props.maxEpochs],
          ...(['efficient-ad', 'patchcore'].includes(selectedAnomalyModelType.value) ? [[
            text('图像缩放', 'Image resizing'),
            props.trainingModelParameterValues.resize_mode === 'antialias'
              ? text('浮点抗锯齿', 'Float antialiasing') : text('双线性', 'Bilinear'),
          ]] : []),
          ...(anomalyPrecision.value ? [[
            text('训练精度', 'Training precision'),
            anomalyPrecisionOptions.value.find(option => option.value === anomalyPrecision.value)!.label,
          ]] : []),
          ...(checkpointField.value ? [[text('保存权重', 'Save weights'),
            checkpointOptions.value.find(option => option.value === checkpointSelection.value)?.label ?? '—']] : []),
          ...(showValidationInterval.value ? [[text('验证间隔（轮）', 'Validation interval'), props.evaluationInterval]] : []),
          [text('输入尺寸', 'Input size'), `${props.inputWidth} × ${props.inputHeight}`],
          [text('训练设备', 'Device'), device || props.trainingDevice || 'Auto'],
          [
            text('批大小策略', 'Batch size'),
            selectedAnomalyModelType.value === 'efficient-ad'
              ? text('固定 1（算法约束）', 'Fixed 1 (algorithm constraint)')
              : props.batchMode === 'auto'
                ? `AutoBatch · ${Math.round(props.batchTargetMemoryFraction * 100)}%`
                : props.batchSize,
          ],
          ...(selectedAnomalyModelType.value !== 'efficient-ad' && props.batchMode === 'auto' && props.batchRecoverOnOom
            ? [[text('首轮 OOM 重试', 'First-epoch OOM retries'), props.batchMaxOomRetries]]
            : []),
          ...(String(props.trainingModelParameterValues.tiling_enabled ?? 'false') === 'true'
            ? [[text('滑窗切片', 'Sliding windows'), tileSummary.value]]
            : []),
        ]
      : [
          [text('最大轮数', 'Epochs'), props.maxEpochs],
          [text('输入尺寸', 'Input size'), `${props.inputWidth} × ${props.inputHeight}`],
          [text('训练设备', 'Device'), device || props.trainingDevice || 'Auto'],
          [text('批大小策略', 'Batch size'), props.batchMode === 'auto' ? `AutoBatch · ${Math.round(props.batchTargetMemoryFraction * 100)}%` : props.batchSize],
          ['AMP', props.ampMode === 'disabled' ? text('关闭', 'Off') : (props.ampDtype === 'auto' ? t('modelOps.trainingParameters.ampDtypeAuto') : props.ampDtype.toUpperCase())],
          ...(props.batchRecoverOnOom ? [[text('首轮 OOM 重试', 'First-epoch OOM retries'), props.batchMaxOomRetries]] : []),
          [text('验证间隔（轮）', 'Validation interval'), props.evaluationInterval],
          [text('保存间隔（轮）', 'Checkpoint interval'), props.checkpointInterval],
        ] },
  ]
})

function submitStep(): void {
  stepError.value = ''
  if (step.value === 1 && (!props.outputModelName.trim() || !props.trainingSelectedModelSummary)) {
    stepError.value = locale.value.startsWith('zh') ? '请填写输出模型名称并选择模型。' : 'Enter an output model name and choose a model.'
    return
  }
  if (step.value === 1 && (props.loading || outputSelectionError.value)) return
  if (step.value === 4 && outputSelectionError.value) {
    stepError.value = outputSelectionError.value
    return
  }
  if (step.value === 2 && !props.selectedTrainingDatasetExport) {
    stepError.value = locale.value.startsWith('zh') ? '请选择训练数据集。' : 'Choose a training dataset.'
    return
  }
  if (step.value === 2 && props.selectionError) {
    return
  }
  if (step.value === 4 && checkpointField.value && checkpointSelection.value !== 'last') {
    if (!props.selectedTrainingDatasetExport?.split_names?.includes('val')) {
      stepError.value = zh.value ? '选择最佳权重需要独立的 val 验证集。' : 'Best checkpoint selection requires a validation split.'
      return
    }
    if (props.evaluationInterval >= props.maxEpochs) {
      stepError.value = zh.value ? '验证间隔应小于训练轮数，才能比较不同轮次。' : 'Set a validation interval shorter than training to compare epochs.'
      return
    }
  }
  if (step.value === 4 && props.configurationError) {
    stepError.value = props.configurationError
    return
  }
  if (step.value < 5) {
    step.value += 1
  } else if (!props.previewTraining || previewPassed.value) {
    emit('submit')
  }
}

function humanizeParameterToken(value: string): string {
  return value
    .replace(/_/g, ' ')
    .replace(/\b(hsv|nms|dfl|ema|giou|ce|cpu|gpu|rfdetr)\b/gi, (token) => token.toUpperCase())
    .replace(/^./, (character) => character.toUpperCase())
}

function localizeTrainingParameterLabel(field: TrainingParameterField): string {
  return locale.value === 'zh-CN' ? field.label : humanizeParameterToken(field.key)
}

function localizeTrainingParameterOptions(field: TrainingParameterField): TrainingParameterFieldOption[] {
  if (locale.value === 'zh-CN') return field.options ?? []
  const canonicalOptionLabels: Record<string, Record<string, string>> = {
    resize_mode: { linear: 'Bilinear', antialias: 'Float antialiasing' },
    checkpoint_selection: { last: 'Last epoch', image_auroc: 'Best image AUROC', pixel_f1: 'Best pixel F1' },
    optimizer: {
      auto: 'Auto',
      musgd: 'MuSGD',
      sgd: 'SGD',
      adamw: 'AdamW',
      adam: 'Adam',
      nadam: 'NAdam',
      radam: 'RAdam',
      rmsprop: 'RMSProp',
    },
    lr_scheduler: {
      step: 'Step',
      cosine: 'Cosine',
    },
  }
  return (field.options ?? []).map((option) => {
    if (option.value === 'true') return { ...option, label: t('modelOps.trainingParameters.enabled') }
    if (field.key === 'crop_mode' && option.value === 'none') {
      return { ...option, label: 'Center Crop' }
    }
    if (option.value === 'false' || option.value === 'none') return { ...option, label: t('modelOps.trainingParameters.disabled') }
    const canonicalLabel = canonicalOptionLabels[field.key]?.[option.value]
    if (canonicalLabel) return { ...option, label: canonicalLabel }
    return { ...option, label: humanizeParameterToken(option.value) }
  })
}

function isAugmentationFieldDisabled(field: TrainingParameterField): boolean {
  return isTrainingAugmentationParameterDisabled(
    field,
    props.trainingModelParameterValues,
    props.trainingAugmentationEnabled,
  )
}

function isModelFieldDisabled(field: TrainingParameterField): boolean {
  return isTrainingModelParameterDisabled(field, props.trainingModelParameterValues)
}

function normalizeSelectValue(value: SelectValue): string {
  return typeof value === 'string' ? value : String(value ?? '')
}

function getInputValue(event: Event): string {
  const input = event.target
  return input instanceof HTMLInputElement ? input.value : ''
}

function emitString(eventName: UpdateStringEvent, event: Event): void {
  const value = getInputValue(event)
  if (eventName === 'update:outputModelName') {
    emit('update:outputModelName', value)
    return
  }
  emit('update:trainingDisplayName', value)
}

function emitNumber(eventName: UpdateNumberEvent, event: Event, multiplier = 1): void {
  const value = Number(getInputValue(event))
  const normalizedValue = Number.isFinite(value) ? value * multiplier : 0
  if (eventName === 'update:maxEpochs') {
    emit('update:maxEpochs', normalizedValue)
    return
  }
  if (eventName === 'update:batchSize') {
    emit('update:batchSize', normalizedValue)
    return
  }
  if (eventName === 'update:batchTargetMemoryFraction') {
    emit('update:batchTargetMemoryFraction', normalizedValue)
    return
  }
  if (eventName === 'update:batchMaxOomRetries') {
    emit('update:batchMaxOomRetries', normalizedValue)
    return
  }
  if (eventName === 'update:evaluationInterval') {
    emit('update:evaluationInterval', normalizedValue)
    return
  }
  if (eventName === 'update:checkpointInterval') {
    emit('update:checkpointInterval', normalizedValue)
    return
  }
  if (eventName === 'update:inputWidth') {
    emit('update:inputWidth', normalizedValue)
    return
  }
  emit('update:inputHeight', normalizedValue)
}

function emitBoolean(eventName: UpdateBooleanEvent, event: Event): void {
  const input = event.target
  const value = input instanceof HTMLInputElement && input.checked
  if (eventName === 'update:batchRecoverOnOom') {
    emit('update:batchRecoverOnOom', value)
    return
  }
  emit('update:trainingAugmentationEnabled', value)
}

function emitModelParameterValue(key: string, event: Event): void {
  emit('update:trainingModelParameterValue', key, getInputValue(event))
}

function normalizeModelParameterNumber(
  field: TrainingParameterField,
  event: Event,
): void {
  const normalizedValue = normalizeTrainingParameterNumber(
    field,
    getInputValue(event),
  )
  emit('update:trainingModelParameterValue', field.key, normalizedValue)
}
</script>

<style scoped>
.training-retry { border:0; padding:0; background:none; color:var(--am-brand-primary); cursor:pointer; font:inherit; }
.training-stage-panel { min-width:0; border:1px solid var(--am-border); border-radius:8px; background:var(--am-surface); }
.training-stage-section,.training-stage-data { display:grid; min-width:0; gap:12px; }
.training-stage-section { padding:16px 18px; }
.training-stage-section + .training-stage-section { border-block-start:1px solid var(--am-border); }
.training-stage-section h3 { margin:0; font-size:16px; }
.training-field-row { display:grid; grid-template-columns:minmax(105px, 145px) minmax(0, 1fr); gap:10px; align-items:center; min-width:0; max-width:720px; }
.training-field-row > input,.training-counted-input input { width:100%; min-width:0; min-height:36px; padding:6px 10px; border:1px solid var(--am-border-strong); border-radius:6px; background:var(--am-input); color:var(--am-text); }
.training-field-row :deep(.ui-select) { min-width:0; width:100%; }
.training-counted-input { position:relative; min-width:0; }
.training-counted-input input { padding-inline-end:66px; }
.training-counted-input small { position:absolute; inset-inline-end:12px; inset-block-start:50%; transform:translateY(-50%); color:var(--am-text-muted); pointer-events:none; }
.training-output-choice,.training-selection-strip { display:flex; align-items:center; flex-wrap:wrap; min-width:0; gap:8px 14px; }
.training-output-choice :deep(.ui-select) { flex:1 1 180px; }
.training-selection-strip { padding:10px 14px; border:1px solid var(--am-border); border-radius:6px; background:var(--am-surface); color:var(--am-text); }
.training-selection-strip.is-selected { background:var(--am-surface-soft); }
.training-selection-strip strong { overflow-wrap:anywhere; }
.training-selection-strip > .ui-button { margin-inline-start:auto; }
.training-selection-strip__state { min-width:0; color:var(--am-text-muted); overflow-wrap:anywhere; }
.training-export-record table { table-layout:fixed; }
.training-export-record :is(th,td) { white-space:normal; overflow-wrap:anywhere; }
.training-export-record__links a + a { margin-inline-start:10px; }
.training-export-record__links a,.training-wizard__hint a { color:var(--am-action-primary-strong); white-space:nowrap; }
.training-splits__heading { display:flex; align-items:baseline; flex-wrap:wrap; gap:12px; }
.training-splits__heading h3 { margin:0; }
.training-splits__heading span, .training-splits__counts span { color:var(--am-text-muted); }
.training-splits__counts { display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:12px; }
.training-splits__counts div { display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:8px; padding-right:12px; }
.training-splits__counts div:not(:last-child) { border-right:1px solid var(--am-border); }
@media (max-width:760px) {
  .training-splits__counts { grid-template-columns:repeat(2,minmax(0,1fr)); }
  .training-splits__counts div:not(:last-child) { border-right:0; }
}
.training-wizard { display:flex; flex-direction:column; gap:16px; min-width:0; scroll-margin-block-start:22px; }
.training-wizard__heading { display: flex; align-items: center; gap: 12px; }
.training-wizard__heading { flex-wrap: wrap; }
.training-wizard__heading :deep(.submission-resolution--warning) { flex: 0 1 auto; margin: 0 0 0 auto; }
.training-wizard__heading > span { padding-inline-start:12px; border-inline-start:1px solid var(--am-border); }
.training-wizard__title { margin:0; font-size:clamp(23px,2.3vw,30px); }
.training-wizard__steps { display: flex; align-items: center; padding: 0; margin: 0; list-style: none; }
.training-wizard__steps li { display: flex; align-items: center; gap: 10px; flex: 1; min-width: 0; color: var(--am-text-muted); }
.training-wizard__steps li:not(:last-child)::after { content: ''; height: 1px; background: var(--am-border); flex: 1; margin: 0 12px; }
.training-wizard__steps li span { display: grid; place-items: center; width: 36px; height: 36px; flex: none; border: 1px solid var(--am-border); border-radius: 50%; background: var(--am-surface); }
.training-wizard__steps li strong { white-space: nowrap; font-weight: 500; }
.training-wizard__steps li.is-current, .training-wizard__steps li.is-complete { color: var(--am-text); }
.training-wizard__steps li.is-current span { color: white; background: var(--am-action-primary); border-color: var(--am-action-primary); }
.training-wizard__steps li.is-complete span { color:var(--am-action-primary-strong); border-color:var(--am-action-primary); }
.training-wizard__steps li.is-complete::after { background:var(--am-action-primary); }
.training-wizard__actions { position:sticky; inset-block-end:0; z-index:1; margin-block-start:auto; box-shadow:0 22px var(--am-page); }
.training-wizard__hint { color: var(--am-text-muted); margin: 0; }
.training-wizard__error { color: var(--am-danger, #d62d2d); margin: 0; }
.training-parameter-summary { min-width:0; padding:16px 20px; border:1px solid var(--am-border); border-radius:8px; background:var(--am-surface); }
.training-parameter-summary dl { display:grid; grid-template-columns:minmax(0,1fr) minmax(0,0.85fr) minmax(0,1.3fr) minmax(0,1fr); align-items:center; gap:12px 22px; max-width:1040px; margin:0; }
.training-parameter-summary dl > div { min-width:0; }
.training-parameter-summary dl > div:not(:first-child) { padding-inline-start:22px; border-inline-start:1px solid var(--am-border); }
.training-parameter-summary dd { display:flex; align-items:center; gap:10px; margin:0; overflow-wrap:anywhere; }
.training-parameter-summary dd svg { flex:none; color:var(--am-text-muted); }
@media (max-width: 760px) {
  .training-parameter-summary dl { grid-template-columns:repeat(2,minmax(0,1fr)); }
  .training-parameter-summary dl > div:nth-child(odd) { padding-inline-start:0; border-inline-start:0; }
}
@media (max-width: 440px) {
  .training-parameter-summary dl { grid-template-columns:minmax(0,1fr); }
  .training-parameter-summary dl > div:nth-child(n) { padding-inline-start:0; border-inline-start:0; }
}
.training-rule-parameter.field { display:grid; grid-template-columns:minmax(min(124px, 42%), 39%) minmax(0, 1fr); align-items:center; gap:8px; min-width:0; width:calc((100% - 24px) / 2); }
.training-rule-parameter input { min-width:0; width:100%; }
@media (max-width: 760px) { .training-rule-parameter.field { width:100%; } }
.training-rule-hint { margin:0; color:var(--am-text-muted); }
.training-standard-parameters { min-width:0; border:1px solid var(--am-border); border-radius:8px; background:var(--am-surface); }
.training-parameter-group { padding:12px 16px; }
.training-parameter-group + .training-parameter-group { border-top:1px solid var(--am-border); }
.training-parameter-group h3 { margin:0 0 10px; font-size:15px; }
.training-parameter-grid.form-grid { grid-template-columns:repeat(2, minmax(0, 1fr)); gap:8px 24px; }
.training-parameter-grid > .field { grid-template-columns:minmax(min(124px, 42%), 39%) minmax(0, 1fr); align-items:center; gap:8px; min-width:0; }
.training-parameter-grid > .field > span:first-child { min-width:0; overflow-wrap:anywhere; }
.training-parameter-grid input:not([type='checkbox']),
.training-parameter-grid :deep(.ui-select) { width:100%; min-width:0; }
.training-parameter-group .training-runtime-switch input { justify-self:start; }
.training-size > div, .training-percent { display:flex; align-items:center; gap:8px; min-width:0; }
@media (max-width: 760px) { .training-parameter-grid.form-grid { grid-template-columns:minmax(0, 1fr); } }
.training-initialization { display:grid; gap:12px; min-width:0; }
.training-choice { display:flex; gap:14px; align-items:flex-start; min-width:0; padding:16px; border:1px solid var(--am-border); border-radius:8px; background:var(--am-surface); }
.training-choice.is-selected { border-color:var(--am-action-primary); }
.training-choice--resume > svg { color:var(--am-text-muted); flex:none; margin-block-start:4px; }
.training-choice input { accent-color: var(--am-action-primary); margin-top: 4px; }
.training-choice > span,.training-choice__content { display:grid; gap:8px; min-width:0; overflow-wrap:anywhere; }
.training-choice__content { flex:1; }
.training-choice__heading { display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:8px; }
.training-choice small { color: var(--am-text-muted); }
.training-weight-summary { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:10px 16px; margin:6px 0; }
.training-weight-summary > div { display:grid; grid-template-columns:minmax(84px,28%) 1fr; gap:8px; min-width:0; }
.training-weight-summary dt { color:var(--am-text-muted); }
.training-weight-summary dd { margin:0; min-width:0; overflow-wrap:anywhere; }
.training-weight-summary small { margin-inline-start:6px; }
@media (max-width:680px) { .training-weight-summary { grid-template-columns:1fr; } }
.training-review { display:grid; gap:10px; min-width:0; }
.training-review__card { display:grid; grid-template-columns:1fr auto; align-items:center; padding:11px 14px; gap:10px; border:1px solid var(--am-border); border-radius:8px; background:var(--am-surface); min-width:0; }
.training-review__card h3 { display:flex; align-items:center; gap:8px; margin:0; font-size:15px; }
.training-review dl { grid-column:1 / -1; display:grid; grid-template-columns:repeat(auto-fit,minmax(136px,1fr)); gap:10px; margin:0; }
.training-review dl > div { min-width:0; padding:0 10px; border-inline-start:1px solid var(--am-border); }
.training-review dt { color: var(--am-text-muted); }
.training-review dd { margin: 6px 0 0; overflow-wrap: anywhere; }
.training-review__initial { grid-column:1 / -1; margin:0; }
.training-review__initial { padding:9px 10px; border-radius:5px; background:var(--am-surface-soft); overflow-wrap:anywhere; }
.training-advanced { border: 1px solid var(--am-border); border-radius: 8px; background: var(--am-surface); }
.training-advanced summary { padding: 14px 16px; cursor: pointer; font-weight: 600; }
.training-advanced .training-parameter-section { border: 0; border-top: 1px solid var(--am-border); border-radius: 0; }
.model-ops-form,
.model-ops-form__grid {
  align-content: start;
}

.training-parameter-section {
  display: grid;
  gap: 10px;
  padding: 12px 16px;
  border: 1px solid var(--am-border);
  border-radius: 12px;
  background: var(--am-surface);
}

.training-parameter-section__header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.training-parameter-section__header h3 {
  margin: 0;
  font-size: 15px;
}

.training-parameter-section__description {
  margin: 0;
  color: var(--am-text-muted);
  font-size: 13px;
  line-height: 1.6;
}

.training-parameter-grid {
  align-content: start;
}

.training-advanced .field--disabled > span {
  color: var(--am-text-disabled);
}

.training-augmentation-switch {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  min-height: 34px;
  padding: 0 12px;
  border: 1px solid var(--am-border);
  border-radius: 999px;
  background: var(--am-surface-soft);
  color: var(--am-text);
  font-size: 13px;
  font-weight: 700;
  cursor: pointer;
}

.training-augmentation-switch input {
  width: 16px;
  height: 16px;
  accent-color: var(--am-action-primary);
}

.training-runtime-switch {
  grid-template-columns: minmax(0, 1fr) auto;
  align-items: center;
}

.training-runtime-switch input {
  width: 18px;
  height: 18px;
  min-height: 18px;
  max-height: 18px;
  margin: 0;
  accent-color: var(--am-action-primary);
  cursor: pointer;
}

@media (max-width: 900px) {
  .training-parameter-section__header { flex-direction:column; align-items:flex-start; }
}
@media (max-width:600px) {
  .training-wizard__steps { flex-wrap:wrap; gap:10px; }
  .training-wizard__steps li { flex:none; }
  .training-wizard__steps li::after { display:none; }
}
</style>
