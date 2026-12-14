import { beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../../../src/api/fetch', () => ({
  fetchWithTimeout: vi.fn(),
}))

import { fetchWithTimeout } from '../../../src/api/fetch'
import { listSkills } from '../../../src/api/skills'

const mockedFetch = vi.mocked(fetchWithTimeout)

describe('skills api', () => {
  beforeEach(() => mockedFetch.mockReset())

  it('requests session-specific skills when a session id is provided', async () => {
    mockedFetch.mockResolvedValue({
      ok: true,
      json: async () => [],
    } as Response)

    await listSkills('session / 1')

    expect(mockedFetch).toHaveBeenCalledWith(
      '/api/skills/?session_id=session%20%2F%201',
    )
  })

  it('keeps the global skills endpoint for management callers', async () => {
    mockedFetch.mockResolvedValue({
      ok: true,
      json: async () => [],
    } as Response)

    await listSkills()

    expect(mockedFetch).toHaveBeenCalledWith('/api/skills/')
  })
})
