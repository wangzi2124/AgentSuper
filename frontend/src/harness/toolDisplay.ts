import type { ToolPart } from '../contracts/v2'

export interface ToolChangePreview {
  before: string
  after: string
}

export interface ToolDisplayInfo {
  direction: '→' | '←' | '↔'
  label: string
  summary: string
  changes?: ToolChangePreview
}

type ToolInput = Record<string, unknown>

const LABELS: Record<string, string> = {
  read_file: 'Read',
  write_file: 'Write',
  edit_file: 'Edit',
  append_file: 'Append',
  delete_file: 'Delete',
  create_directory: 'Create directory',
  ls: 'List',
  glob: 'Find',
  grep: 'Search',
  shell_exec: 'Shell',
  web_search: 'Web search',
  web_fetch: 'Fetch',
  http_request: 'HTTP request',
}

const WRITE_TOOLS = new Set([
  'write_file',
  'edit_file',
  'append_file',
  'delete_file',
  'create_directory',
  'apply_patch',
])

function isRecord(value: unknown): value is ToolInput {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function inputRecord(part: ToolPart): ToolInput {
  const value = part.state.input
  if (typeof value !== 'string') return isRecord(value) ? value : {}
  try {
    const parsed: unknown = JSON.parse(value)
    return isRecord(parsed) ? parsed : {}
  } catch {
    return {}
  }
}

function stringValue(input: ToolInput, ...keys: string[]): string | undefined {
  for (const key of keys) {
    const value = input[key]
    if (typeof value === 'string' && value.trim()) return value.trim()
  }
  return undefined
}

function numberValue(input: ToolInput, ...keys: string[]): number | undefined {
  for (const key of keys) {
    const value = input[key]
    if (typeof value !== 'number' && typeof value !== 'string') continue
    if (typeof value === 'string' && !value.trim()) continue
    const number = Number(value)
    if (Number.isFinite(number)) {
      return number
    }
  }
  return undefined
}

function displayPath(rawPath: string): { path: string; offset?: number; limit?: number } {
  const range = rawPath.match(/#L(\d+)(?:-L?(\d+))?$/i)
  let path = range ? rawPath.slice(0, range.index) : rawPath
  let offset = range ? Number(range[1]) : undefined
  let limit = range
    ? Number(range[2] ?? range[1]) - Number(range[1]) + 1
    : undefined

  if (/^file:\/\//i.test(path)) {
    path = path.slice('file://'.length)
    path = path.replace(/^\/(?=[A-Za-z]:[\\/])/, '')
    try {
      path = decodeURIComponent(path)
    } catch {
      // Keep the original URI path when it contains invalid percent escapes.
    }
  }

  if (/^[A-Za-z]:[\\/]/.test(path)) path = path.replace(/\//g, '\\')
  path = path.replace(/^([A-Za-z]:)?[\\/](?:Users|home)[\\/][^\\/]+(?=[\\/])/i, '~')
  return { path, offset, limit }
}

function toolPath(input: ToolInput): ReturnType<typeof displayPath> | undefined {
  const raw = stringValue(input, 'path', 'file_path', 'filepath', 'uri', 'target')
  return raw ? displayPath(raw) : undefined
}

function lineWindow(input: ToolInput, path?: ReturnType<typeof displayPath>): string {
  const offset = numberValue(input, 'offset', 'start_line', 'startLine') ?? path?.offset
  const limit = numberValue(input, 'limit', 'line_count', 'lineCount') ?? path?.limit
  const values = [
    offset === undefined ? undefined : `offset=${offset}`,
    limit === undefined ? undefined : `limit=${limit}`,
  ].filter((value): value is string => value !== undefined)
  return values.length ? ` [${values.join(', ')}]` : ''
}

function preview(value: string, maxLength = 72): string {
  const text = value.replace(/\s+/g, ' ').trim()
  return text.length > maxLength ? `${text.slice(0, maxLength - 1)}…` : text
}

function humanize(name: string): string {
  return name
    .replace(/^plugin_[^_]+_/, '')
    .replace(/^tool_/, '')
    .replace(/[_-]+/g, ' ')
    .replace(/\b\w/g, (letter) => letter.toUpperCase())
}

function genericSummary(input: ToolInput): string {
  const sensitive = /token|secret|password|credential|authorization|api[_-]?key/i
  return Object.entries(input)
    .filter(([key, value]) => !sensitive.test(key) && value !== undefined && value !== null)
    .slice(0, 3)
    .map(([key, value]) => {
      const text = typeof value === 'string' ? value : JSON.stringify(value)
      return `${key}=${preview(text ?? String(value), 48)}`
    })
    .join(', ')
}

export function toolDisplayInfo(part: ToolPart): ToolDisplayInfo {
  const input = inputRecord(part)
  const path = toolPath(input)
  const pathText = path?.path ?? ''
  const oldText = stringValue(input, 'old_text', 'old_string', 'before')
  const newText = stringValue(input, 'new_text', 'new_string', 'after')
  const changes = oldText !== undefined || newText !== undefined
    ? { before: oldText ?? '', after: newText ?? '' }
    : undefined

  let summary = ''
  switch (part.name) {
    case 'read_file':
      summary = `${pathText}${lineWindow(input, path)}`
      break
    case 'edit_file': {
      const replacement = changes
        ? ` · ${preview(changes.before)} → ${preview(changes.after)}`
        : ''
      summary = `${pathText}${replacement}`
      break
    }
    case 'write_file':
    case 'append_file': {
      const content = stringValue(input, 'content')
      summary = `${pathText}${content ? ` · ${preview(content)}` : ''}`
      break
    }
    case 'ls':
    case 'delete_file':
    case 'create_directory':
      summary = pathText
      break
    case 'glob':
      summary = stringValue(input, 'pattern') ?? genericSummary(input)
      break
    case 'grep':
      summary = [
        stringValue(input, 'pattern'),
        pathText ? `in ${pathText}` : undefined,
      ].filter((value): value is string => Boolean(value)).join(' ')
      break
    case 'shell_exec':
      summary = stringValue(input, 'command', 'cmd') ?? genericSummary(input)
      break
    case 'web_search':
      summary = stringValue(input, 'query', 'q') ?? genericSummary(input)
      break
    case 'web_fetch':
    case 'http_request':
      summary = stringValue(input, 'url', 'uri') ?? genericSummary(input)
      break
    default:
      summary = genericSummary(input)
  }

  const direction = part.name === 'shell_exec'
    ? '↔'
    : WRITE_TOOLS.has(part.name)
      ? '←'
      : '→'

  return {
    direction,
    label: LABELS[part.name] ?? humanize(part.name),
    summary,
    ...(changes ? { changes } : {}),
  }
}

export function diffLines(value: string, prefix: '-' | '+'): string {
  if (!value) return `${prefix} (empty)`
  return value.split(/\r?\n/).map((line) => `${prefix} ${line}`).join('\n')
}
