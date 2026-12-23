/** amvar 工作台 API v1。作者项目只依赖这份声明，不从工作台导入代码。 */
export type ContributionKind = 'parameterEditor' | 'inspector' | 'previewReview' | 'previewDisplay' | 'resultView' | 'appWidget'
export type PageCapability = 'models.deployments.open' | 'workflows.editor.open' | 'tasks.detail.open'
export type PanelCapability = 'deployments.select' | 'resources.select' | 'images.view' | 'roi.edit' | 'tasks.progress'
export type PreviewAction = 'preview.start' | 'preview.cancel' | 'preview.control'
export type HostCapability = PageCapability | PanelCapability | PreviewAction | 'resources.read' | 'widget.send'
export type Snapshot = Readonly<Record<string, unknown>>
export type ViewPatch = { set?: Record<string, unknown>; unset?: string[] }

/** 参数控件和节点检查器共用的只读数据。expected 只能用于本次视图的参数版本核对。 */
export type EditorSnapshot = Snapshot & {
  /** 当前成功预览中与节点端口关联的显示摘要，不含点云数据。 */
  readonly cloudDisplays?: readonly CloudDisplay[]
  readonly cloudInputs?: readonly string[]
  readonly cloudRunId?: string
  readonly expected: string
  readonly projectId: string
  readonly applicationId: string
  /** 仅在本编辑页内有效，重新导入或替换文档时改变，同一次编辑中热更界面时保持。 */
  readonly documentId: string
  readonly nodeId: string
  readonly nodeType: string
  readonly parameter?: string
  readonly parameters: Snapshot
  readonly schema?: Snapshot
  readonly readonly: boolean
  readonly upstream: Readonly<Record<string, readonly Snapshot[]>>
  readonly previewControlFields: readonly string[]
  readonly preview: (Snapshot & { readonly runId: string; readonly state: string; readonly imageSrc?: string; readonly frame?: Snapshot }) | null
}
export interface CloudDisplay {
  readonly id: string
  readonly label: string
  readonly projectId: string
  readonly payload: Snapshot
  readonly sourceNodeId?: string
  readonly sourcePort?: string
}
export interface CloudPanel {
  update(options: Snapshot): void
  dispose(): void
}
export type CloudSelection = 'candidate' | 'roi-change' | 'feature-selection' | 'arc-change'
export type CommitResult =
  | { status: 'applied' | 'unchanged'; expected: string; changed: readonly string[] }
  | { status: 'conflict'; expected?: string }
  | { status: 'invalid'; message: string }
  | { status: 'readonly' }

/** 未收到回执时不重发。accepted 只表示受理，实际参数以预览回读为准。 */
export type PreviewResult =
  | { status: 'accepted'; runId: string }
  | { status: 'accepted'; revision: number }
  | { status: 'unknown'; requestId: string }
  | { status: 'busy' | 'cancelling' | 'cancelled' | 'invalid' | 'conflict' | 'forbidden' }
export type PreviewStart = ViewPatch & { expected: string }
export type PreviewControl = { runId: string; revision: number; parameters: Record<string, boolean | number | string> }
export type PreviewCancel = { runId: string }

export type PageResult = {
  status: 'opened' | 'cancelled' | 'forbidden' | 'missing' | 'conflict' | 'unsupported' | 'invalid'
}

/** 面板的 DOM、事件和取消流程由宿主管理。关闭视图时宿主还会统一撤销。 */
export interface PanelHandle {
  update(options: Record<string, unknown>): Promise<void>
  cancel(): void
  dispose(): void
  readonly result: Promise<Record<string, unknown>>
}

/** 工作台 API 1.2。计量资源由当前项目、版本、种类和摘要共同标识。 */
export interface MeasurementResourceReference {
  project_id: string
  resource_id: string
  version: number
  sha256: string
  kind: 'planar-calibration' | 'localization-template' | 'point-cloud'
}
export interface MeasurementResourceDocument {
  reference: MeasurementResourceReference
  name: string
  content: {
    format_id?: 'amvision.measurement-resource.v1'
    kind: MeasurementResourceReference['kind']
    calibration: Record<string, unknown> | null
    template: { reference_id: string; image_width: number; image_height: number; template_roi: [number, number, number, number]; anchor: [number, number]; image_sha256: string } | null
    point_cloud?: { representation: string; point_count: number; spatial: { length_unit: string | null; frame_id: string }; fields: {name: string; dtype: string; components: number}[]; [key: string]: unknown } | null
  }
  created_at: string
}

/** 工作台 1.2。现场控件只接收本节点参数和最近一次有效输出。 */
export type AppWidgetSnapshot = Snapshot & {
  readonly projectId: string
  readonly nodeId: string
  readonly nodeType: string
  readonly title: string
  readonly parameters: Snapshot
  readonly readonly: boolean
  readonly busy: boolean
  readonly sent: boolean
  readonly value: string | number | boolean | null
}

export interface Host {
  /** 仅在获授权的交互控件中提供。等待本次执行成功，不自动重试。 */
  sendValue?(value: string | number | boolean): Promise<void>
  /** 需声明 resources.read，仅返回当前项目可用的资源版本。 */
  listMeasurementResources(signal?: AbortSignal): Promise<MeasurementResourceDocument[]>
  readMeasurementResource(reference: MeasurementResourceReference, signal?: AbortSignal): Promise<MeasurementResourceDocument>
  /** 只读取定位模板图片，调用方负责撤销自行创建的对象 URL。 */
  readMeasurementResourceImage(reference: MeasurementResourceReference, signal?: AbortSignal): Promise<Blob>
  /** 仅在点云编辑器中提供，宿主按本次显示 ID 解析点云。 */
  mountCloudPreview?(slot: HTMLElement, displayId: string, event: (name: CloudSelection, data: Snapshot) => void): CloudPanel
  openPage(capability: PageCapability, options: Record<string, unknown>): Promise<PageResult>
  mountPanel(capability: PanelCapability, slot: HTMLElement, options: Record<string, unknown>): Promise<PanelHandle>
  /** 仅提交一次参数编辑，不保存工作流、不执行预览。 */
  commit(expected: string, patch: ViewPatch): Promise<CommitResult>
  /** 只调用当前扩展点显式提供的动作。 */
  action(name: PreviewAction, payload?: unknown): Promise<PreviewResult>
  /** 用于离开独立页面时提示未保存的本地输入。 */
  setDirty(value: boolean): void
  /** 同一项目、应用、视图和后端内容可以恢复同一格式的未提交输入。 */
  readDraft(schema: string): Snapshot | null
  /** 仅保留在本标签页内存。传 null 删除，不提交参数，不写磁盘。 */
  writeDraft(schema: string, value: Snapshot | null): boolean
}

export interface Context {
  readonly packId: string
  readonly projectId: string
  readonly exportId: string
  readonly kind: ContributionKind | 'page'
  readonly capabilities: readonly HostCapability[]
  readonly signal: AbortSignal
  readonly snapshot: Snapshot
  readonly host: Readonly<Host>
}

/** 首次挂载后宿主调用一次 update，后续串行更新，撤销时先中止 signal 再执行 dispose。 */
export interface View {
  update(snapshot: Snapshot): void | Promise<void>
  dispose(): void | Promise<void>
}
export type ViewFactory = (root: HTMLElement, context: Context) => View | Promise<View>
export interface ExtensionModule {
  readonly apiMajor: 1
  readonly views: Readonly<Record<string, ViewFactory>>
}
