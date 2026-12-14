import { describe, expect, it } from 'vitest'
import { buildSlashPickerItems, getSlashPickerToken } from '@/utils/slashPicker'
import type { Skill } from '@/types'
import type { SlashCommandInfo } from '@/api/commands'

const skill = (name: string, overrides: Partial<Skill> = {}): Skill => ({
  name,
  description: `${name} skill`,
  path: `/skills/${name}`,
  enabled: true,
  disable_model_invocation: false,
  ...overrides,
})

const command = (name: string): SlashCommandInfo => ({
  name,
  description: `${name} command`,
  agent: '',
  model: '',
  source: 'project',
})

describe('slash picker', () => {
  it('only opens for a slash token at the start of the draft', () => {
    expect(getSlashPickerToken('/skills')).toEqual({ start: 0, token: '/skills' })
    expect(getSlashPickerToken('  /skills')).toEqual({ start: 2, token: '/skills' })
    expect(getSlashPickerToken('hello /skills')).toBeNull()
  })

  it('uses the command when a command and skill share a name', () => {
    const items = buildSlashPickerItems(
      [skill('same'), skill('skill-only'), skill('disabled', { enabled: false })],
      [command('same'), command('command-only')],
    )

    expect(items).toEqual([
      { name: 'skill-only', description: 'skill-only skill', kind: 'skill' },
      { name: 'same', description: 'same command', kind: 'command' },
      { name: 'command-only', description: 'command-only command', kind: 'command' },
    ])
  })
})
