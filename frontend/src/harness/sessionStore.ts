import { defineStore } from 'pinia'
import { ref } from 'vue'

import {
  getSession,
  getSessionPlan,
  listForms,
  listInbox,
  listMessages,
  listPermissions,
  prompt as promptApi,
  replaySessionEventsPage,
} from '../api/v2'
import type {
  FormInfo,
  InboxInfo,
  PromptInput,
  PlanUpdatedData,
  SessionInfoV2,
  UserMessage,
  V2Event,
} from '../contracts/v2'
import { getV2EventStream, type V2EventStreamStatus } from './eventStream'
import {
  applyV2Event,
  applyV2Events,
  emptyRuntime,
  eventSessionId,
  type LivePlan,
  type V2SessionRuntime,
} from './runtime'

const ERROR_DISMISS_MS = 15_000
const REPLAY_PAGE_LIMIT = 500
const HYDRATE_RETRY_BASE_MS = 1_000
const HYDRATE_RETRY_MAX_MS = 30_000
const DELTA_BATCH_MS = 16
const BATCHED_DELTA_TYPES = new Set(['session.text.delta', 'session.reasoning.delta'])
const TERMINAL_EVENT_TYPES = new Set([
  'session.execution.succeeded',
  'session.execution.failed',
  'session.execution.interrupted',
  'session.compaction.ended',
  'session.compaction.failed',
])
const errorDismissTimers = new Map<string, ReturnType<typeof setTimeout>>()
const hydrateRetryAttempts = new Map<string, number>()

function _livePlan(plan: PlanUpdatedData): LivePlan {
  return {
    plan_id: plan.plan_id,
    revision: plan.revision,
    tier: plan.tier ?? null,
    steps: plan.steps.map(step => ({ ...step })),
  }
}

export const useV2SessionStore = defineStore('v2Session', () => {
  const runtimes = ref<Record<string, V2SessionRuntime>>({})
  const activeSessionId = ref<string | null>(null)
  const connectionStatus = ref<V2EventStreamStatus>('idle')
  const hydrating = new Set<string>()
  const buffers = new Map<string, V2Event[]>()
  const pendingDeltas = new Map<string, V2Event[]>()
  const pendingDeltaTimers = new Map<string, ReturnType<typeof setTimeout>>()
  const hydrateRetryTimers = new Map<string, ReturnType<typeof setTimeout>>()
  let started = false
  let unsubscribeEvent: (() => void) | null = null
  let unsubscribeConnected: (() => void) | null = null
  let unsubscribeStatus: (() => void) | null = null
  let onlineHandler: (() => void) | null = null
  let visibilityHandler: (() => void) | null = null

  function ensureRuntime(sessionId: string): V2SessionRuntime {
    let runtime = runtimes.value[sessionId]
    if (!runtime) {
      runtime = emptyRuntime(sessionId)
      runtimes.value[sessionId] = runtime
    }
    return runtime
  }

  function getRuntime(sessionId: string): V2SessionRuntime | undefined {
    return runtimes.value[sessionId]
  }

  function clearError(sessionId: string): void {
    const timer = errorDismissTimers.get(sessionId)
    if (timer) {
      clearTimeout(timer)
      errorDismissTimers.delete(sessionId)
    }
    const runtime = runtimes.value[sessionId]
    if (runtime?.error) setRuntime({ ...runtime, error: null })
  }

  function scheduleErrorDismiss(sessionId: string): void {
    const existing = errorDismissTimers.get(sessionId)
    if (existing) clearTimeout(existing)
    errorDismissTimers.set(sessionId, setTimeout(() => {
      errorDismissTimers.delete(sessionId)
      clearError(sessionId)
    }, ERROR_DISMISS_MS))
  }

  function setRuntime(runtime: V2SessionRuntime): void {
    runtimes.value[runtime.id] = runtime
  }

  function scheduleHydrateRetry(sessionId: string): void {
    if (!started || hydrateRetryTimers.has(sessionId)) return
    const attempt = hydrateRetryAttempts.get(sessionId) ?? 0
    const delay = Math.min(
      HYDRATE_RETRY_BASE_MS * (2 ** attempt),
      HYDRATE_RETRY_MAX_MS,
    )
    hydrateRetryAttempts.set(sessionId, attempt + 1)
    hydrateRetryTimers.set(sessionId, setTimeout(() => {
      hydrateRetryTimers.delete(sessionId)
      void hydrate(sessionId)
    }, delay))
  }

  function clearHydrateRetry(sessionId: string): void {
    const timer = hydrateRetryTimers.get(sessionId)
    if (timer !== undefined) clearTimeout(timer)
    hydrateRetryTimers.delete(sessionId)
  }

  function flushPendingDeltas(sessionId: string): void {
    const timer = pendingDeltaTimers.get(sessionId)
    if (timer !== undefined) {
      clearTimeout(timer)
      pendingDeltaTimers.delete(sessionId)
    }
    const events = pendingDeltas.get(sessionId)
    if (!events?.length) return
    pendingDeltas.delete(sessionId)
    const runtime = runtimes.value[sessionId]
    if (!runtime?.hydrated || hydrating.has(sessionId) || buffers.has(sessionId)) {
      const buffer = buffers.get(sessionId) ?? []
      buffer.push(...events)
      buffers.set(sessionId, buffer)
      return
    }
    setRuntime(applyV2Events(runtime, events))
  }

  async function replayFromCursor(sessionId: string, cursor: number): Promise<V2SessionRuntime | undefined> {
    const runtime = runtimes.value[sessionId]
    if (!runtime?.hydrated) return hydrate(sessionId)
    const events = await replayEventsAfterCursor(sessionId, cursor)
    const current = runtimes.value[sessionId]
    if (!current?.hydrated) return hydrate(sessionId)
    const next = applyV2Events(current, events)
    setRuntime(next)
    return next
  }

  async function replayEventsAfterCursor(sessionId: string, cursor: number): Promise<V2Event[]> {
    const events: V2Event[] = []
    let afterSeq = cursor
    while (true) {
      const page = await replaySessionEventsPage(sessionId, afterSeq, REPLAY_PAGE_LIMIT)
      events.push(...page.events)
      if (page.cursor.next == null) return events
      if (page.cursor.next <= afterSeq) {
        throw new Error(`event replay cursor did not advance for ${sessionId}`)
      }
      afterSeq = page.cursor.next
    }
  }

  function apply(event: V2Event): void {
    const sessionId = eventSessionId(event)
    if (!sessionId) return
    if (event.type === 'session.execution.failed') scheduleErrorDismiss(sessionId)
    const runtime = ensureRuntime(sessionId)
    if (!runtime.hydrated || hydrating.has(sessionId) || buffers.has(sessionId)) {
      const buffer = buffers.get(sessionId) ?? []
      buffer.push(event)
      buffers.set(sessionId, buffer)
      if (!hydrating.has(sessionId) && !hydrateRetryTimers.has(sessionId)) {
        void hydrate(sessionId)
      }
      return
    }
    if (BATCHED_DELTA_TYPES.has(event.type)) {
      const pending = pendingDeltas.get(sessionId) ?? []
      pending.push(event)
      pendingDeltas.set(sessionId, pending)
      if (!pendingDeltaTimers.has(sessionId)) {
        pendingDeltaTimers.set(
          sessionId,
          setTimeout(() => flushPendingDeltas(sessionId), DELTA_BATCH_MS),
        )
      }
      return
    }
    flushPendingDeltas(sessionId)
    const current = runtimes.value[sessionId] ?? runtime
    setRuntime(applyV2Event(current, event))
    if (TERMINAL_EVENT_TYPES.has(event.type)) {
      if (event.type === 'session.execution.succeeded') {
        // 成功终态必须以权威消息为准重新 hydrate：实时回合把工具轮与最终答案合并在
        // 同一条活动 assistant 上，完成后该条含 tool part 会被时间线过滤；只 replay
        // 事件不会拉取投影后的最终答案消息，导致“任务完成后空白，刷新才出现”。
        void hydrate(sessionId).catch(() => {})
      } else {
        const cursor = runtimes.value[sessionId]?.lastDurableSeq ?? 0
        if (cursor > 0) void replayFromCursor(sessionId, cursor).catch(() => { void hydrate(sessionId) })
        else void hydrate(sessionId)
      }
    }
  }

  async function hydrate(sessionId: string): Promise<V2SessionRuntime | undefined> {
    if (hydrating.has(sessionId)) return runtimes.value[sessionId]
    clearHydrateRetry(sessionId)
    hydrating.add(sessionId)
    if (!buffers.has(sessionId)) buffers.set(sessionId, [])
    try {
      flushPendingDeltas(sessionId)
      const previous = runtimes.value[sessionId]
      const cursor = previous?.lastDurableSeq ?? 0
      const [info, messages, inbox, permissions, forms, plan, replayed] = await Promise.all([
        getSession(sessionId),
        listMessages(sessionId, { limit: 500, order: 'asc' }),
        listInbox(sessionId),
        listPermissions(sessionId).catch(() => []),
        listForms(sessionId, 'pending').catch(() => []),
        getSessionPlan(sessionId).catch(() => null),
        cursor > 0
          ? replayEventsAfterCursor(sessionId, cursor)
          : Promise.resolve([] as V2Event[]),
      ])
      const fetchedIds = new Set(messages.data.map(message => message.id))
      const preservedOlder = previous?.hasLoadedOlderMessages
        ? previous.messages.filter(message => !fetchedIds.has(message.id))
        : []
      const resolvedForms = previous ? { ...previous.resolvedForms } : {}
      const base: V2SessionRuntime = {
        ...emptyRuntime(sessionId),
        info,
        status: { type: info.status },
        messages: [...preservedOlder, ...messages.data],
        inbox,
        permissions,
        forms: forms.filter(
          (form: FormInfo) => form.state === 'pending' && (resolvedForms[form.id] ?? -1) < form.revision,
        ),
        plan: info.status === 'busy' || info.status === 'retry'
          ? (plan ? _livePlan(plan) : null)
          : null,
        hydrated: true,
        hasOlderMessages: Boolean(messages.cursor?.previous),
        olderCursor: messages.cursor?.previous ?? null,
        hasLoadedOlderMessages: previous?.hasLoadedOlderMessages ?? false,
        loadingOlderMessages: false,
        seenEventIds: previous?.seenEventIds.slice() ?? [],
        resolvedForms,
        lastDurableSeq: cursor,
      }
      base.error = previous?.error ?? null
      if (info.status === 'busy' || info.status === 'retry') {
        // opencode 语义：messages 快照是真相。刷新/重连后，若没有内存中的
        // activeAssistantId，就用最后一条 assistant 消息接续渲染进行中的回合。
        const previousActive = previous?.activeAssistantId ?? null
        const hasPreviousActive = previousActive
          ? base.messages.some(message => message.id === previousActive)
          : false
        const lastAssistant = [...base.messages]
          .reverse()
          .find(message => message.type === 'assistant')
        base.activeAssistantId = hasPreviousActive
          ? previousActive
          : (lastAssistant?.id ?? null)
        base.compaction = previous?.compaction ?? null
      }
      let next = applyV2Events(base, replayed)
      const buffered = buffers.get(sessionId) ?? []
      next = applyV2Events(next, buffered)
      setRuntime(next)
      buffers.delete(sessionId)
      hydrateRetryAttempts.delete(sessionId)
      return next
    } catch {
      scheduleHydrateRetry(sessionId)
      return runtimes.value[sessionId]
    } finally {
      hydrating.delete(sessionId)
    }
  }

  async function hydrateAllKnown(): Promise<void> {
    const ids = Object.keys(runtimes.value)
    await Promise.all(ids.map((id) => hydrate(id)))
  }

  async function loadOlderMessages(sessionId: string): Promise<number> {
    const runtime = runtimes.value[sessionId]
    const beforeSeq = runtime?.olderCursor
    if (!runtime?.hydrated || !runtime.hasOlderMessages || !beforeSeq || runtime.loadingOlderMessages) {
      return 0
    }

    setRuntime({ ...runtime, loadingOlderMessages: true })
    try {
      const page = await listMessages(sessionId, {
        limit: 500,
        order: 'asc',
        beforeSeq,
      })
      const current = runtimes.value[sessionId]
      if (!current) return 0

      const currentIds = new Set(current.messages.map(message => message.id))
      const additions = page.data.filter(message => !currentIds.has(message.id))
      const cursorIsCurrent = current.olderCursor === beforeSeq
      setRuntime({
        ...current,
        messages: [...additions, ...current.messages],
        hasOlderMessages: cursorIsCurrent
          ? Boolean(page.cursor?.previous)
          : current.hasOlderMessages,
        olderCursor: cursorIsCurrent
          ? (page.cursor?.previous ?? null)
          : current.olderCursor,
        hasLoadedOlderMessages: true,
        loadingOlderMessages: false,
      })
      return additions.length
    } catch (error) {
      const current = runtimes.value[sessionId]
      if (current) setRuntime({ ...current, loadingOlderMessages: false })
      throw error
    }
  }

  function start(): void {
    if (started) return
    started = true
    const stream = getV2EventStream()
    unsubscribeEvent = stream.subscribe((event) => apply(event))
    unsubscribeConnected = stream.onConnected(() => {
      void hydrateAllKnown()
    })
    if (typeof stream.onStatus === 'function') {
      unsubscribeStatus = stream.onStatus((status) => {
        connectionStatus.value = status
      })
    }
    if (typeof window !== 'undefined') {
      onlineHandler = () => stream.reconnectNow?.()
      visibilityHandler = () => {
        if (typeof document !== 'undefined' && document.visibilityState === 'visible') {
          stream.reconnectNow?.()
        }
      }
      window.addEventListener('online', onlineHandler)
      if (typeof document !== 'undefined') {
        document.addEventListener('visibilitychange', visibilityHandler)
      }
    }
    stream.start()
  }

  function stop(): void {
    for (const sessionId of pendingDeltas.keys()) flushPendingDeltas(sessionId)
    started = false
    unsubscribeEvent?.()
    unsubscribeConnected?.()
    unsubscribeStatus?.()
    unsubscribeEvent = null
    unsubscribeConnected = null
    unsubscribeStatus = null
    if (typeof window !== 'undefined') {
      if (onlineHandler) window.removeEventListener('online', onlineHandler)
      if (visibilityHandler && typeof document !== 'undefined') {
        document.removeEventListener('visibilitychange', visibilityHandler)
      }
    }
    onlineHandler = null
    visibilityHandler = null
    connectionStatus.value = 'idle'
    for (const timer of errorDismissTimers.values()) clearTimeout(timer)
    errorDismissTimers.clear()
    for (const timer of hydrateRetryTimers.values()) clearTimeout(timer)
    hydrateRetryTimers.clear()
    getV2EventStream().stop()
  }

  async function send(sessionId: string, body: PromptInput): Promise<InboxInfo> {
    const item = await promptApi(sessionId, body)
    const runtime = ensureRuntime(sessionId)
    // 立即把用户消息放进时间线（与历史消息同一套渲染），否则发送后到回合结束
    // hydration 之前看不到自己这条消息，样式也与上方的用户消息不一致。
    const messages = runtime.messages.slice()
    if (item.item.type === 'user' && !messages.some((msg) => msg.id === item.id)) {
      const payload = item.item.payload
      const user: UserMessage = {
        type: 'user',
        id: item.id,
        time_created: item.time_created || Date.now(),
        text: body.text || payload.text,
        files: body.files ?? payload.files,
        agents: body.agents ?? payload.agents,
        skills: body.skills ?? payload.skills,
        metadata: body.metadata ?? payload.metadata,
        voice: body.voice ?? null,
      }
      messages.push(user)
    }
    setRuntime({ ...runtime, messages })
    return item
  }

  function setInbox(sessionId: string, item: InboxInfo): void {
    const runtime = ensureRuntime(sessionId)
    const index = runtime.inbox.findIndex((entry) => entry.id === item.id)
    const inbox = runtime.inbox.slice()
    if (index >= 0) inbox[index] = item
    else inbox.push(item)
    setRuntime({ ...runtime, inbox })
  }

  function removeInbox(sessionId: string, inboxId: string): void {
    const runtime = ensureRuntime(sessionId)
    setRuntime({
      ...runtime,
      inbox: runtime.inbox.filter((entry) => entry.id !== inboxId),
      messages: runtime.messages.filter((message) => message.id !== inboxId),
    })
  }

  function removeForm(sessionId: string, formId: string, revision: number = 0): void {
    const runtime = ensureRuntime(sessionId)
    setRuntime({
      ...runtime,
      forms: runtime.forms.filter((form) => form.id !== formId),
      resolvedForms: {
        ...runtime.resolvedForms,
        [formId]: Math.max(runtime.resolvedForms[formId] ?? -1, revision),
      },
    })
  }

  function setInfo(sessionId: string, info: SessionInfoV2): void {
    const runtime = ensureRuntime(sessionId)
    setRuntime({ ...runtime, info, status: { type: info.status } })
  }

  function setActive(sessionId: string | null): void {
    activeSessionId.value = sessionId
  }

  return {
    runtimes,
    activeSessionId,
    connectionStatus,
    ensureRuntime,
    getRuntime,
    clearError,
    apply,
    hydrate,
    hydrateAllKnown,
    loadOlderMessages,
    start,
    stop,
    send,
    setInbox,
    removeInbox,
    removeForm,
    setInfo,
    setActive,
  }
})
