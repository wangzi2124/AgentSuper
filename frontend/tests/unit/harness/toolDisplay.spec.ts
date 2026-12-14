import { describe, expect, it } from 'vitest'

import type { ToolPart } from '../../../src/contracts/v2'
import { diffLines, toolDisplayInfo } from '../../../src/harness/toolDisplay'

function tool(name: string, input: Record<string, unknown>): ToolPart {
  return {
    type: 'tool',
    id: 'tool-1',
    name,
    state: { status: 'running', input },
  }
}

describe('chat tool display', () => {
  it('shows read path and requested line window', () => {
    const display = toolDisplayInfo(tool('read_file', {
      path: 'C:\\Users\\Tester\\Desktop\\AgentSuper-技术文档.md',
      offset: 600,
      limit: 260,
    }))

    expect(display).toMatchObject({
      direction: '→',
      label: 'Read',
      summary: '~\\Desktop\\AgentSuper-技术文档.md [offset=600, limit=260]',
    })
  })

  it('derives an offset and limit from a file URI line range', () => {
    const display = toolDisplayInfo(tool('read_file', {
      path: 'file:///C:/Users/Tester/Desktop/Guide.md#L600-L859',
    }))

    expect(display.summary).toBe('~\\Desktop\\Guide.md [offset=600, limit=260]')
  })

  it('shows edited lines and replacement content', () => {
    const display = toolDisplayInfo(tool('edit_file', {
      path: 'C:\\Users\\Tester\\Desktop\\notes.md',
      old_text: 'old line',
      new_text: 'new line',
    }))

    expect(display).toMatchObject({
      direction: '←',
      label: 'Edit',
      summary: '~\\Desktop\\notes.md · old line → new line',
      changes: { before: 'old line', after: 'new line' },
    })
    expect(diffLines('first\nsecond', '-')).toBe('- first\n- second')
    expect(diffLines('new', '+')).toBe('+ new')
  })

  it('summarizes other tools without exposing sensitive arguments', () => {
    const display = toolDisplayInfo(tool('custom_lookup', {
      query: 'find a document',
      api_key: 'do-not-display',
    }))

    expect(display.summary).toBe('query=find a document')
    expect(display.summary).not.toContain('do-not-display')
  })
})
