import { describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { nextTick } from 'vue'

vi.mock('@/stores/modelManager', () => {
  const model = (id: string, name: string, origin: string) => ({
    id,
    name,
    origin,
    provider: id.split('/')[0],
    family: id,
    description: '',
    context_length: 1000000,
    limits: { max_output_tokens: 64000 },
    capabilities: { tool_use: true, vision: false, reasoning: false },
    cost: { input_per_1m: 0, output_per_1m: 0, cache_read_per_1m: 0, cache_write_per_1m: 0 },
  })
  const fake = {
    config: {
      models: [
        model('builtin/x', 'Builtin X', 'builtin'),
        model('p/seen', 'Provider Seen', 'provider'),
        model('custom/manual', 'Custom Manual', 'extra'),
        model('builtin/edited', 'Edited Builtin', 'override'),
        model('ollama_chat/local', 'Local Ollama', 'local'),
      ],
      providers: [],
      default_model: null,
      small_model: null,
      image_caption_model: null,
      voice_model_size: null,
      source_path: 'data/model_catalog.db',
    },
    presets: [],
    presetsLoading: false,
    presetBusyId: null,
    loading: false,
    saving: false,
    refreshing: false,
    busyId: null,
    error: '',
    notice: '',
    load: vi.fn(),
    loadPresets: vi.fn(),
    setDefaults: vi.fn(),
    addOrUpdatePreset: vi.fn(),
    removePreset: vi.fn(),
    updateProvider: vi.fn(),
    removeProvider: vi.fn(),
    addOrUpdateModel: vi.fn(),
    removeModel: vi.fn(),
    setError: vi.fn(),
  }
  return { useModelManagerStore: () => fake }
})

vi.mock('@/stores/localModels', () => {
  const fake = {
    endpoints: {},
    priority: ['modelscope', 'huggingface'],
    query: '',
    source: 'auto',
    results: [],
    searching: false,
    loadingMore: false,
    page: 1,
    hasMore: false,
    activeSource: 'auto',
    repo: null,
    files: [],
    filesLoading: false,
    selectedFile: '',
    selectedEntry: null,
    jobs: [],
    activeJobs: [],
    busyId: '',
    error: '',
    init: vi.fn(),
    search: vi.fn(),
    loadMore: vi.fn(),
    openRepo: vi.fn(),
    startDownload: vi.fn(),
    refreshJobs: vi.fn(),
    cancel: vi.fn(),
    remove: vi.fn(),
    startPolling: vi.fn(),
    stopPolling: vi.fn(),
  }
  return { useLocalModelsStore: () => fake }
})

import ModelManagerView from '@/views/ModelManagerView.vue'
import { useModelManagerStore } from '@/stores/modelManager'

describe('ModelManagerView 模型列表', () => {
  it('只展示手动/Provider 模型，内置与本机 Ollama 探测不进入表格', () => {
    const wrapper = mount(ModelManagerView)

    const tables = wrapper.findAll('.mm-table')
    const modelTable = tables[tables.length - 1]

    expect(modelTable.text()).toContain('p/seen')
    expect(modelTable.text()).toContain('custom/manual')
    expect(modelTable.text()).toContain('builtin/edited')
    expect(modelTable.text()).not.toContain('builtin/x')
    expect(modelTable.text()).not.toContain('ollama_chat/local')
    expect(wrapper.text()).toContain('共 3 个模型')
  })

  it('重新添加已有模型 ID 时自动带出目录参数', async () => {
    const wrapper = mount(ModelManagerView)
    const addBtn = wrapper.findAll('button').find(b => b.text() === '+ 自定义模型')
    expect(addBtn).toBeTruthy()
    await addBtn!.trigger('click')

    await wrapper.find('input[placeholder="ollama/qwen2.5-coder:latest"]').setValue('builtin/x')
    await nextTick()

    expect((wrapper.find('input[placeholder="Ollama Qwen2.5-Coder"]').element as HTMLInputElement).value)
      .toBe('Builtin X')
    expect((wrapper.find('input[type="number"][min="1024"]').element as HTMLInputElement).value)
      .toBe('1000000')
    expect((wrapper.find('input[type="number"][min="256"]').element as HTMLInputElement).value)
      .toBe('64000')
  })

  it('拒绝低于最小值的模型参数和负价格', async () => {
    const mm = useModelManagerStore() as any
    mm.setError.mockClear()
    mm.addOrUpdateModel.mockClear()
    const wrapper = mount(ModelManagerView)
    await wrapper.findAll('button').find(b => b.text() === '+ 自定义模型')!.trigger('click')
    await wrapper.find('input[placeholder="ollama/qwen2.5-coder:latest"]').setValue('custom/test')

    const contextLength = wrapper.find('input[type="number"][min="1024"]')
    const maxOutputTokens = wrapper.find('input[type="number"][min="256"]')
    const prices = wrapper.findAll('input[type="number"][min="0"]')
    const save = wrapper.find('.dialog.wide .form-footer .btn-primary')

    await contextLength.setValue('1023')
    await save.trigger('click')
    expect(mm.setError).toHaveBeenLastCalledWith('上下文长度必须是至少 1024 的整数')

    await contextLength.setValue('1024.5')
    await save.trigger('click')
    expect(mm.setError).toHaveBeenLastCalledWith('上下文长度必须是至少 1024 的整数')

    await contextLength.setValue('1024')
    await maxOutputTokens.setValue('255')
    await save.trigger('click')
    expect(mm.setError).toHaveBeenLastCalledWith('最大输出 tokens 必须是至少 256 的整数')

    await maxOutputTokens.setValue('256')
    await prices[0].setValue('-0.1')
    await save.trigger('click')
    expect(mm.setError).toHaveBeenLastCalledWith('模型价格必须是大于或等于 0 的有效数字')
    expect(mm.addOrUpdateModel).not.toHaveBeenCalled()
  })
})

describe('ModelManagerView 供应商字典', () => {
  it('默认分页每页 10 条，可翻页并跟随检索结果', async () => {
    const mm = useModelManagerStore() as any
    mm.presets = Array.from({ length: 12 }, (_, i) => ({
      id: `p${i}`, group: 'custom', label: `P${i}`, name: `p${i}`, type: 'openai',
      api_base: '', package: 'openai', litellm_prefix: 'openai', note: '',
    }))
    const wrapper = mount(ModelManagerView)

    const presetTable = wrapper.find('.preset-table')
    expect(presetTable.findAll('.mm-tr').length).toBe(10)
    expect(wrapper.find('.preset-pager').text()).toContain('第 1 / 2 页')

    const nextBtn = wrapper.findAll('.preset-pager button').find(b => b.text() === '下一页')
    await nextBtn!.trigger('click')
    expect(presetTable.findAll('.mm-tr').length).toBe(2)
    expect(presetTable.text()).toContain('P10')
    expect(presetTable.text()).toContain('P11')

    await wrapper.find('.preset-pager select').setValue('20')
    expect(presetTable.findAll('.mm-tr').length).toBe(12)
    mm.presets = []
  })
})
