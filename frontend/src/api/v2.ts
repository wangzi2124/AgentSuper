import type {
  FormInfo,
  InboxInfo,
  MessageV2,
  ModelRef,
  PermissionRequest,
  PlanUpdatedData,
  PromptInput,
  SessionInfoV2,
  V2Event,
} from '../contracts/v2'
import { apiRequest } from './errors'

const BASE = '/api/v2'

function unwrap<T>(payload: unknown): T {
  if (payload && typeof payload === 'object' && 'data' in payload) {
    return (payload as { data: T }).data
  }
  return payload as T
}

async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  const payload = await apiRequest<unknown>(BASE + path, options)
  return unwrap<T>(payload)
}

function json(method: string, body?: unknown): RequestInit {
  return {
    method,
    headers: { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  }
}

export interface SessionCreateV2 {
  id?: string
  parent_id?: string | null
  title?: string
  agent?: string | null
  model?: ModelRef | null
  directory?: string | null
}

export interface SessionPatchV2 {
  title?: string
  metadata?: Record<string, unknown>
  archived?: boolean
}

export interface SessionListParams {
  limit?: number
  order?: 'asc' | 'desc'
  search?: string
  archived?: boolean
  parentID?: string
}

export interface MessageListResponse {
  data: MessageV2[]
  cursor: { previous: string | null; next: string | null }
}

export async function createSession(body: SessionCreateV2): Promise<SessionInfoV2> {
  return request('/session', json('POST', body))
}

export async function listSessions(params: SessionListParams = {}): Promise<SessionInfoV2[]> {
  const query = new URLSearchParams()
  if (params.limit != null) query.set('limit', String(params.limit))
  if (params.order) query.set('order', params.order)
  if (params.search) query.set('search', params.search)
  if (params.archived != null) query.set('archived', String(params.archived))
  if (params.parentID) query.set('parentID', params.parentID)
  const suffix = query.toString() ? `?${query}` : ''
  return request(`/session${suffix}`)
}

export async function getSession(sessionId: string): Promise<SessionInfoV2> {
  return request(`/session/${encodeURIComponent(sessionId)}`)
}

export async function getSessionPlan(sessionId: string): Promise<PlanUpdatedData | null> {
  return request(`/session/${encodeURIComponent(sessionId)}/plan`)
}

export async function updateSession(
  sessionId: string,
  body: SessionPatchV2,
): Promise<SessionInfoV2> {
  return request(`/session/${encodeURIComponent(sessionId)}`, json('PATCH', body))
}

export async function deleteSession(sessionId: string): Promise<void> {
  await request(`/session/${encodeURIComponent(sessionId)}`, { method: 'DELETE' })
}

export async function prompt(
  sessionId: string,
  body: PromptInput,
): Promise<InboxInfo> {
  return request(`/session/${encodeURIComponent(sessionId)}/prompt`, json('POST', body))
}

export async function listInbox(sessionId: string, includeResolved = false): Promise<InboxInfo[]> {
  const suffix = includeResolved ? '?include_resolved=true' : ''
  return request(`/session/${encodeURIComponent(sessionId)}/inbox${suffix}`)
}

export async function updateInboxDelivery(
  sessionId: string,
  inboxId: string,
  delivery: 'steer' | 'queue',
): Promise<InboxInfo> {
  return request(
    `/session/${encodeURIComponent(sessionId)}/inbox/${encodeURIComponent(inboxId)}`,
    json('PATCH', { delivery }),
  )
}

export async function cancelInbox(sessionId: string, inboxId: string): Promise<void> {
  await request(
    `/session/${encodeURIComponent(sessionId)}/inbox/${encodeURIComponent(inboxId)}`,
    { method: 'DELETE' },
  )
}

export async function interruptSession(sessionId: string, resume = false): Promise<boolean> {
  const suffix = resume ? '?resume=true' : ''
  const data = await request<{ interrupted: boolean }>(
    `/session/${encodeURIComponent(sessionId)}/interrupt${suffix}`,
    json('POST'),
  )
  return !!data.interrupted
}

export async function listMessages(
  sessionId: string,
  params: {
    limit?: number
    order?: 'asc' | 'desc'
    type?: string
    beforeSeq?: string | number
  } = {},
): Promise<MessageListResponse> {
  const query = new URLSearchParams()
  if (params.limit != null) query.set('limit', String(params.limit))
  if (params.order) query.set('order', params.order)
  if (params.type) query.set('type', params.type)
  if (params.beforeSeq != null) query.set('before_seq', String(params.beforeSeq))
  const suffix = query.toString() ? `?${query}` : ''
  return apiRequest<MessageListResponse>(
    `${BASE}/session/${encodeURIComponent(sessionId)}/message${suffix}`,
  )
}

export async function compactSession(sessionId: string): Promise<InboxInfo> {
  return request(`/session/${encodeURIComponent(sessionId)}/compact`, json('POST'))
}

export async function stageRevert(
  sessionId: string,
  messageId: string,
  files = false,
): Promise<{ message_id: string; files: boolean }> {
  return request(
    `/session/${encodeURIComponent(sessionId)}/revert/stage`,
    json('POST', { message_id: messageId, files }),
  )
}

export async function commitRevert(sessionId: string, messageId: string): Promise<unknown> {
  return request(
    `/session/${encodeURIComponent(sessionId)}/revert/commit`,
    json('POST', { message_id: messageId }),
  )
}

export async function clearRevert(sessionId: string): Promise<void> {
  await request(`/session/${encodeURIComponent(sessionId)}/revert`, { method: 'DELETE' })
}

export async function forkSession(
  sessionId: string,
  before?: string,
): Promise<SessionInfoV2> {
  return request(
    `/session/${encodeURIComponent(sessionId)}/fork`,
    json('POST', { before: before ?? null }),
  )
}

export interface TurnDiffFile {
  file: string
  diff: string
}

export interface TurnDiff {
  files: TurnDiffFile[]
  truncated: boolean
  reason: string
  steps: number
}

export async function fetchTurnDiff(
  sessionId: string,
  messageId: string,
  file?: string,
): Promise<TurnDiff> {
  return request(
    `/session/${encodeURIComponent(sessionId)}/diff`,
    json('POST', { message_id: messageId, file: file ?? null }),
  )
}

export async function restoreTurnSnapshot(
  sessionId: string,
  messageId: string,
): Promise<{ restored: boolean; restored_files: string[]; missing: string[] }> {
  return request(
    `/session/${encodeURIComponent(sessionId)}/restore`,
    json('POST', { message_id: messageId }),
  )
}

export async function switchSessionModel(
  sessionId: string,
  model: ModelRef,
): Promise<SessionInfoV2> {
  return request(
    `/session/${encodeURIComponent(sessionId)}/model`,
    json('POST', { model }),
  )
}

export interface AgentInfoV2 {
  name: string
  description: string
  mode: string
  tier: string
  model: string
  tools: string[]
  permission: Record<string, string>
  request: Record<string, unknown>
  hidden: boolean
  disabled: boolean
  color: string
  steps: number
  source: string
}

export async function listAgents(
  sessionId?: string | null,
  mode = 'primary',
): Promise<AgentInfoV2[]> {
  const query = new URLSearchParams()
  if (sessionId) query.set('session_id', sessionId)
  if (mode) query.set('mode', mode)
  const suffix = query.toString() ? `?${query}` : ''
  const payload = await apiRequest<{ agents: AgentInfoV2[] }>(`${BASE}/agents${suffix}`)
  return payload.agents ?? []
}

export async function switchSessionAgent(
  sessionId: string,
  agent: string,
): Promise<SessionInfoV2> {
  return request(
    `/session/${encodeURIComponent(sessionId)}/agent`,
    json('POST', { agent }),
  )
}

export async function listPermissions(sessionId: string): Promise<PermissionRequest[]> {
  const payload = await apiRequest<unknown>(
    `${BASE}/session/${encodeURIComponent(sessionId)}/permission`,
  )
  return unwrap<PermissionRequest[]>(payload)
}

export async function replyPermission(
  sessionId: string,
  requestId: string,
  decision: 'once' | 'always' | 'reject',
): Promise<void> {
  await request(
    `/session/${encodeURIComponent(sessionId)}/permission/${encodeURIComponent(requestId)}/reply`,
    json('POST', { decision }),
  )
}

export async function listForms(
  sessionId: string,
  state?: 'pending' | 'replied' | 'cancelled',
): Promise<FormInfo[]> {
  const query = state ? `?state=${encodeURIComponent(state)}` : ''
  const payload = await apiRequest<unknown>(
    `${BASE}/session/${encodeURIComponent(sessionId)}/form${query}`,
  )
  return unwrap<FormInfo[]>(payload)
}

export interface ReplayEventsResponse {
  events: V2Event[]
  cursor: { after_seq: number; next: number | null }
}

export async function replaySessionEventsPage(
  sessionId: string,
  afterSeq = 0,
  limit = 500,
): Promise<ReplayEventsResponse> {
  const query = `?after_seq=${afterSeq}&limit=${limit}`
  const payload = await apiRequest<{ data?: V2Event[]; cursor?: { after_seq?: number; next?: number | null } } | V2Event[]>(
    `${BASE}/session/${encodeURIComponent(sessionId)}/event/replay${query}`,
  )
  if (Array.isArray(payload)) {
    return { events: payload, cursor: { after_seq: afterSeq, next: null } }
  }
  return {
    events: Array.isArray(payload?.data) ? payload.data : [],
    cursor: {
      after_seq: Number(payload?.cursor?.after_seq ?? afterSeq),
      next: payload?.cursor?.next == null ? null : Number(payload.cursor.next),
    },
  }
}

export async function replaySessionEvents(
  sessionId: string,
  afterSeq = 0,
  limit = 500,
): Promise<V2Event[]> {
  const page = await replaySessionEventsPage(sessionId, afterSeq, limit)
  return page.events
}

export async function replyForm(
  sessionId: string,
  formId: string,
  response: Record<string, unknown>,
  revision: number,
): Promise<void> {
  await request(
    `/session/${encodeURIComponent(sessionId)}/form/${encodeURIComponent(formId)}/reply`,
    json('POST', { response, revision }),
  )
}

export async function cancelForm(
  sessionId: string,
  formId: string,
  revision: number,
): Promise<void> {
  await request(
    `/session/${encodeURIComponent(sessionId)}/form/${encodeURIComponent(formId)}/cancel`,
    json('POST', { revision }),
  )
}
