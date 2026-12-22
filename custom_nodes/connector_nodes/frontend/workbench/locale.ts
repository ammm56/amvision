/** 独立编辑器仅使用本地文案与分页数字，不加载运行时消息编译器。 */
import { inject, type InjectionKey, type Ref } from 'vue'

type Language = 'zh-CN' | 'en-US'
type Captions = Record<string, string>
export const languageKey: InjectionKey<Readonly<Ref<Language>>> = Symbol('connector-language')

export function useI18n(options?: { messages?: Partial<Record<Language, Captions>> }) {
  const locale = inject(languageKey)!
  function t(key: string, args: Record<string, number> = {}) {
    const local = options?.messages?.[locale.value]?.[key]
    if (local !== undefined) return local
    const zh = locale.value === 'zh-CN'
    const pagination: Captions = {
      label: zh ? '分页' : 'Pages', previous: zh ? '上一页' : 'Previous', next: zh ? '下一页' : 'Next',
      pageSize: zh ? '每页条数' : 'Page size', perPage: args.count + (zh ? ' 条/页' : ' per page'),
      range: args.start + '–' + args.end, summary: args.start + '–' + args.end + ' / ' + args.total,
    }
    return pagination[key.replace('common.pagination.', '')] ?? key
  }
  return { locale, t }
}
