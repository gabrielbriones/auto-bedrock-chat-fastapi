import { render, screen } from '@testing-library/react'
import { describe, expect, it, jest } from '@jest/globals'

import { ContainerContext } from '@/app/bootstrap/container-context'
import { ModelConfigStore } from '@/domains/model-config/application/model-config.store'
import { toConfigurationProfile } from '@/domains/model-config/domain/configuration-profile'
import { buildModelCatalog } from '@/domains/model-config/domain/model-catalog'
import { withProviders } from '@/domains/model-config/domain/provider-catalog'
import { AnswerModelLabel, type AnswerModelLabelProps } from '@/domains/model-config/presentation/AnswerModelLabel'
import { fakeContainer } from '../../../app/bootstrap/container.fixture'

const SONNET = { id: 'claude-sonnet', name: 'Claude Sonnet', modelFamily: 'Anthropic', supportsTemperature: true, maxOutputTokens: 4096 }
const QWEN = { id: 'local:qwen3', name: 'Qwen 3', modelFamily: 'Qwen', supportsTemperature: true, maxOutputTokens: null }

const renderLabel = (props: AnswerModelLabelProps) => {
  const catalog = withProviders(
    buildModelCatalog([SONNET], []),
    [{ id: 'bedrock', label: 'Amazon Bedrock' }, { id: 'local', label: 'Local models' }],
    'bedrock',
    { local: [QWEN] },
  )
  const modelConfig = new ModelConfigStore({
    profile: toConfigurationProfile({ model_id: SONNET.id }, null, catalog),
    gateway: { update: () => 'sent', reset: () => 'sent', onUpdated: () => () => undefined },
    notifications: { success: jest.fn(), error: jest.fn(), info: jest.fn(), warning: jest.fn() },
    connection: { state: { status: 'open', attempt: 0, nextRetryAt: null }, onStateChange: () => () => undefined },
  })

  return render(
    <ContainerContext.Provider value={fakeContainer({ modelConfig })}>
      <AnswerModelLabel {...props} />
    </ContainerContext.Provider>,
  )
}

const label = (container: HTMLElement): string =>
  container.querySelector('[data-slot="answer-source"]')?.textContent ?? ''

// XMGPLAT-12426
describe('AnswerModelLabel', () => {
  it('names the model and the label of the provider that served it', () => {
    const { container } = renderLabel({ modelId: QWEN.id, modelName: 'Qwen 3', providerId: 'local', unpriced: false })

    expect(label(container)).toBe('Qwen 3·Local models')
  })

  it('resolves a loaded answer from its model id: catalog name and provider prefix', () => {
    const { container } = renderLabel({ modelId: QWEN.id, modelName: null, providerId: null, unpriced: false })

    expect(label(container)).toBe('Qwen 3·Local models')
  })

  it('keeps the raw ids of a model and provider that are no longer configured', () => {
    const { container } = renderLabel({ modelId: 'gone:model-x', modelName: null, providerId: null, unpriced: false })

    expect(label(container)).toBe('gone:model-x·gone')
  })

  it('says the cost is unavailable for an unpriced answer', () => {
    renderLabel({ modelId: QWEN.id, modelName: 'Qwen 3', providerId: 'local', unpriced: true })

    expect(screen.getByText('Cost unavailable')).toBeInTheDocument()
  })
})
