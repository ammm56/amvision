import type { RouteRecordRaw } from 'vue-router'

const meta = { requiredScopes: ['annotations:read'] }
export const annotationRoutes: RouteRecordRaw[] = [
  { path: '/annotations', component: () => import('./pages/AnnotationCatalogPage.vue'), meta },
  { path: '/annotations/new', component: () => import('./pages/AnnotationCreatePage.vue'), meta: { requiredScopes: ['annotations:read', 'annotations:write'] } },
  { path: '/annotations/:jobId', component: () => import('./pages/AnnotationJobPage.vue'), meta },
  { path: '/annotations/:jobId/rules', component: () => import('./pages/AnnotationJobPage.vue'), meta },
  { path: '/annotations/:jobId/auto-label', component: () => import('./pages/AnnotationJobPage.vue'), meta },
  { path: '/annotations/:jobId/auto-label/runs/:runId', component: () => import('./pages/AutoAnnotationRunPage.vue'), meta },
  { path: '/annotations/:jobId/auto-label/runs/:runId/review', component: () => import('./pages/AutoAnnotationReviewPage.vue'), meta },
  { path: '/annotations/:jobId/records', component: () => import('./pages/AnnotationJobPage.vue'), meta },
  { path: '/annotations/:jobId/versions', component: () => import('./pages/AnnotationJobPage.vue'), meta },
  { path: '/annotations/:jobId/versions/compare', component: () => import('./pages/AnnotationVersionComparePage.vue'), meta },
  { path: '/annotations/:jobId/publish', name: 'annotation-publish', component: () => import('./pages/AnnotationPublishPage.vue'), meta: { requiredScopes: ['annotations:read', 'annotations:publish', 'datasets:write'] } },
  { path: '/annotations/:jobId/samples/:sampleId', component: () => import('./pages/AnnotationEditorPage.vue'), meta },
  { path: '/annotations/:jobId/review', component: () => import('./pages/AnnotationEditorPage.vue'), meta },
]
