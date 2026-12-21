import { computed, inject } from 'vue'

export const language = Symbol('metrology-language')

export function useI18n() {
  const locale=inject(language, computed(()=>document.documentElement.lang||'zh-CN'))
  return {locale,t(key:string,args:Record<string,number>={}){
    const zh=locale.value==='zh-CN'
    const captions:Record<string,string>={
      label:zh?'分页':'Pages',previous:zh?'上一页':'Previous',next:zh?'下一页':'Next',pageSize:zh?'每页条数':'Page size',
      perPage:zh?args.count+' 条/页':args.count+' per page',noData:zh?'无数据':'No data',
      tableTruncated:args.shown+' / '+args.total,range:args.start+'–'+args.end,summary:args.start+'–'+args.end+' / '+args.total,
    }
    return captions[key.split('.').pop()!]??key
  }}
}
export const useTranslation=useI18n
