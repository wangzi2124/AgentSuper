import type { SlashCommandInfo } from '../api/commands'
import type { Skill } from '../types'

export interface SlashPickerItem {
  name: string
  description: string
  kind: 'skill' | 'command'
}

export function getSlashPickerToken(draft: string): { start: number; token: string } | null {
  const match = /^(\s*)(\/\S*)$/.exec(draft)
  if (!match) return null
  return { start: match[1].length, token: match[2].toLowerCase() }
}

export function buildSlashPickerItems(
  skills: readonly Skill[],
  commands: readonly SlashCommandInfo[],
): SlashPickerItem[] {
  const commandNames = new Set(commands.map((command) => command.name))
  return [
    ...skills
      .filter((skill) => skill.enabled && !commandNames.has(skill.name))
      .map((skill) => ({
        name: skill.name,
        description: skill.description || '',
        kind: 'skill' as const,
      })),
    ...commands.map((command) => ({
      name: command.name,
      description: command.description || (command.agent ? `Agent: ${command.agent}` : ''),
      kind: 'command' as const,
    })),
  ]
}
