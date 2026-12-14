import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'

const mocks = vi.hoisted(() => ({
  fetchWithTimeout: vi.fn(),
  listInstructions: vi.fn(),
}))

vi.mock('@/api/fetch', () => ({
  fetchWithTimeout: mocks.fetchWithTimeout,
}))

vi.mock('@/api/instructions', () => ({
  addInstructionEntry: vi.fn(),
  listInstructions: mocks.listInstructions,
  removeInstructionEntry: vi.fn(),
  setInstructionAutoDiscover: vi.fn(),
}))

import AgentSettingsView from '@/views/AgentSettingsView.vue'

function agent(name: string, source: string) {
  return {
    name,
    description: '',
    mode: 'subagent',
    tier: 'medium',
    model: '',
    tools: [],
    permission: {},
    hidden: false,
    disabled: false,
    color: '',
    steps: 6,
    source,
  }
}

describe('AgentSettingsView scope actions', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.fetchWithTimeout.mockImplementation(async (url: string) => {
      const path = url.split('?')[0]
      const bodies: Record<string, unknown> = {
        '/api/v2/agents': {
          agents: [
            agent('builtin-agent', 'builtin'),
            agent('global-agent', 'global'),
            agent('project-agent', 'project'),
          ],
        },
        '/api/v2/commands': { commands: [] },
        '/api/v2/policies': { statements: [] },
        '/api/v2/config': { schema: {}, values: { policies: [] } },
        '/api/v2/references': { references: [] },
        '/api/v2/websearch': { enabled: false, provider: '', available: [], cooldown: {} },
      }
      return {
        ok: true,
        statusText: 'OK',
        json: async () => bodies[path],
      }
    })
    mocks.listInstructions.mockResolvedValue({
      sources: [],
      entries: [],
      workspace: '',
      auto_discover: true,
    })
  })

  it('only offers deletion for agents owned by the active scope', async () => {
    const wrapper = mount(AgentSettingsView)
    await flushPromises()

    expect(wrapper.findAll('.agent-actions .btn-danger')).toHaveLength(1)
    expect(wrapper.find('.agent-card').text()).toContain('builtin-agent')
    expect(wrapper.findAll('.agent-actions .btn-danger')[0].element.closest('.agent-card')?.textContent)
      .toContain('global-agent')
  })
})
