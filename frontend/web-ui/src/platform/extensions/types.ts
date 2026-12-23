import type { NodeDefinition } from '@/workflows/workflow-editor/types'
import type { DeviceMaintenance } from '@/workflows/workflow-editor/parameters/trusted-device-actions'
import type {
  ContributionKind, HostCapability, PageCapability, PanelCapability,
} from '../../../../../sdks/node/python/src/amvar_node_sdk/workbench'
export type {
  AppWidgetSnapshot, CloudSelection, CommitResult, Context, PreviewResult, ContributionKind, ExtensionModule, Host, HostCapability, PageCapability, PanelCapability,
  MeasurementResourceDocument, MeasurementResourceReference, PanelHandle, Snapshot, View, ViewFactory, ViewPatch,
} from '../../../../../sdks/node/python/src/amvar_node_sdk/workbench'

export interface ExtensionAsset {
  key: 'entry' | 'style'
  file: string
  mediaType: 'text/javascript' | 'text/css'
  size: number
  sha256: string
}

interface Contribution {
  kind: ContributionKind
  nodeType: string
  parameter?: string
  exportId: string
}

interface ExtensionPage {
  id: string
  title: string
  group?: string
  scopes: string[]
  exportId?: string
  open?: PageCapability
  panel?: PanelCapability
  options: Record<string, unknown>
}

export interface ExtensionManifest {
  format_id: 'amvision.node-pack-ui.v1'
  id: string
  version: string
  workbenchApi: string
  hostCapabilities: HostCapability[]
  assets: ExtensionAsset[]
  contributions: Contribution[]
  pages: ExtensionPage[]
  maintenance?: DeviceMaintenance & { nodeType: string }
}

export interface InstalledExtension {
  activation: number
  ui_digest: string
  backend_digest: string
  extension: ExtensionManifest
}

export interface ExtensionCatalog {
  generation: number
  revision: string
  authorization: string
  nodes: NodeDefinition[]
  extensions: Record<string, InstalledExtension>
}

export interface ExtensionPageView {
  id: string
  title: string
  group?: string
  packId: string
  scopes: string[]
}

/** key 只在该视图的身份发生变化时更新。禁止用全局代次作为组件 key。 */
export interface ExtensionBinding {
  readonly key: string
  readonly packId: string
  readonly uiDigest: string
  readonly backendDigest: string
  readonly kind: ContributionKind | 'page'
  readonly exportId: string
  readonly nodeType?: string
  readonly parameter?: string
  readonly pageId?: string
  readonly page?: ExtensionPage
}

export interface ExtensionStatus {
  state: 'idle' | 'loading' | 'ready' | 'error' | 'blocked'
  message: string
  elapsedMs: number
  stage?: 'verify' | 'load' | 'mount' | 'update' | 'dispose'
  timings?: Partial<Record<'verify' | 'load' | 'mount' | 'update' | 'dispose', number>>
}
