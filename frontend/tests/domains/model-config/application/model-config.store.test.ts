import { describe, expect, it, jest } from '@jest/globals'

import type { ConnectionState, SendResult } from '@/shared/ws/socket-client'
import { ModelConfigStore } from '@/domains/model-config/application/model-config.store'
import type { ConfigUpdatedEvent, ConfigurationGateway } from '@/domains/model-config/application/ports'
import { toConfigurationProfile } from '@/domains/model-config/domain/configuration-profile'
import { effectiveProviderId } from '@/domains/model-config/domain/effective-model'
import { buildModelCatalog } from '@/domains/model-config/domain/model-catalog'
import { withProviders } from '@/domains/model-config/domain/provider-catalog'

const profile = () => toConfigurationProfile(
  { model_id: 'claude', temperature: 0.7, max_tokens: 8192 },
  null,
  buildModelCatalog([], []),
)

const harness = () => {
  let updated: ((event: ConfigUpdatedEvent) => void) | undefined
  let connectionChanged: ((state: ConnectionState) => void) | undefined
  const gateway: ConfigurationGateway = {
    update: jest.fn<ConfigurationGateway['update']>(() => 'sent' satisfies SendResult),
    reset: jest.fn<ConfigurationGateway['reset']>(() => 'sent' satisfies SendResult),
    onUpdated(callback) {
      updated = callback
      return () => { updated = undefined }
    },
  }
  const store = new ModelConfigStore({
    profile: profile(),
    gateway,
    notifications: {
      success: jest.fn(),
      error: jest.fn(),
      info: jest.fn(),
      warning: jest.fn(),
    },
    connection: {
      state: { status: 'open', attempt: 0, nextRetryAt: null },
      onStateChange(callback) {
        connectionChanged = callback
        return () => { connectionChanged = undefined }
      },
    },
  })

  return {
    gateway,
    store,
    confirm: (event: ConfigUpdatedEvent) => updated?.(event),
    connection: (state: ConnectionState) => connectionChanged?.(state),
  }
}

describe('ModelConfigStore', () => {
  it('marks a proposal pending without changing the confirmed profile', () => {
    const { gateway, store } = harness()

    store.commit('temperature', 0.2)

    expect(gateway.update).toHaveBeenCalledWith({ temperature: 0.2 })
    expect(store.getSnapshot().profile.overrides).toEqual({})
    expect(store.getSnapshot().pendingKeys).toEqual(new Set(['temperature']))
  })

  it('replaces the full confirmed override set and clears the acknowledged proposal', () => {
    const { store, confirm } = harness()
    store.commit('temperature', 0.2)

    confirm({ activeOverrides: { temperature: 0.2 }, appliedOverrides: { temperature: 0.2 }, rejectedOverrides: [] })

    expect(store.getSnapshot().profile.overrides).toEqual({ temperature: 0.2 })
    expect(store.getSnapshot().pendingKeys.size).toBe(0)
  })

  it('keeps the confirmed value and exposes the server reason on rejection', () => {
    const { store, confirm } = harness()
    confirm({ activeOverrides: { max_tokens: 2048 }, appliedOverrides: {}, rejectedOverrides: [] })
    store.commit('max_tokens', 99999)

    confirm({
      activeOverrides: { max_tokens: 2048 },
      appliedOverrides: {},
      rejectedOverrides: ["'max_tokens' must be less than or equal to 4096"],
    })

    expect(store.getSnapshot()).toMatchObject({
      profile: { overrides: { max_tokens: 2048 } },
      rejectionReasons: ["'max_tokens' must be less than or equal to 4096"],
    })
    expect(store.getSnapshot().pendingKeys.size).toBe(0)
  })

  it('waits for reset confirmation before clearing confirmed overrides', () => {
    const { gateway, store, confirm } = harness()
    confirm({ activeOverrides: { temperature: 0.2 }, appliedOverrides: {}, rejectedOverrides: [] })

    store.reset()

    expect(gateway.reset).toHaveBeenCalledTimes(1)
    expect(store.getSnapshot().profile.overrides).toEqual({ temperature: 0.2 })
    expect(store.getSnapshot().resetPending).toBe(true)

    confirm({ activeOverrides: {}, appliedOverrides: {}, rejectedOverrides: [] })
    expect(store.getSnapshot().profile.overrides).toEqual({})
    expect(store.getSnapshot().resetPending).toBe(false)
  })

  it('resolves every stale proposal from authoritative state after reconnect', () => {
    const { store, confirm, connection } = harness()
    store.commit('temperature', 0.2)
    store.commit('max_tokens', 4096)
    connection({ status: 'reconnecting', attempt: 1, nextRetryAt: null })

    confirm({ activeOverrides: { temperature: 0.7 }, appliedOverrides: {}, rejectedOverrides: [] })

    expect(store.getSnapshot().profile.overrides).toEqual({ temperature: 0.7 })
    expect(store.getSnapshot().pendingKeys.size).toBe(0)
  })

  it('does not mark a dropped proposal pending', () => {
    const { gateway, store } = harness()
    jest.mocked(gateway.update).mockReturnValue('dropped-closed')
    store.commit('temperature', 0.2)
    expect(store.getSnapshot().pendingKeys.size).toBe(0)
  })

  it('sends a dependent max_tokens clamp only after the model is confirmed', () => {
    const { gateway, confirm } = harness()
    const cappedProfile = toConfigurationProfile(
      { model_id: 'large', max_tokens: 8192 },
      null,
      buildModelCatalog([
        { id: 'large', name: 'Large', modelFamily: 'test', supportsTemperature: true, maxOutputTokens: 8192 },
        { id: 'small', name: 'Small', modelFamily: 'test', supportsTemperature: true, maxOutputTokens: 4096 },
      ], []),
    )
    const cappedStore = new ModelConfigStore({
      profile: cappedProfile,
      gateway,
      notifications: { success: jest.fn(), error: jest.fn(), info: jest.fn(), warning: jest.fn() },
      connection: {
        state: { status: 'open', attempt: 0, nextRetryAt: null },
        onStateChange: () => () => undefined,
      },
    })

    cappedStore.commit('model_id', 'small')
    expect(gateway.update).toHaveBeenCalledTimes(1)

    confirm({ activeOverrides: { model_id: 'small' }, appliedOverrides: { model_id: 'small' }, rejectedOverrides: [] })
    expect(gateway.update).toHaveBeenLastCalledWith({ max_tokens: 4096 })
    expect(cappedStore.getSnapshot().pendingKeys).toEqual(new Set(['max_tokens']))
  })
})

// XMGPLAT-12426
describe('ModelConfigStore provider selection', () => {
  const model = (id: string, maxOutputTokens: number | null = 8192) => ({
    id, name: id, modelFamily: 'family', supportsTemperature: true, maxOutputTokens,
  })
  const providerHarness = () => {
    let updated: ((event: ConfigUpdatedEvent) => void) | undefined
    const gateway: ConfigurationGateway = {
      update: jest.fn<ConfigurationGateway['update']>(() => 'sent'),
      reset: jest.fn<ConfigurationGateway['reset']>(() => 'sent'),
      onUpdated(callback) {
        updated = callback
        return () => { updated = undefined }
      },
    }
    const notifications = { success: jest.fn(), error: jest.fn(), info: jest.fn(), warning: jest.fn() }
    const catalog = withProviders(
      buildModelCatalog([model('claude')], []),
      [{ id: 'bedrock', label: 'Amazon Bedrock' }, { id: 'openai', label: 'OpenAI' }, { id: 'local', label: 'Local' }],
      'bedrock',
      { openai: [model('openai:gpt-4o')], local: [model('local:qwen3', 2048), model('local:gpt-4o')] },
    )
    const store = new ModelConfigStore({
      profile: toConfigurationProfile({ model_id: 'claude', max_tokens: 8192 }, null, catalog),
      gateway,
      notifications,
      connection: { state: { status: 'open', attempt: 0, nextRetryAt: null }, onStateChange: () => () => undefined },
    })
    return { gateway, notifications, store, confirm: (event: ConfigUpdatedEvent) => updated?.(event) }
  }

  it('sends only the provider when it lacks the current model, and follows the confirmed default model', () => {
    const { gateway, store, confirm } = providerHarness()

    store.selectProvider('local')

    expect(gateway.update).toHaveBeenCalledWith({ provider: 'local' })
    expect(store.getSnapshot().pendingKeys).toEqual(new Set(['model_id']))
    expect(effectiveProviderId(store.getSnapshot().profile)).toBe('bedrock')

    confirm({ activeOverrides: { model_id: 'local:qwen3' }, appliedOverrides: { model_id: 'local:qwen3' }, rejectedOverrides: [] })

    expect(effectiveProviderId(store.getSnapshot().profile)).toBe('local')
  })

  it('keeps the current model when the new provider offers it too', () => {
    const { gateway, store, confirm } = providerHarness()
    confirm({ activeOverrides: { model_id: 'openai:gpt-4o' }, appliedOverrides: {}, rejectedOverrides: [] })

    store.selectProvider('local')

    expect(gateway.update).toHaveBeenCalledWith({ provider: 'local', model_id: 'local:gpt-4o' })
  })

  it('does nothing when the provider is already selected', () => {
    const { gateway, store } = providerHarness()

    store.selectProvider('bedrock')

    expect(gateway.update).not.toHaveBeenCalled()
    expect(store.getSnapshot().pendingKeys.size).toBe(0)
  })

  it('re-validates max_tokens against the new provider model', () => {
    const { gateway, store, confirm } = providerHarness()
    store.selectProvider('local')

    confirm({ activeOverrides: { model_id: 'local:qwen3' }, appliedOverrides: { model_id: 'local:qwen3' }, rejectedOverrides: [] })

    expect(gateway.update).toHaveBeenLastCalledWith({ max_tokens: 2048 })
  })

  it('falls back to the default provider with a notice when the persisted one is stale', () => {
    const { notifications, store, confirm } = providerHarness()
    const reason = "provider 'gone' is not a configured provider; the provider and model selection was not applied"

    confirm({ activeOverrides: {}, appliedOverrides: {}, rejectedOverrides: [reason] })

    expect(effectiveProviderId(store.getSnapshot().profile)).toBe('bedrock')
    expect(notifications.warning).toHaveBeenCalledWith(expect.any(String), { description: reason })
  })
})
