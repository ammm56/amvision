import type { Artifact, NodePackStatusResponse, NodePackOperation, Preview } from './node-pack-status.service'

const artifact: Artifact = { digest: 'digest', archive_sha256: 'archive', dependencies: [], node_types: [], module: '' }
const side = { enabled: true, version: '2.0', versions: { '1.0': artifact, '2.0': artifact } }

export function status(): NodePackStatusResponse {
  return {
    generation: 7, unavailable: [], backend_errors: {}, ui_errors: {}, services: {},
    packages: {
      'fixture.nodes': {
        activation: 5, publisher_id: 'fixture', owned_nodes: [], backend: { ...side }, ui: { ...side }, bound: true,
        releases: {
          original: { archive_sha256: 'sha', versions: { ui: '2.0' }, installed_parts: ['ui'], digests: { ui: 'digest' }, installed_by: 'admin', installed_at: '2026-01-01T00:00:00Z' },
        },
      },
    },
  }
}
export function preview(): Preview {
  return {
    generation: 7, change: { node_pack_id: 'fixture.nodes', action: 'rollback', parts: ['backend'], versions: { backend: '1.0' } },
    versions: { backend: '1.0', ui: '2.0' }, affected_pack_ids: ['fixture.nodes'], impact: {},
    warnings: [], blockers: [], ui_bound: false, expected_revision: 'rev', expires_at: Date.now() / 1000 + 900, archive_sha256: null,
  }
}
export function receipt(operation_id: string): NodePackOperation {
  return {
    operation_id, actor: 'admin', status: 'succeeded', before: 'a', after: 'b', generation: 8,
    started_at: '2026-12-19T00:00:00Z', archive_sha256: null, change: preview().change, versions: preview().versions,
  }
}
