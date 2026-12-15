import { describe, expect, it } from '@jest/globals'

import { buildModelCatalog } from '@/domains/model-config/domain/model-catalog'
import type { ModelDescriptor } from '@/domains/model-config/domain/model-descriptor'
import {
  providerCatalog,
  providerLabel,
  providerOf,
  sameModelOn,
  withProviders,
} from '@/domains/model-config/domain/provider-catalog'

const model = (id: string, name: string, modelFamily: string): ModelDescriptor => ({
  id, name, modelFamily, supportsTemperature: true, maxOutputTokens: 4096,
})

const SONNET = model('us.anthropic.claude-sonnet-5', 'Claude Sonnet 5', 'Anthropic')
const GPT_ON_OPENAI = model('openai:gpt-4o', 'GPT-4o', 'OpenAI')
const GPT_ON_LOCAL = model('local:gpt-4o', 'GPT-4o (local)', 'OpenAI')
const QWEN = model('local:qwen3', 'Qwen 3', 'Qwen')

const PROVIDERS = [
  { id: 'bedrock', label: 'Amazon Bedrock' },
  { id: 'openai', label: 'OpenAI' },
  { id: 'local', label: 'Local models' },
]

const catalog = withProviders(buildModelCatalog([SONNET], [], 'us'), PROVIDERS, 'bedrock', {
  bedrock: [SONNET],
  openai: [GPT_ON_OPENAI],
  local: [QWEN, GPT_ON_LOCAL],
})

describe('withProviders', () => {
  it('groups provider > family > model, in provider order', () => {
    expect(catalog.families.map((family) => [family.providerId, family.modelFamily])).toEqual([
      ['bedrock', 'Anthropic'],
      ['openai', 'OpenAI'],
      ['local', 'Qwen'],
      ['local', 'OpenAI'],
    ])
    expect(catalog.providers).toEqual(PROVIDERS)
    expect(catalog.defaultProviderId).toBe('bedrock')
    expect(catalog.defaultRegion).toBe('us')
  })

  it('keeps the default provider families of the base catalog (its sorted groups)', () => {
    const base = buildModelCatalog([SONNET], [{ modelFamily: 'Claude', models: [SONNET] }])
    const withGroups = withProviders(base, PROVIDERS, 'bedrock', { bedrock: [SONNET] })

    expect(withGroups.families[0]).toEqual({ modelFamily: 'Claude', models: [SONNET], providerId: 'bedrock' })
  })

  it('leaves the catalog unnamed without providers or without the default one among them', () => {
    const base = buildModelCatalog([SONNET], [])

    expect(withProviders(base, [], null, {})).toBe(base)
    expect(withProviders(base, [{ id: 'local', label: 'Local' }], 'bedrock', { local: [QWEN] })).toBe(base)
  })
})

describe('providerOf', () => {
  it('reads the provider from the catalog entry', () => {
    expect(providerOf(catalog, SONNET.id)).toBe('bedrock')
    expect(providerOf(catalog, QWEN.id)).toBe('local')
  })

  it('falls back to the provider prefix, even for a provider no longer configured', () => {
    expect(providerOf(catalog, 'openai:gpt-5')).toBe('openai')
    expect(providerOf(catalog, 'removed:model')).toBe('removed')
  })

  it('treats a bare or Bedrock-versioned id as the default provider', () => {
    expect(providerOf(catalog, 'anthropic.claude-v2:1')).toBe('bedrock')
    expect(providerOf(catalog, 'unknown-model')).toBe('bedrock')
  })

  it('names no provider when the server names none', () => {
    expect(providerOf(buildModelCatalog([SONNET], []), 'local:qwen3')).toBeNull()
  })
})

describe('providerLabel', () => {
  it('shows the configured label, or the raw id of a removed provider', () => {
    expect(providerLabel(catalog, 'local')).toBe('Local models')
    expect(providerLabel(catalog, 'removed')).toBe('removed')
  })
})

describe('providerCatalog', () => {
  it('narrows the catalog to one provider, headed by that provider', () => {
    const local = providerCatalog(catalog, 'local')

    expect(local.families.flatMap((family) => family.models.map((entry) => entry.id))).toEqual([QWEN.id, GPT_ON_LOCAL.id])
    expect(local.providers).toEqual([{ id: 'local', label: 'Local models' }])
    expect(local.defaultRegion).toBe('us')
  })

  it('returns an unnamed catalog unchanged', () => {
    const unnamed = buildModelCatalog([SONNET], [])
    expect(providerCatalog(unnamed, null)).toBe(unnamed)
    expect(providerCatalog(unnamed, 'bedrock')).toBe(unnamed)
  })
})

describe('sameModelOn', () => {
  it('finds the same model on another provider', () => {
    expect(sameModelOn(catalog, GPT_ON_OPENAI.id, 'local')).toBe(GPT_ON_LOCAL.id)
    expect(sameModelOn(catalog, GPT_ON_LOCAL.id, 'openai')).toBe(GPT_ON_OPENAI.id)
  })

  it('is null when the provider does not offer the model', () => {
    expect(sameModelOn(catalog, SONNET.id, 'local')).toBeNull()
    expect(sameModelOn(catalog, QWEN.id, 'bedrock')).toBeNull()
  })
})
