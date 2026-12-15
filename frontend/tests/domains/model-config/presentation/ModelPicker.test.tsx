import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, jest } from '@jest/globals'

import { DropdownMenuItem } from '@/components/ui/dropdown-menu'
import { buildModelCatalog } from '@/domains/model-config/domain/model-catalog'
import { providerCatalog, withProviders } from '@/domains/model-config/domain/provider-catalog'
import { ModelPicker } from '@/domains/model-config/presentation/ModelPicker'

const catalog = buildModelCatalog(
  [
    { id: 'claude', name: 'Claude', modelFamily: 'anthropic', supportsTemperature: true, maxOutputTokens: 4096 },
    { id: 'no-temp', name: 'No Temp Model', modelFamily: 'anthropic', supportsTemperature: false, maxOutputTokens: 1000 },
    { id: 'gpt', name: 'GPT', modelFamily: 'openai', supportsTemperature: true, maxOutputTokens: 8192 },
  ],
  [],
)

describe('ModelPicker', () => {
  it('shows the current model name on the trigger', () => {
    render(<ModelPicker catalog={catalog} selectedModelId="claude" onSelect={jest.fn()} />)
    expect(screen.getByRole('button', { name: 'Claude' })).toBeInTheDocument()
  })

  it('falls back to a generic label when nothing is selected', () => {
    render(<ModelPicker catalog={catalog} selectedModelId={null} onSelect={jest.fn()} />)
    expect(screen.getByRole('button', { name: 'Choose model' })).toBeInTheDocument()
  })

  it('lists one entry per model, collapsing regional variants into the region-less one', async () => {
    const onSelect = jest.fn<(modelId: string) => void>()
    const regional = buildModelCatalog(
      [
        { id: 'us.anthropic.opus', name: 'Opus (US)', modelFamily: 'anthropic', supportsTemperature: true, maxOutputTokens: 4096 },
        { id: 'anthropic.opus', name: 'Opus', modelFamily: 'anthropic', supportsTemperature: true, maxOutputTokens: 4096 },
        { id: 'global.anthropic.opus', name: 'Opus (Global)', modelFamily: 'anthropic', supportsTemperature: true, maxOutputTokens: 4096 },
        { id: 'anthropic.haiku', name: 'Haiku', modelFamily: 'anthropic', supportsTemperature: true, maxOutputTokens: 4096 },
      ],
      [],
    )
    const user = userEvent.setup({ pointerEventsCheck: 0 })
    render(<ModelPicker catalog={regional} selectedModelId="us.anthropic.opus" onSelect={onSelect} />)

    await user.click(screen.getByRole('button', { name: 'Opus (US)' }))

    const items = await screen.findAllByRole('menuitemradio')
    expect(items.map((item) => item.textContent)).toEqual(['Opus', 'Haiku'])
    expect(screen.getByRole('menuitemradio', { name: 'Opus' })).toHaveAttribute('aria-checked', 'true')

    await user.click(screen.getByRole('menuitemradio', { name: 'Haiku' }))
    expect(onSelect).toHaveBeenCalledWith('anthropic.haiku')
  })

  it('sends the default-region variant when picking a model by its region-less entry (XMGPLAT-12046)', async () => {
    const onSelect = jest.fn<(modelId: string) => void>()
    const regional = buildModelCatalog(
      [
        { id: 'anthropic.opus', name: 'Opus', modelFamily: 'anthropic', supportsTemperature: true, maxOutputTokens: 4096 },
        { id: 'us.anthropic.opus', name: 'Opus (US)', modelFamily: 'anthropic', supportsTemperature: true, maxOutputTokens: 4096 },
        { id: 'global.anthropic.opus', name: 'Opus (Global)', modelFamily: 'anthropic', supportsTemperature: true, maxOutputTokens: 4096 },
        { id: 'anthropic.haiku', name: 'Haiku', modelFamily: 'anthropic', supportsTemperature: true, maxOutputTokens: 4096 },
      ],
      [],
      'global',
    )
    const user = userEvent.setup({ pointerEventsCheck: 0 })
    render(<ModelPicker catalog={regional} selectedModelId="anthropic.haiku" onSelect={onSelect} />)

    await user.click(screen.getByRole('button', { name: 'Haiku' }))
    await user.click(await screen.findByRole('menuitemradio', { name: 'Opus' }))

    expect(onSelect).toHaveBeenCalledWith('global.anthropic.opus')
  })

  it('opens the model submenu without a sideways entrance animation (XMGPLAT-11804)', async () => {
    const user = userEvent.setup({ pointerEventsCheck: 0 })
    render(<ModelPicker catalog={catalog} selectedModelId="claude" onSelect={jest.fn()} />)

    await user.click(screen.getByRole('button', { name: 'Claude' }))
    await user.click(await screen.findByRole('menuitem', { name: 'anthropic' }))

    const submenu = (await screen.findByRole('menuitemradio', { name: 'No Temp Model' })).closest('[data-slot="dropdown-menu-sub-content"]')
    expect(submenu).not.toBeNull()
    expect(submenu?.className).not.toMatch(/slide-in-from-|zoom-in-/)
  })

  it('opens the current model family once the picker has opened (FR-CFG-003a)', async () => {
    const user = userEvent.setup({ pointerEventsCheck: 0 })
    render(<ModelPicker catalog={catalog} selectedModelId="claude" onSelect={jest.fn()} />)

    await user.click(screen.getByRole('button', { name: 'Claude' }))

    expect(await screen.findByRole('menuitemradio', { name: 'Claude' })).toBeInTheDocument()
    expect(screen.queryByRole('menuitemradio', { name: 'GPT' })).toBeNull()
  })

  it('supports full keyboard traversal into a second family (FR-CFG-003b)', async () => {
    const onSelect = jest.fn<(modelId: string) => void>()
    const user = userEvent.setup()

    render(<ModelPicker catalog={catalog} selectedModelId="claude" onSelect={onSelect} />)

    screen.getByRole('button', { name: 'Claude' }).focus()
    await user.keyboard('[Enter]')
    await user.keyboard('[ArrowDown]')
    await user.keyboard('[ArrowRight]')
    await user.keyboard('[ArrowDown]')
    await user.keyboard('[Enter]')

    expect(onSelect).toHaveBeenCalledWith('gpt')
  })

  it('renders the footer below the families, and only the footer when not selectable', async () => {
    const user = userEvent.setup({ pointerEventsCheck: 0 })
    const footer = <DropdownMenuItem>Model settings…</DropdownMenuItem>
    const { unmount } = render(<ModelPicker catalog={catalog} selectedModelId="claude" onSelect={jest.fn()} footer={footer} />)

    await user.click(screen.getByRole('button', { name: 'Claude' }))
    expect(await screen.findByRole('menuitem', { name: 'Model settings…' })).toBeInTheDocument()
    expect(screen.getByRole('menuitem', { name: 'openai' })).toBeInTheDocument()
    unmount()

    render(<ModelPicker catalog={catalog} selectedModelId="claude" onSelect={jest.fn()} footer={footer} selectable={false} />)
    await user.click(screen.getByRole('button', { name: 'Claude' }))
    expect(await screen.findByRole('menuitem', { name: 'Model settings…' })).toBeInTheDocument()
    expect(screen.queryByRole('menuitem', { name: 'openai' })).toBeNull()
  })

  it('heads a provider-scoped catalog with its provider: provider > family > model (XMGPLAT-12426)', async () => {
    const user = userEvent.setup({ pointerEventsCheck: 0 })
    const scoped = providerCatalog(
      withProviders(catalog, [{ id: 'bedrock', label: 'Amazon Bedrock' }, { id: 'local', label: 'Local' }], 'bedrock', {}),
      'bedrock',
    )
    render(<ModelPicker catalog={scoped} selectedModelId="claude" onSelect={jest.fn()} />)

    await user.click(screen.getByRole('button', { name: 'Claude' }))

    const group = await screen.findByRole('group', { name: 'Amazon Bedrock' })
    expect(within(group).getAllByRole('menuitem').map((item) => item.textContent)).toEqual(['anthropic', 'openai'])
  })
})
