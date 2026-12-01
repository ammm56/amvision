import type { InjectionKey, Ref } from 'vue'

export const pageSkeletonEnabledKey: InjectionKey<Readonly<Ref<boolean>> | boolean> = Symbol('pageSkeletonEnabled')
