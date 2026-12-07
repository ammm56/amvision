// 完整词典仅供翻译校验使用；运行时通过 index.ts 按语言加载。
import zh from './messages/zh-CN.json'
import en from './messages/en-US.json'
import ja from './messages/ja-JP.json'
import ko from './messages/ko-KR.json'

export type MessageValue = string | MessageSchema
export interface MessageSchema { [key: string]: MessageValue }
export const messages: Record<string, MessageSchema> = {
  'zh-CN': zh, 'en-US': en, 'ja-JP': ja, 'ko-KR': ko, zh, en, ja, ko,
}
