import { vi } from 'vitest'

/** 隔离 jsdom 的 Node 测试依赖，工作台代码使用浏览器 Web Crypto。 */
export const { createHash, webcrypto } = await vi.importActual<{
  createHash(algorithm: 'sha256'): { update(value: string): { digest(encoding: 'hex'): string } }
  webcrypto: Crypto
}>('node:crypto')
