import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

vi.mock('../../../src/api/v2', () => ({
  getSession: vi.fn(),
  getSessionPlan: vi.fn(),
  listForms: vi.fn(),
  listInbox: vi.fn(),
  listMessages: vi.fn(),
  listPermissions: vi.fn(),
  prompt: vi.fn(),
  replaySessionEventsPage: vi.fn(async (_id: string, afterSeq = 0) => ({ events: [], cursor: { after_seq: afterSeq, next: null } })),
}))

vi.mock('../../../src/v2/eventStream', () => ({
  getV2EventStream: () => ({
    subscribe: () => () => {},
    onConnected: () => () => {},
    start: () => {},
    stop: () => {},
  }),
}))

import {
  getSession,
  getSessionPlan,
  listForms,
  listInbox,
  listMessages,
  listPermissions,
  replaySessionEventsPage,
} from '../../../src/api/v2'
import type { FormInfo, InboxInfo, V2Event } from '../../../src/contracts/v2'
import { useV2SessionStore } from '../../../src/v2/sessionStore'

function inboxItem(delivery: 'steer' | 'queue'): InboxInfo {
  return {
    id: 'in1',
    session_id: 's1',
    item: { type: 'user', payload: { text: 'hi' }, delivery },
    status: 'pending',
    admitted_seq: 1,
    time_created: 1,
  }
}

describe('v2 session store inbox actions', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    vi.mocked(getSession).mockResolvedValue({ id: 's1', status: 'idle' } as never)
    vi.mocked(listMessages).mockResolvedValue({ data: [] } as never)
    vi.mocked(listInbox).mockResolvedValue([inboxItem('steer')] as never)
    vi.mocked(listPermissions).mockResolvedValue([] as never)
    vi.mocked(listForms).mockResolvedValue([] as never)
    vi.mocked(getSessionPlan).mockResolvedValue(null)
  })

  it('applies optimistic delivery change and cancel locally', async () => {
    const store = useV2SessionStore()
    await store.hydrate('s1')
    expect(store.getRuntime('s1')?.inbox[0]?.item.delivery).toBe('steer')

    store.setInbox('s1', inboxItem('queue'))
    expect(store.getRuntime('s1')?.inbox[0]?.item.delivery).toBe('queue')

    store.removeInbox('s1', 'in1')
    expect(store.getRuntime('s1')?.inbox).toEqual([])
  })

  it('loads older messages with the server cursor and preserves them on rehydrate', async () => {
    vi.mocked(listMessages)
      .mockResolvedValueOnce({
        data: [{ id: 'm2', type: 'user', text: 'latest' }],
        cursor: { previous: '3', next: null },
      } as never)
      .mockResolvedValueOnce({
        data: [{ id: 'm1', type: 'user', text: 'older' }],
        cursor: { previous: '1', next: null },
      } as never)
      .mockResolvedValueOnce({
        data: [
          { id: 'm2', type: 'user', text: 'latest' },
          { id: 'm3', type: 'user', text: 'newer' },
        ],
        cursor: { previous: '2', next: null },
      } as never)
    const store = useV2SessionStore()

    await store.hydrate('s1')
    expect(await store.loadOlderMessages('s1')).toBe(1)
    expect(listMessages).toHaveBeenNthCalledWith(2, 's1', {
      limit: 500,
      order: 'asc',
      beforeSeq: '3',
    })
    expect(store.getRuntime('s1')?.messages.map(message => message.id)).toEqual(['m1', 'm2'])

    await store.hydrate('s1')
    expect(store.getRuntime('s1')?.messages.map(message => message.id)).toEqual(['m1', 'm2', 'm3'])
  })

  it('keeps execution error after terminal replay catch-up', async () => {
    const store = useV2SessionStore()
    await store.hydrate('s1')
    store.getRuntime('s1')!.lastDurableSeq = 5
    vi.mocked(listMessages).mockClear()
    vi.mocked(replaySessionEventsPage).mockResolvedValue({
      events: [{
        id: 'dur5', created: Date.now(), type: 'session.execution.failed',
        durable: { aggregate_id: 's1', seq: 5, version: 2 },
        data: { session_id: 's1', error: { type: 'execution_error', message: 'OpenAI 账户额度已用尽，请充值后重试' } },
      }] as never,
      cursor: { after_seq: 5, next: null },
    })
    store.apply({
      id: 'fail1', created: Date.now(), type: 'session.execution.failed',
      data: { session_id: 's1', error: { type: 'execution_error', message: 'OpenAI 账户额度已用尽，请充值后重试' } },
    } as never)
    await vi.waitFor(() => { expect(replaySessionEventsPage).toHaveBeenCalled() })
    await new Promise(resolve => setTimeout(resolve, 0))
    expect(store.getRuntime('s1')?.error?.message).toContain('额度已用')
    expect(listMessages).not.toHaveBeenCalled()
  })

  it('hydrates through every replay page before applying the snapshot', async () => {
    const store = useV2SessionStore()
    await store.hydrate('s1')
    store.getRuntime('s1')!.lastDurableSeq = 5
    vi.mocked(replaySessionEventsPage)
      .mockResolvedValueOnce({
        events: [{
          id: 'dur6',
          created: 6,
          type: 'session.agent.selected',
          data: { session_id: 's1', agent: 'first-page' },
          durable: { aggregate_id: 's1', seq: 6, version: 2 },
        }] as never,
        cursor: { after_seq: 5, next: 6 },
      })
      .mockResolvedValueOnce({
        events: [{
          id: 'dur7',
          created: 7,
          type: 'session.agent.selected',
          data: { session_id: 's1', agent: 'second-page' },
          durable: { aggregate_id: 's1', seq: 7, version: 2 },
        }] as never,
        cursor: { after_seq: 6, next: null },
      })

    await store.hydrate('s1')

    expect(replaySessionEventsPage).toHaveBeenNthCalledWith(1, 's1', 5, 500)
    expect(replaySessionEventsPage).toHaveBeenNthCalledWith(2, 's1', 6, 500)
    expect(store.getRuntime('s1')?.info?.agent).toBe('second-page')
    expect(store.getRuntime('s1')?.lastDurableSeq).toBe(7)
  })

  it('retains buffered events after hydration fails and applies them on retry', async () => {
    const store = useV2SessionStore()
    await store.hydrate('s1')
    store.getRuntime('s1')!.lastDurableSeq = 5

    let rejectReplay!: (error: Error) => void
    vi.mocked(replaySessionEventsPage).mockReturnValueOnce(new Promise((_, reject) => {
      rejectReplay = reject
    }) as never)
    const failedHydration = store.hydrate('s1')
    await vi.waitFor(() => { expect(replaySessionEventsPage).toHaveBeenCalled() })
    store.apply({
      id: 'buffered6',
      created: 6,
      type: 'session.agent.selected',
      data: { session_id: 's1', agent: 'buffered' },
      durable: { aggregate_id: 's1', seq: 6, version: 2 },
    } as never)
    rejectReplay(new Error('temporary replay failure'))
    await failedHydration

    store.apply({
      id: 'buffered7',
      created: 7,
      type: 'session.agent.selected',
      data: { session_id: 's1', agent: 'later-buffered' },
      durable: { aggregate_id: 's1', seq: 7, version: 2 },
    } as never)
    expect(store.getRuntime('s1')?.info?.agent).not.toBe('later-buffered')

    await store.hydrate('s1')

    expect(store.getRuntime('s1')?.info?.agent).toBe('later-buffered')
    expect(store.getRuntime('s1')?.lastDurableSeq).toBe(7)
  })

  it('falls back to full hydrate when replay pagination is stuck', async () => {
    const store = useV2SessionStore()
    await store.hydrate('s1')
    store.getRuntime('s1')!.lastDurableSeq = 5
    vi.mocked(replaySessionEventsPage).mockResolvedValue({ events: [], cursor: { after_seq: 5, next: 5 } })
    vi.mocked(getSession).mockClear()
    store.apply({ id: 'ok1', created: Date.now(), type: 'session.execution.succeeded', data: { session_id: 's1' } } as never)
    await vi.waitFor(() => { expect(getSession).toHaveBeenCalled() })
  })

  it('batches streamed text deltas and flushes before a following event', async () => {
    vi.useFakeTimers()
    try {
      const store = useV2SessionStore()
      await store.hydrate('s1')
      const startEvent = {
        id: 'text-start',
        created: Date.now(),
        type: 'session.text.started',
        data: { session_id: 's1', assistant_message_id: 'a1', ordinal: 0 },
      } satisfies V2Event
      store.apply(startEvent)
      const firstDelta = {
        id: 'text-delta-1',
        created: Date.now(),
        type: 'session.text.delta',
        data: { session_id: 's1', assistant_message_id: 'a1', ordinal: 0, delta: 'hel' },
      } satisfies V2Event
      const secondDelta = {
        id: 'text-delta-2',
        created: Date.now(),
        type: 'session.text.delta',
        data: { session_id: 's1', assistant_message_id: 'a1', ordinal: 0, delta: 'lo' },
      } satisfies V2Event
      store.apply(firstDelta)
      store.apply(secondDelta)
      expect(store.getRuntime('s1')?.messages.find(message => message.id === 'a1')).toMatchObject({
        type: 'assistant',
        content: [{ type: 'text', text: '' }],
      })

      const endEvent = {
        id: 'text-end',
        created: Date.now(),
        type: 'session.text.ended',
        data: { session_id: 's1', assistant_message_id: 'a1', ordinal: 0, text: 'hello' },
      } satisfies V2Event
      store.apply(endEvent)
      const assistant = store.getRuntime('s1')?.messages.find(message => message.id === 'a1')
      expect(assistant).toMatchObject({
        type: 'assistant',
        content: [{ type: 'text', text: 'hello' }],
      })
      expect(store.getRuntime('s1')?.seenEventIds).toEqual(
        expect.arrayContaining(['text-delta-1', 'text-delta-2', 'text-end']),
      )
    } finally {
      vi.useRealTimers()
    }
  })

  it('buffers live deltas that arrive during hydrate instead of losing them on replacement', async () => {
    vi.useFakeTimers()
    try {
      const store = useV2SessionStore()
      await store.hydrate('s1')
      let resolveMessages!: (page: Awaited<ReturnType<typeof listMessages>>) => void
      const pendingMessages = new Promise<Awaited<ReturnType<typeof listMessages>>>((resolve) => {
        resolveMessages = resolve
      })
      vi.mocked(listMessages).mockReturnValueOnce(pendingMessages)

      const hydration = store.hydrate('s1')
      const delta = {
        id: 'during-hydrate',
        created: Date.now(),
        type: 'session.text.delta',
        data: { session_id: 's1', assistant_message_id: 'a1', ordinal: 0, delta: 'live' },
      } satisfies V2Event
      store.apply(delta)
      await vi.advanceTimersByTimeAsync(16)
      resolveMessages({ data: [], cursor: { previous: null, next: null } })
      await hydration

      expect(store.getRuntime('s1')?.messages.find(message => message.id === 'a1')).toMatchObject({
        type: 'assistant',
        content: [{ type: 'text', text: 'live' }],
      })
    } finally {
      vi.useRealTimers()
    }
  })

  it('preserves live events that arrive while replay is in flight', async () => {
    const store = useV2SessionStore()
    await store.hydrate('s1')
    store.getRuntime('s1')!.lastDurableSeq = 5

    let finishReplay!: (value: {
      events: never[]
      cursor: { after_seq: number; next: null }
    }) => void
    vi.mocked(replaySessionEventsPage).mockReturnValueOnce(new Promise((resolve) => {
      finishReplay = resolve
    }) as never)

    store.apply({
      id: 'compact_done',
      created: Date.now(),
      type: 'session.compaction.ended',
      data: { session_id: 's1', reason: 'auto', text: 'summary' },
    } as never)
    await vi.waitFor(() => { expect(replaySessionEventsPage).toHaveBeenCalled() })

    store.apply({
      id: 'live_start',
      created: Date.now(),
      type: 'session.text.started',
      data: { session_id: 's1', assistant_message_id: 'a1', ordinal: 0 },
    } as never)
    store.apply({
      id: 'live_delta',
      created: Date.now(),
      type: 'session.text.delta',
      data: { session_id: 's1', assistant_message_id: 'a1', ordinal: 0, delta: 'live' },
    } as never)

    finishReplay({
      events: [{
        id: 'replayed_notice',
        created: Date.now(),
        type: 'session.synthetic',
        data: { session_id: 's1', text: 'replayed', metadata: { warning_id: 'notice1' } },
      }] as never[],
      cursor: { after_seq: 5, next: null },
    })
    await vi.waitFor(() => {
      expect(store.getRuntime('s1')?.messages.some(message => message.id === 'notice1')).toBe(true)
    })

    const assistant = store.getRuntime('s1')?.messages.find(message => message.id === 'a1')
    expect(assistant?.type).toBe('assistant')
    if (assistant?.type === 'assistant') {
      expect(assistant.content).toContainEqual({ type: 'text', text: 'live', ordinal: 0 })
    }
  })

  it('auto-dismisses the execution error after 15 seconds and resets on a new failure', async () => {
    const failure = (id: string) => ({
      id,
      created: Date.now(),
      type: 'session.execution.failed',
      data: {
        session_id: 's1',
        error: { type: 'execution_error', message: 'OpenAI 账户额度已用尽，请充值后重试' },
      },
    } as never)
    vi.useFakeTimers()
    try {
      const store = useV2SessionStore()
      await store.hydrate('s1')
      store.apply(failure('fail_a'))
      expect(store.getRuntime('s1')?.error?.message).toContain('额度已用')

      await vi.advanceTimersByTimeAsync(14_000)
      store.apply(failure('fail_b'))
      await vi.advanceTimersByTimeAsync(14_000)
      expect(store.getRuntime('s1')?.error?.message).toContain('额度已用')

      await vi.advanceTimersByTimeAsync(1_000)
      expect(store.getRuntime('s1')?.error).toBeNull()
    } finally {
      vi.useRealTimers()
    }
  })

  it('hydrates persisted plan snapshot for a running session', async () => {
    vi.mocked(getSession).mockResolvedValue({ id: 's1', status: 'busy' } as never)
    vi.mocked(getSessionPlan).mockResolvedValue({
      session_id: 's1',
      plan_id: 'plan_1',
      revision: 4,
      tier: 'serial',
      steps: [{ id: 's1', title: '读取文件', status: 'completed' }],
    })
    const store = useV2SessionStore()
    await store.hydrate('s1')
    expect(store.getRuntime('s1')?.plan).toEqual({
      plan_id: 'plan_1',
      revision: 4,
      tier: 'serial',
      steps: [{ id: 's1', title: '读取文件', status: 'completed' }],
    })
  })

  it('ignores a persisted plan snapshot when the session is idle', async () => {
    vi.mocked(getSessionPlan).mockResolvedValue({
      session_id: 's1',
      plan_id: 'plan_1',
      revision: 4,
      tier: 'serial',
      steps: [{ id: 's1', title: '读取文件', status: 'pending' }],
    })
    const store = useV2SessionStore()
    await store.hydrate('s1')
    expect(store.getRuntime('s1')?.plan).toBeNull()
  })

  it('hydrates the running assistant message after refresh for busy sessions', async () => {
    vi.mocked(getSession).mockResolvedValue({ id: 's1', status: 'busy' } as never)
    vi.mocked(listInbox).mockResolvedValue([] as never)
    vi.mocked(listMessages).mockResolvedValue({
      data: [
        { id: 'u1', type: 'user', text: 'hello' },
        {
          id: 'a1',
          type: 'assistant',
          content: [{ type: 'text', text: 'partial answer', ordinal: 0 }],
        },
      ],
    } as never)
    const store = useV2SessionStore()
    await store.hydrate('s1')
    expect(store.getRuntime('s1')?.activeAssistantId).toBe('a1')

    vi.mocked(getSession).mockResolvedValue({ id: 's1', status: 'idle' } as never)
    await store.hydrate('s1')
    expect(store.getRuntime('s1')?.activeAssistantId).toBeNull()
  })

  it('hydrates only pending forms and can remove them locally', async () => {
    vi.mocked(listForms).mockResolvedValue([
      { id: 'old', session_id: 's1', title: 'old', fields: [], state: 'replied', response: {}, revision: 1 },
      { id: 'live', session_id: 's1', title: 'live', fields: [], state: 'pending', response: {}, revision: 0 },
    ] as FormInfo[])
    const store = useV2SessionStore()
    await store.hydrate('s1')
    expect(listForms).toHaveBeenCalledWith('s1', 'pending')
    expect(store.getRuntime('s1')?.forms.map((form) => form.id)).toEqual(['live'])

    store.removeForm('s1', 'live', 1)
    expect(store.getRuntime('s1')?.forms).toEqual([])

    await store.hydrate('s1')
    expect(store.getRuntime('s1')?.forms).toEqual([])
  })
})

