import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

const mocks = vi.hoisted(() => ({
  getSkillsSources: vi.fn(),
  listSkills: vi.fn(),
  addSkillsDirectory: vi.fn(),
  createSkill: vi.fn(),
  deleteSkill: vi.fn(),
  getSkill: vi.fn(),
  removeSkillsDirectory: vi.fn(),
  toggleSkill: vi.fn(),
  updateSkill: vi.fn(),
}))

vi.mock('@/api/skills', () => mocks)

import { useSkillStore } from '@/stores/skills'

describe('skills store initialization', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    mocks.getSkillsSources.mockResolvedValue({ managed: '/skills', directory: '/skills', extra_dirs: [] })
    mocks.listSkills.mockResolvedValue([])
  })

  it('keeps initialization retryable after a failed load', async () => {
    const store = useSkillStore()
    mocks.listSkills.mockRejectedValueOnce(new Error('network unavailable'))

    await expect(store.fetchAll()).rejects.toThrow('network unavailable')
    expect(store.initialized).toBe(false)
    expect(store.loading).toBe(false)

    await store.fetchAll()
    expect(store.initialized).toBe(true)
    expect(store.loading).toBe(false)
    expect(mocks.listSkills).toHaveBeenCalledTimes(2)
  })
})
