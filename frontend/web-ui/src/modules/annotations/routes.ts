import type { RouteRecordRaw } from 'vue-router'

const meta = { requiredScopes: ['annotations:read'] }
export const annotationRoutes: RouteRecordRaw[] = [
  { path: '/annotations', component: () => import('./pages/AnnotationCatalogPage.vue'), meta },
  {
    path: '/annotations/new',
    component: () => import('./pages/AnnotationCreatePage.vue'),
    meta: { requiredScopes: ['annotations:read', 'annotations:write'] },
  },
  { path: '/annotations/:jobId', component: () => import('./pages/AnnotationJobPage.vue'), meta },
  {
    path: '/annotations/:jobId/editor/:sampleId?',
    component: () => import('./pages/AnnotationEditorPage.vue'),
    meta: { ...meta, compactSidebar: true },
  },
]
