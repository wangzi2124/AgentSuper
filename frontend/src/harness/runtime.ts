import type {
  AssistantMessage,
  FormInfo,
  InboxInfo,
  InboxItem,
  MessageV2,
  PermissionRequest,
  PlanStep,
  SessionInfoV2,
  SessionStatusState,
  StructuredError,
  ToolPart,
  V2Event,
} from '../contracts/v2'

export interface LiveCompaction {
  reason: 'auto' | 'manual'
  status: 'running' | 'completed' | 'failed'
  text: string
  error: string
}

export interface LivePlan {
  plan_id: string
  revision: number
  tier: string | null
  steps: PlanStep[]
}

export function isPlanVisible(plan: LivePlan | null): boolean {
  if (!plan || plan.steps.length <= 1) return false
  return plan.steps.some(step => step.status !== 'completed' && step.status !== 'cancelled')
}

export function isTimelineMessageVisible(
  message: MessageV2,
  activeAssistantId: string | null,
): boolean {
  if (message.type === 'compaction') return false
  if (message.type !== 'assistant') return true
  if (message.id === activeAssistantId) return true
  return !message.content.some(part => part.type === 'tool')
    && message.content.some(part => part.type === 'text' && part.text.trim().length > 0)
}

export interface TimelineItemPosition {
  index: number
  start: number
  end: number
}

export interface TimelineScrollAnchor {
  messageId: string
  offset: number
}

export function captureTimelineScrollAnchor(
  items: readonly TimelineItemPosition[],
  messages: readonly MessageV2[],
  scrollTop: number,
): TimelineScrollAnchor | null {
  const item = items.find(position => position.end > scrollTop)
  const message = item ? messages[item.index] : undefined
  return item && message
    ? { messageId: message.id, offset: item.start - scrollTop }
    : null
}

export function findTimelineAnchorIndex(
  messageId: string,
  messages: readonly MessageV2[],
): number {
  return messages.findIndex(message => message.id === messageId)
}

export function timelineScrollTopForAnchor(
  currentScrollTop: number,
  currentItemOffset: number,
  anchorOffset: number,
): number {
  return Math.max(0, currentScrollTop + currentItemOffset - anchorOffset)
}

export interface V2SessionRuntime {
  id: string
  info: SessionInfoV2 | null
  status: SessionStatusState
  messages: MessageV2[]
  inbox: InboxInfo[]
  permissions: PermissionRequest[]
  forms: FormInfo[]
  resolvedForms: Record<string, number>
  error: StructuredError | null
  /** Assistant message of the running turn; drives the transient execution panel. */
  activeAssistantId: string | null
  /** Live compaction progress for the running turn. */
  compaction: LiveCompaction | null
  plan: LivePlan | null
  hydrated: boolean
  hasOlderMessages: boolean
  olderCursor: string | null
  hasLoadedOlderMessages: boolean
  loadingOlderMessages: boolean
  seenEventIds: string[]
  lastDurableSeq: number
}

const MAX_SEEN_EVENTS = 500
const MESSAGE_EVENTS = new Set([
  'session.inbox.cancelled',
  'session.text.started',
  'session.text.delta',
  'session.text.ended',
  'session.reasoning.started',
  'session.reasoning.delta',
  'session.reasoning.ended',
  'session.tool.input.started',
  'session.tool.input.delta',
  'session.tool.input.ended',
  'session.tool.called',
  'session.tool.progress',
  'session.tool.success',
  'session.tool.failed',
  'session.message.content.updated',
  'session.synthetic',
])
const INBOX_EVENTS = new Set([
  'session.inbox.enqueued',
  'session.inbox.delivered',
  'session.inbox.cancelled',
  'session.inbox.delivery.changed',
])
const PERMISSION_EVENTS = new Set(['permission.asked', 'permission.replied'])
const FORM_EVENTS = new Set(['form.created', 'form.replied', 'form.cancelled'])
type TextDeltaEvent = Extract<V2Event, { type: 'session.text.delta' }>
type ReasoningDeltaEvent = Extract<V2Event, { type: 'session.reasoning.delta' }>
type CoalescibleDeltaEvent = TextDeltaEvent | ReasoningDeltaEvent

export function emptyRuntime(id: string): V2SessionRuntime {
  return {
    id,
    info: null,
    status: { type: 'idle' },
    messages: [],
    inbox: [],
    permissions: [],
    forms: [],
    resolvedForms: {},
    error: null,
    activeAssistantId: null,
    compaction: null,
    plan: null,
    hydrated: false,
    hasOlderMessages: false,
    olderCursor: null,
    hasLoadedOlderMessages: false,
    loadingOlderMessages: false,
    seenEventIds: [],
    lastDurableSeq: 0,
  }
}

export function eventSessionId(event: V2Event): string | undefined {
  if (event.type === 'session.created') return event.data.session.id
  const data = event.data as unknown as Record<string, unknown>
  const value = data.session_id
  return typeof value === 'string' ? value : undefined
}

function clone(runtime: V2SessionRuntime, eventType: string): V2SessionRuntime {
  return {
    ...runtime,
    messages: MESSAGE_EVENTS.has(eventType) ? runtime.messages.slice() : runtime.messages,
    inbox: INBOX_EVENTS.has(eventType) ? runtime.inbox.slice() : runtime.inbox,
    permissions: PERMISSION_EVENTS.has(eventType) ? runtime.permissions.slice() : runtime.permissions,
    forms: FORM_EVENTS.has(eventType) ? runtime.forms.slice() : runtime.forms,
    resolvedForms: FORM_EVENTS.has(eventType)
      ? { ...runtime.resolvedForms }
      : runtime.resolvedForms,
    seenEventIds: runtime.seenEventIds.slice(),
  }
}

function messageIndex(runtime: V2SessionRuntime, id: string): number {
  const last = runtime.messages.length - 1
  if (last >= 0 && runtime.messages[last]!.id === id) return last
  return runtime.messages.findIndex((message) => message.id === id)
}

function ensureAssistant(runtime: V2SessionRuntime, id: string): AssistantMessage {
  const index = messageIndex(runtime, id)
  if (index >= 0) {
    const message = runtime.messages[index]!
    if (message.type === 'assistant') return message
  }
  const message: AssistantMessage = {
    type: 'assistant',
    id,
    time_created: Date.now(),
    content: [],
  }
  if (index >= 0) runtime.messages[index] = message
  else runtime.messages.push(message)
  return message
}

function setAssistant(runtime: V2SessionRuntime, message: AssistantMessage): void {
  const index = messageIndex(runtime, message.id)
  if (index >= 0) runtime.messages[index] = message
  else runtime.messages.push(message)
}

function updateTextPart(
  message: AssistantMessage,
  ordinal: number,
  type: 'text' | 'reasoning',
  text: string,
  mode: 'start' | 'delta' | 'end',
): AssistantMessage {
  const content = message.content.slice()
  let index = content.findIndex(
    (part) => (part.type === 'text' || part.type === 'reasoning') && part.ordinal === ordinal,
  )
  if (index < 0) {
    content.push({ type, text: '', ordinal })
    index = content.length - 1
  }
  const current = content[index]!
  if (current.type === 'tool') return message
  content[index] = {
    ...current,
    ordinal,
    text: mode === 'delta'
      ? current.text + text
      : mode === 'end'
        ? text
        : current.text || '',
  }
  return { ...message, content }
}

function ensureToolPart(
  message: AssistantMessage,
  id: string,
  name: string,
): AssistantMessage {
  const content = message.content.slice()
  if (content.some((part) => part.type === 'tool' && part.id === id)) {
    return { ...message, content }
  }
  content.push({
    type: 'tool',
    id,
    name,
    state: { status: 'streaming', input: '' },
  })
  return { ...message, content }
}

function updateToolPart(
  message: AssistantMessage,
  id: string,
  name: string,
  patch: (part: ToolPart) => ToolPart,
): AssistantMessage {
  const base = ensureToolPart(message, id, name)
  const content = base.content.map((part) =>
    part.type === 'tool' && part.id === id ? patch(part) : part,
  )
  return { ...base, content }
}

function upsertInbox(runtime: V2SessionRuntime, item: InboxInfo): void {
  const index = runtime.inbox.findIndex((entry) => entry.id === item.id)
  if (index >= 0) runtime.inbox[index] = item
  else runtime.inbox.push(item)
}

function removeInbox(runtime: V2SessionRuntime, id: string): void {
  runtime.inbox = runtime.inbox.filter((item) => item.id !== id)
}

function upsertPermission(runtime: V2SessionRuntime, request: PermissionRequest): void {
  const index = runtime.permissions.findIndex((entry) => entry.id === request.id)
  if (index >= 0) runtime.permissions[index] = request
  else runtime.permissions.push(request)
}

function formRevision(value: unknown): number {
  return typeof value === 'number' && Number.isFinite(value) ? value : 0
}

function upsertForm(runtime: V2SessionRuntime, form: FormInfo): void {
  const revision = formRevision(form.revision)
  if ((runtime.resolvedForms[form.id] ?? -1) >= revision) return
  const index = runtime.forms.findIndex((entry) => entry.id === form.id)
  if (index >= 0) runtime.forms[index] = form
  else runtime.forms.push(form)
}

function resolveForm(runtime: V2SessionRuntime, formId: string, revision: number): void {
  runtime.resolvedForms[formId] = Math.max(runtime.resolvedForms[formId] ?? -1, revision)
  runtime.forms = runtime.forms.filter((form) => form.id !== formId)
}

export function applyV2Event(
  runtime: V2SessionRuntime,
  event: V2Event,
): V2SessionRuntime {
  if (runtime.seenEventIds.includes(event.id)) return runtime
  const next = clone(runtime, event.type)
  next.seenEventIds.push(event.id)
  if (next.seenEventIds.length > MAX_SEEN_EVENTS) {
    next.seenEventIds.splice(0, next.seenEventIds.length - MAX_SEEN_EVENTS)
  }
  const durable = event.durable
  if (durable && durable.aggregate_id === next.id) {
    next.lastDurableSeq = Math.max(next.lastDurableSeq, durable.seq)
  }

  const eventData = event.data as unknown as Record<string, unknown>
  if (typeof eventData.assistant_message_id === 'string' && eventData.assistant_message_id) {
    next.activeAssistantId = eventData.assistant_message_id
  }

  switch (event.type) {
    case 'session.created':
      next.info = event.data.session
      next.status = { type: event.data.session.status }
      break
    case 'session.renamed':
      if (next.info) next.info = { ...next.info, title: event.data.title }
      break
    case 'session.archived':
      if (next.info) next.info = { ...next.info, time: { ...next.info.time, archived: event.created } }
      break
    case 'session.unarchived':
      if (next.info) next.info = { ...next.info, time: { ...next.info.time, archived: null } }
      break
    case 'session.updated':
      if (next.info) {
        next.info = {
          ...next.info,
          title: event.data.title ?? next.info.title,
          status: event.data.status ?? next.info.status,
        }
      }
      break
    case 'session.deleted':
      next.info = null
      next.status = { type: 'idle' }
      break
    case 'session.status':
      next.status = event.data.status
      if (event.data.status.type === 'idle') {
        next.activeAssistantId = null
        next.compaction = null
        next.plan = null
      }
      if (next.info) next.info = { ...next.info, status: event.data.status.type }
      break
    case 'session.idle':
      next.status = { type: 'idle' }
      next.activeAssistantId = null
      next.compaction = null
      next.plan = null
      if (next.info && event.data.outcome) next.info = { ...next.info, outcome: event.data.outcome }
      break
    case 'session.execution.started':
      next.status = { type: 'busy' }
      next.error = null
      next.activeAssistantId = null
      next.compaction = null
      next.plan = null
      if (next.info) next.info = { ...next.info, status: 'busy' }
      break
    case 'session.agent.selected':
      if (next.info) next.info = { ...next.info, agent: event.data.agent }
      break
    case 'session.model.selected':
      if (next.info) next.info = { ...next.info, model: event.data.model }
      break
    case 'session.execution.succeeded':
    case 'session.execution.interrupted':
      next.status = { type: 'idle' }
      next.activeAssistantId = null
      next.compaction = null
      next.plan = null
      if (next.info) {
        next.info = {
          ...next.info,
          status: 'idle',
          outcome: event.type === 'session.execution.interrupted' ? 'interrupted' : 'succeeded',
        }
      }
      break
    case 'session.execution.failed':
      next.status = { type: 'idle' }
      next.error = event.data.error
      next.activeAssistantId = null
      next.compaction = null
      next.plan = null
      if (next.info) next.info = { ...next.info, status: 'idle', outcome: 'failed' }
      break
    case 'session.retry.scheduled':
      next.status = {
        type: 'retry',
        attempt: event.data.attempt,
        message: event.data.error.message,
        next: event.data.at,
      }
      break
    case 'session.inbox.enqueued': {
      const item: InboxItem = event.data.item
      upsertInbox(next, {
        id: event.data.inbox_id,
        session_id: event.data.session_id,
        item,
        status: 'pending',
        admitted_seq: 0,
        promoted_seq: null,
        time_created: event.created,
        time_delivered: null,
      })
      break
    }
    case 'session.inbox.delivered':
      removeInbox(next, event.data.inbox_id)
      break
    case 'session.inbox.cancelled':
      removeInbox(next, event.data.inbox_id)
      // 取消的输入不会落库；同时移除发送时乐观插入的用户消息。
      next.messages = next.messages.filter((message) => message.id !== event.data.inbox_id)
      break
    case 'session.inbox.delivery.changed': {
      const index = next.inbox.findIndex((item) => item.id === event.data.inbox_id)
      if (index >= 0) {
        const item = next.inbox[index]!
        next.inbox[index] = {
          ...item,
          item: { ...item.item, delivery: event.data.delivery } as InboxItem,
        }
      }
      break
    }
    case 'session.text.started':
      setAssistant(next, updateTextPart(
        ensureAssistant(next, event.data.assistant_message_id),
        event.data.ordinal,
        'text',
        '',
        'start',
      ))
      break
    case 'session.text.delta':
      setAssistant(next, updateTextPart(
        ensureAssistant(next, event.data.assistant_message_id),
        event.data.ordinal,
        'text',
        event.data.delta,
        'delta',
      ))
      break
    case 'session.text.ended':
      setAssistant(next, updateTextPart(
        ensureAssistant(next, event.data.assistant_message_id),
        event.data.ordinal,
        'text',
        event.data.text,
        'end',
      ))
      break
    case 'session.reasoning.started':
      setAssistant(next, updateTextPart(
        ensureAssistant(next, event.data.assistant_message_id),
        event.data.ordinal,
        'reasoning',
        '',
        'start',
      ))
      break
    case 'session.reasoning.delta':
      setAssistant(next, updateTextPart(
        ensureAssistant(next, event.data.assistant_message_id),
        event.data.ordinal,
        'reasoning',
        event.data.delta,
        'delta',
      ))
      break
    case 'session.reasoning.ended':
      setAssistant(next, updateTextPart(
        ensureAssistant(next, event.data.assistant_message_id),
        event.data.ordinal,
        'reasoning',
        event.data.text,
        'end',
      ))
      break
    case 'session.tool.input.started':
      setAssistant(next, ensureToolPart(
        ensureAssistant(next, event.data.assistant_message_id),
        event.data.id,
        event.data.name,
      ))
      break
    case 'session.tool.input.delta':
      setAssistant(next, updateToolPart(
        ensureAssistant(next, event.data.assistant_message_id),
        event.data.id,
        'tool',
        (part) => ({
          ...part,
          state: part.state.status === 'streaming'
            ? { status: 'streaming', input: String(part.state.input || '') + event.data.delta }
            : part.state,
        }),
      ))
      break
    case 'session.tool.input.ended':
      setAssistant(next, updateToolPart(
        ensureAssistant(next, event.data.assistant_message_id),
        event.data.id,
        'tool',
        (part) => ({ ...part, state: { status: 'streaming', input: event.data.text } }),
      ))
      break
    case 'session.tool.called':
      setAssistant(next, updateToolPart(
        ensureAssistant(next, event.data.assistant_message_id),
        event.data.id,
        'tool',
        (part) => ({
          ...part,
          state: { status: 'running', input: event.data.input, metadata: {} },
        }),
      ))
      break
    case 'session.tool.progress':
      setAssistant(next, updateToolPart(
        ensureAssistant(next, event.data.assistant_message_id),
        event.data.id,
        'tool',
        (part) => ({
          ...part,
          state: part.state.status === 'running'
            ? { ...part.state, metadata: event.data.metadata }
            : part.state,
        }),
      ))
      break
    case 'session.tool.success':
      setAssistant(next, updateToolPart(
        ensureAssistant(next, event.data.assistant_message_id),
        event.data.id,
        'tool',
        (part) => ({
          ...part,
          state: {
            status: 'completed',
            input: part.state.status === 'running' ? part.state.input : {},
            content: event.data.content,
            metadata: event.data.metadata,
          },
        }),
      ))
      break
    case 'session.tool.failed':
      setAssistant(next, updateToolPart(
        ensureAssistant(next, event.data.assistant_message_id),
        event.data.id,
        'tool',
        (part) => ({
          ...part,
          state: {
            status: 'error',
            input: part.state.status === 'running' ? part.state.input : {},
            error: event.data.error,
            content: event.data.content,
            metadata: event.data.metadata,
          },
        }),
      ))
      break
    case 'session.plan.updated': {
      const current = next.plan
      if (
        current
        && current.plan_id === event.data.plan_id
        && current.revision >= event.data.revision
      ) {
        break
      }
      next.plan = {
        plan_id: event.data.plan_id,
        revision: event.data.revision,
        tier: event.data.tier ?? null,
        steps: event.data.steps.map(step => ({ ...step })),
      }
      break
    }
    case 'session.compaction.started':
      next.compaction = {
        reason: event.data.reason,
        status: 'running',
        text: '',
        error: '',
      }
      break
    case 'session.compaction.delta':
      next.compaction = {
        reason: next.compaction?.reason ?? 'auto',
        status: 'running',
        text: (next.compaction?.text ?? '') + event.data.text,
        error: '',
      }
      break
    case 'session.compaction.ended':
      next.compaction = {
        reason: event.data.reason,
        status: 'completed',
        text: event.data.text,
        error: '',
      }
      break
    case 'session.compaction.failed':
      next.compaction = {
        reason: event.data.reason,
        status: 'failed',
        text: '',
        error: event.data.error.message,
      }
      break
    case 'session.message.content.updated': {
      const index = messageIndex(next, event.data.message_id)
      if (index >= 0) {
        const message = next.messages[index]!
        if (message.type === 'assistant') {
          next.messages[index] = { ...message, content: event.data.content }
        }
      }
      break
    }
    case 'session.usage.updated':
      if (next.info) {
        next.info = {
          ...next.info,
          cost: event.data.cost,
          tokens: event.data.tokens,
        }
      }
      break
    case 'permission.asked':
      upsertPermission(next, event.data)
      break
    case 'permission.replied':
      next.permissions = next.permissions.filter((item) => item.id !== event.data.request_id)
      break
    case 'form.created':
      upsertForm(next, event.data)
      break
    case 'form.replied':
      resolveForm(next, event.data.form_id, formRevision(event.data.revision))
      break
    case 'form.cancelled':
      resolveForm(next, event.data.form_id, formRevision(event.data.revision))
      break
    case 'session.synthetic': {
      const metadata = event.data.metadata ?? {}
      const warningId = typeof metadata.warning_id === 'string' && metadata.warning_id
        ? metadata.warning_id
        : `synthetic_${event.id}`
      if (messageIndex(next, warningId) < 0) {
        next.messages.push({
          type: 'synthetic',
          id: warningId,
          time_created: event.created,
          text: event.data.text,
          description: event.data.description ?? null,
          metadata,
        })
      }
      break
    }
    default:
      break
  }
  return next
}

function deltaIdentity(event: V2Event): string | null {
  if (event.type !== 'session.text.delta' && event.type !== 'session.reasoning.delta') {
    return null
  }
  return `${event.type}:${event.data.session_id}:${event.data.assistant_message_id}:${event.data.ordinal}`
}

function isCoalescibleDelta(event: V2Event): event is CoalescibleDeltaEvent {
  return event.type === 'session.text.delta' || event.type === 'session.reasoning.delta'
}

function mergeDeltas(events: CoalescibleDeltaEvent[]): CoalescibleDeltaEvent {
  const first = events[0]!
  if (first.type === 'session.text.delta') {
    const textEvents = events.filter(
      (event): event is TextDeltaEvent => event.type === 'session.text.delta',
    )
    return {
      ...first,
      data: { ...first.data, delta: textEvents.map(event => event.data.delta).join('') },
    }
  }
  const reasoningEvents = events.filter(
    (event): event is ReasoningDeltaEvent => event.type === 'session.reasoning.delta',
  )
  return {
    ...first,
    data: { ...first.data, delta: reasoningEvents.map(event => event.data.delta).join('') },
  }
}

export function applyV2Events(
  runtime: V2SessionRuntime,
  events: V2Event[],
): V2SessionRuntime {
  let next = runtime
  for (let index = 0; index < events.length;) {
    const first = events[index]!
    const identity = deltaIdentity(first)
    if (identity === null) {
      next = applyV2Event(next, first)
      index += 1
      continue
    }

    const group: V2Event[] = [first]
    index += 1
    while (index < events.length && deltaIdentity(events[index]!) === identity) {
      group.push(events[index]!)
      index += 1
    }

    const knownIds = new Set(next.seenEventIds)
    const unique: CoalescibleDeltaEvent[] = []
    for (const candidate of group) {
      if (!isCoalescibleDelta(candidate) || knownIds.has(candidate.id)) continue
      knownIds.add(candidate.id)
      unique.push(candidate)
    }
    if (!unique.length) continue

    const merged = mergeDeltas(unique)
    next = applyV2Event(next, merged)
    for (const event of unique) {
      if (event.id !== merged.id) next.seenEventIds.push(event.id)
      if (event.durable?.aggregate_id === next.id) {
        next.lastDurableSeq = Math.max(next.lastDurableSeq, event.durable.seq)
      }
    }
    if (next.seenEventIds.length > MAX_SEEN_EVENTS) {
      next.seenEventIds.splice(0, next.seenEventIds.length - MAX_SEEN_EVENTS)
    }
  }
  return next
}
