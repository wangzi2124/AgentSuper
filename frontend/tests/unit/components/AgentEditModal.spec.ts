import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import AgentEditModal from '@/components/AgentEditModal.vue'

describe('AgentEditModal', () => {
  it('exposes and submits the selected model tier', async () => {
    const wrapper = mount(AgentEditModal, {
      props: { show: false },
      global: { stubs: { Teleport: true } },
    })

    await wrapper.setProps({ show: true })
    await wrapper.find('input[required]').setValue('team/review.v2')
    await wrapper.find('select[aria-label="模型档位"]').setValue('complex')
    await wrapper.find('form').trigger('submit')

    expect(wrapper.emitted('submit')?.[0]?.[0]).toMatchObject({
      name: 'team/review.v2',
      tier: 'complex',
    })
  })

  it('rejects path traversal in new Agent IDs', async () => {
    const wrapper = mount(AgentEditModal, {
      props: { show: false },
      global: { stubs: { Teleport: true } },
    })

    await wrapper.setProps({ show: true })
    await wrapper.find('input[required]').setValue('team/../outside')
    await wrapper.find('form').trigger('submit')

    expect(wrapper.emitted('submit')).toBeUndefined()
    expect(wrapper.find('[role="alert"]').text()).toContain('ID 只能由')
  })
})
