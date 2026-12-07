import { parsePaginationHeaders, type PaginatedResult, type PaginationMeta } from '@/shared/api/pagination'
import { apiRequestWithHeaders } from '@/shared/api/http-client'
import {
  getWorkflowApplication,
  listWorkflowAppVersions,
  saveWorkflowApplication,
} from './workflow-application.service'
import { getWorkflowTemplate } from './workflow-template.service'
import { listWorkflowAppRuntimes } from './workflow-runtime.service'
import type {
  FlowApplication,
  WorkflowApplicationDocument,
  WorkflowApplicationSummary,
  WorkflowAppRuntime,
  WorkflowAppVersion,
  WorkflowGraphTemplate,
  WorkflowTemplateDocument,
} from '../types'

export interface WorkflowAppSummary {
  application: WorkflowApplicationSummary
  runtimes: WorkflowAppRuntime[]
  primaryRuntime: WorkflowAppRuntime | null
  latestVersion: WorkflowAppVersion | null
  triggerCount: number
}

export interface WorkflowAppDocument {
  applicationDocument: WorkflowApplicationDocument
  graphDocument: WorkflowTemplateDocument
  runtimes: WorkflowAppRuntime[]
  primaryRuntime: WorkflowAppRuntime | null
  versions: WorkflowAppVersion[]
  versionPagination: PaginationMeta
  latestVersion: WorkflowAppVersion | null
}

export interface WorkflowAppListResult extends PaginatedResult<WorkflowAppSummary> {
  runtimes: WorkflowAppRuntime[]
}

export interface WorkflowAppSaveInput {
  projectId: string
  application: FlowApplication
  template: WorkflowGraphTemplate
}

export interface WorkflowAppSaveResult {
  applicationDocument: WorkflowApplicationDocument
  graphDocument: WorkflowTemplateDocument
}

function pickPrimaryRuntime(runtimes: WorkflowAppRuntime[]): WorkflowAppRuntime | null {
  return runtimes.find((runtime) => runtime.observed_state === 'running') ?? runtimes[0] ?? null
}

export async function resolveLatestPublishedVersion(
  projectId: string,
  applicationId: string,
  initialPage: PaginatedResult<WorkflowAppVersion>,
  signal?: AbortSignal,
): Promise<WorkflowAppVersion | null> {
  let currentPage = initialPage
  const visitedOffsets = new Set<number>([initialPage.pagination.offset])
  while (true) {
    const publishedVersion = currentPage.items.find((version) => version.state === 'published')
    if (publishedVersion) return publishedVersion
    const nextOffset = currentPage.pagination.nextOffset
    if (!currentPage.pagination.hasMore || nextOffset === null || visitedOffsets.has(nextOffset)) return null
    visitedOffsets.add(nextOffset)
    currentPage = await listWorkflowAppVersions(projectId, applicationId, {
      offset: nextOffset,
      limit: currentPage.pagination.limit,
    }, ...(signal ? [signal] : []))
  }
}

async function listAllApplicationRuntimes(
  projectId: string,
  applicationId: string,
  signal?: AbortSignal,
): Promise<WorkflowAppRuntime[]> {
  const runtimes: WorkflowAppRuntime[] = []
  const visitedOffsets = new Set<number>()
  let offset = 0
  const limit = 100
  while (!visitedOffsets.has(offset)) {
    visitedOffsets.add(offset)
    const page = await listWorkflowAppRuntimes({ projectId, applicationId, offset, limit }, ...(signal ? [signal] : []))
    runtimes.push(...page.items)
    const nextOffset = page.pagination.nextOffset
    if (!page.pagination.hasMore || nextOffset === null || visitedOffsets.has(nextOffset)) break
    offset = nextOffset
  }
  return runtimes
}

export interface WorkflowAppListQuery {
  offset?: number
  limit?: number
  search?: string
  publishState?: 'all' | 'published' | 'unpublished'
  runtimeState?: 'all' | 'running' | 'stopped' | 'failed' | 'none'
}

interface WorkflowAppCatalogItem {
  application: WorkflowApplicationSummary
  runtimes: WorkflowAppRuntime[]
  latest_version: WorkflowAppVersion | null
  trigger_count: number
}

export async function listWorkflowApps(
  projectId: string, query: WorkflowAppListQuery = {}, signal?: AbortSignal,
): Promise<WorkflowAppListResult> {
  const { payload, headers } = await apiRequestWithHeaders<WorkflowAppCatalogItem[]>(
    `/workflows/projects/${encodeURIComponent(projectId)}/application-catalog`,
    { query: {
      offset: query.offset ?? 0, limit: query.limit ?? 100,
      search: query.search ?? '', publish_state: query.publishState ?? 'all',
      runtime_state: query.runtimeState ?? 'all',
    }, signal },
  )
  return {
    items: payload.map(item => ({
      application: item.application, runtimes: item.runtimes,
      primaryRuntime: pickPrimaryRuntime(item.runtimes),
      latestVersion: item.latest_version, triggerCount: item.trigger_count,
    })),
    pagination: parsePaginationHeaders(headers),
    runtimes: payload.flatMap(item => item.runtimes),
  }
}
export async function getWorkflowApp(projectId: string, applicationId: string, signal?: AbortSignal): Promise<WorkflowAppDocument> {
  const requestOptions = signal ? [signal] : []
  const [documents, applicationRuntimes, versionsResult] = await Promise.all([
    getWorkflowApplication(projectId, applicationId, ...requestOptions).then(async applicationDocument => {
      const { template_id, template_version } = applicationDocument.application.template_ref
      const graphDocument = await getWorkflowTemplate(projectId, template_id, template_version, ...requestOptions)
      return { applicationDocument, graphDocument }
    }),
    listAllApplicationRuntimes(projectId, applicationId, signal),
    listWorkflowAppVersions(projectId, applicationId, { limit: 25 }, ...requestOptions).then(async versionResponse => ({
      versionResponse,
      latestVersion: await resolveLatestPublishedVersion(projectId, applicationId, versionResponse, signal),
    })),
  ])
  const runtimes = applicationRuntimes.filter((runtime) => runtime.application_id === applicationId)
  const { versionResponse, latestVersion } = versionsResult
  const versions = latestVersion && !versionResponse.items.some((version) => version.workflow_app_version_id === latestVersion.workflow_app_version_id)
    ? [...versionResponse.items, latestVersion].sort((left, right) => right.version_number - left.version_number)
    : versionResponse.items
  return {
    ...documents,
    runtimes,
    primaryRuntime: pickPrimaryRuntime(runtimes),
    versions,
    versionPagination: versionResponse.pagination,
    latestVersion,
  }
}

export async function saveWorkflowApp(input: WorkflowAppSaveInput): Promise<WorkflowAppSaveResult> {
  const applicationDocument = await saveWorkflowApplication(
    input.projectId,
    {
      ...input.application,
      template_ref: {
        ...input.application.template_ref,
        template_id: input.template.template_id,
        template_version: input.template.template_version,
      },
    },
    input.template,
  )
  const graphDocument = applicationDocument.saved_template
  return { applicationDocument, graphDocument }
}
