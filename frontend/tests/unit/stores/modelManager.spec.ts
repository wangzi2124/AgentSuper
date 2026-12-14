import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

const mocks = vi.hoisted(() => ({
  fetchProviderPresets: vi.fn(),
}))

vi.mock('@/api/models', () => ({
  deleteCustomModel: vi.fn(),
  deleteProvider: vi.fn(),
  deleteProviderPreset: vi.fn(),
  fetchModelsConfig: vi.fn(),
  fetchProviderPresets: mocks.fetchProviderPresets,
  saveCustomModel: vi.fn(),
  saveDefaults: vi.fn(),
  saveProvider: vi.fn(),
  saveProviderPreset: vi.fn(),
}))

vi.mock('@/stores/multiAgent', () => ({
  useMultiAgentStore: () => ({ loadModels: vi.fn(), modelOptions: [], selectedModel: '' }),
}))

vi.mock('@/api/model-cache', () => ({
  loadModelCache: vi.fn(),
  saveModelCache: vi.fn(),
}))

import { useModelManagerStore } from '@/stores/modelManager'

describe('modelManager store provider presets', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
  })

  it('surfaces preset loading failures and keeps the last loaded presets', async () => {
    const store = useModelManagerStore()
    store.presets = [{
      id: 'existing',
      group: 'custom',
      label: 'Existing',
      name: 'existing',
      type: 'openai',
      api_base: '',
      package: 'openai',
      litellm_prefix: 'openai',
    }]
    mocks.fetchProviderPresets.mockRejectedValue(new Error('network unavailable'))

    await store.loadPresets()

    expect(store.error).toContain('加载供应商字典失败')
    expect(store.error).toContain('network unavailable')
    expect(store.presets[0]?.id).toBe('existing')
    expect(store.presetsLoading).toBe(false)
  })
})
