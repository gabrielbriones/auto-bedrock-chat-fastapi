import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, jest } from '@jest/globals'
import { axe } from 'jest-axe'

import { ContainerContext } from '@/app/bootstrap/container-context'
import { ModelConfigStore } from '@/domains/model-config/application/model-config.store'
import type { ConfigUpdatedEvent, ConfigurationGateway } from '@/domains/model-config/application/ports'
import { toConfigurationProfile } from '@/domains/model-config/domain/configuration-profile'
import { buildModelCatalog, type ProviderOption } from '@/domains/model-config/domain/model-catalog'
import type { ModelDescriptor } from '@/domains/model-config/domain/model-descriptor'
import { withProviders } from '@/domains/model-config/domain/provider-catalog'
import { ComposerModelPicker } from '@/domains/model-config/presentation/ComposerModelPicker'
import { fakeContainer } from '../../../app/bootstrap/container.fixture'

const model = (id: string, name: string, modelFamily: string): ModelDescriptor => ({
  id, name, modelFamily, supportsTemperature: true, maxOutputTokens: 4096,
})

const SONNET = model('claude-sonnet', 'Claude Sonnet', 'Anthropic')
const QWEN = { ...model('local:qwen3', 'Qwen 3', 'Qwen'), maxInputTokens: 32_768 }

const BEDROCK = { id: 'bedrock', label: 'Amazon Bedrock' }
const LOCAL = { id: 'local', label: 'Local models' }

const renderPicker = (
  providers: readonly ProviderOption[] = [BEDROCK, LOCAL],
  allowed: readonly string[] | null = null,
  defaults: Readonly<Record<string, unknown>> = {},
) => {
  let confirm: ((event: ConfigUpdatedEvent) => void) | undefined
  const gateway: ConfigurationGateway = {
    update: jest.fn<ConfigurationGateway['update']>(() => 'sent'),
    reset: jest.fn<ConfigurationGateway['reset']>(() => 'sent'),
    onUpdated(callback) {
      confirm = callback
      return () => { confirm = undefined }
    },
  }
  const catalog = withProviders(buildModelCatalog([SONNET], []), providers, 'bedrock', { local: [QWEN] })
  const modelConfig = new ModelConfigStore({
    profile: toConfigurationProfile({ model_id: SONNET.id, ...defaults }, allowed, catalog),
    gateway,
    notifications: { success: jest.fn(), error: jest.fn(), info: jest.fn(), warning: jest.fn() },
    connection: { state: { status: 'open', attempt: 0, nextRetryAt: null }, onStateChange: () => () => undefined },
  })
  const view = render(
    <ContainerContext.Provider value={fakeContainer({ modelConfig })}>
      <ComposerModelPicker configuredModel={null} />
    </ContainerContext.Provider>,
  )

  return { ...view, gateway, confirm: (event: ConfigUpdatedEvent) => confirm?.(event) }
}

// XMGPLAT-12426
describe('ComposerModelPicker provider selection', () => {
  it('switches provider and lists only the confirmed provider models', async () => {
    const user = userEvent.setup({ pointerEventsCheck: 0 })
    const { gateway, confirm } = renderPicker()

    await user.click(screen.getByRole('button', { name: 'Provider: Amazon Bedrock' }))
    await user.click(await screen.findByRole('menuitemradio', { name: 'Local models' }))

    expect(gateway.update).toHaveBeenCalledWith({ provider: 'local' })
    expect(screen.getByRole('button', { name: 'Provider: Amazon Bedrock' })).toBeDisabled()

    confirm({ activeOverrides: { model_id: QWEN.id }, appliedOverrides: { model_id: QWEN.id }, rejectedOverrides: [] })

    const modelTrigger = await screen.findByRole('button', { name: /Qwen 3/ })
    expect(screen.getByRole('button', { name: 'Provider: Local models' })).toBeEnabled()
    await user.click(modelTrigger)
    expect(await screen.findByRole('group', { name: 'Local models' })).toBeInTheDocument()
    expect(await screen.findByRole('menuitemradio', { name: 'Qwen 3' })).toBeInTheDocument()
    expect(screen.queryByRole('menuitem', { name: 'Anthropic' })).toBeNull()
  })

  it('is fully keyboard operable', async () => {
    const user = userEvent.setup()
    const { gateway } = renderPicker()

    screen.getByRole('button', { name: 'Provider: Amazon Bedrock' }).focus()
    await user.keyboard('[Enter]')
    await waitFor(() => expect(screen.getByRole('menuitemradio', { name: 'Amazon Bedrock' })).toBeInTheDocument())
    await user.keyboard('[ArrowDown]')
    await user.keyboard('[ArrowDown]')
    await user.keyboard('[Enter]')

    expect(gateway.update).toHaveBeenCalledWith({ provider: 'local' })
  })

  it('shows a single provider as a label, with no selector', () => {
    renderPicker([BEDROCK])

    expect(screen.getByText('Amazon Bedrock')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /^Provider:/ })).toBeNull()
  })

  it('shows only the label when the allow-list forbids choosing a model', () => {
    renderPicker([BEDROCK, LOCAL], ['temperature'])

    expect(screen.getByText('Amazon Bedrock')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /^Provider:/ })).toBeNull()
  })

  it('renders nothing for providers when the server names none', () => {
    renderPicker([])

    expect(screen.queryByText('Amazon Bedrock')).toBeNull()
  })

  it('has no axe violations', async () => {
    const { container } = renderPicker()

    const results = await axe(container)
    expect(results.violations.map((violation) => violation.id)).toEqual([])
  })
})

// XMGPLAT-12426 (local_inference)
describe('ComposerModelPicker on a local-inference provider', () => {
  const LOCAL_INFERENCE = { ...LOCAL, localInference: true }
  const onLocal = { activeOverrides: { model_id: QWEN.id }, appliedOverrides: { model_id: QWEN.id }, rejectedOverrides: [] }

  it('offers Model information instead of Model settings, showing the model details', async () => {
    const user = userEvent.setup({ pointerEventsCheck: 0 })
    const { confirm } = renderPicker([BEDROCK, LOCAL_INFERENCE])
    confirm(onLocal)

    await user.click(await screen.findByRole('button', { name: /Qwen 3/ }))
    expect(screen.queryByRole('menuitem', { name: 'Model settings…' })).toBeNull()
    await user.click(await screen.findByRole('menuitem', { name: 'Model information' }))

    const dialog = await screen.findByRole('dialog', { name: 'Model information' })
    expect(dialog).toHaveTextContent('NameQwen 3')
    expect(dialog).toHaveTextContent('FamilyQwen')
    expect(dialog).toHaveTextContent('Max input tokens32,768')
    expect(dialog).toHaveTextContent('Max output tokens4,096')
    expect(screen.queryByRole('slider')).toBeNull()
    const results = await axe(dialog)
    expect(results.violations.map((violation) => violation.id)).toEqual([])
  })

  it('keeps Model settings for the other providers', async () => {
    const user = userEvent.setup({ pointerEventsCheck: 0 })
    renderPicker([BEDROCK, LOCAL_INFERENCE])

    await user.click(screen.getByRole('button', { name: /Claude Sonnet/ }))
    expect(await screen.findByRole('menuitem', { name: 'Model settings…' })).toBeInTheDocument()
    expect(screen.queryByRole('menuitem', { name: 'Model information' })).toBeNull()
  })

  it('does not clamp max_tokens on its behalf', () => {
    const { gateway, confirm } = renderPicker([BEDROCK, LOCAL_INFERENCE], null, { max_tokens: 8192 })
    confirm(onLocal)

    expect(gateway.update).not.toHaveBeenCalled()
  })
})
