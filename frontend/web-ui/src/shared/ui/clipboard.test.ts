import { afterEach, describe, expect, it, vi } from 'vitest'
import { copyPlainText } from './clipboard'

describe('copyPlainText', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
    document.body.replaceChildren()
  })

  it.each([true, false])('restores focus and reports the embedded copy result (%s)', async success => {
    const digest = 'a1'.repeat(32)
    const button = document.body.appendChild(document.createElement('button'))
    button.focus()
    const execCommand = vi.fn(() => {
      const field = document.querySelector('textarea')!
      expect(field.value.slice(field.selectionStart, field.selectionEnd)).toBe(digest)
      return success
    })
    const previous = Object.getOwnPropertyDescriptor(document, 'execCommand')
    Object.defineProperty(document, 'execCommand', { configurable: true, value: execCommand })
    vi.stubGlobal('navigator', { clipboard: { writeText: vi.fn().mockRejectedValue(new Error('unavailable')) } })
    try {
      const result = copyPlainText(digest)
      if (success) await expect(result).resolves.toBeUndefined()
      else await expect(result).rejects.toThrow('Copy failed')
      expect(execCommand).toHaveBeenCalledWith('copy')
      expect(document.querySelector('textarea')).toBeNull()
      expect(document.activeElement).toBe(button)
    } finally {
      if (previous) Object.defineProperty(document, 'execCommand', previous)
      else Reflect.deleteProperty(document, 'execCommand')
    }
  })
})
