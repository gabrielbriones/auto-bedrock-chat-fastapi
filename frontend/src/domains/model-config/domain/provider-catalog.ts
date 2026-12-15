import {
  buildModelCatalog,
  familyOf,
  findModel,
  type ModelCatalog,
  type ProviderOption,
} from '@/domains/model-config/domain/model-catalog'
import type { ModelDescriptor } from '@/domains/model-config/domain/model-descriptor'

// Mirrors the backend's PROVIDER_ID_PATTERN (autolangchat/providers/base.py).
const PROVIDER_ID = /^[a-z0-9][a-z0-9_-]*$/

const hasProviders = (catalog: ModelCatalog): boolean => (catalog.providers ?? []).length > 0

/**
 * Adds the provider level to `base`, the default provider's catalog; every other provider's models
 * are grouped by family. Without the default provider among `providers` there is nothing to choose
 * between, so `base` comes back unchanged (a single, unnamed provider).
 */
export const withProviders = (
  base: ModelCatalog,
  providers: readonly ProviderOption[],
  defaultProviderId: string | null,
  modelsByProvider: Readonly<Record<string, readonly ModelDescriptor[]>>,
): ModelCatalog => {
  if (!providers.some((provider) => provider.id === defaultProviderId)) {
    return base
  }

  const families = providers.flatMap((provider) => {
    const own =
      provider.id === defaultProviderId && base.families.length > 0
        ? base.families
        : buildModelCatalog(modelsByProvider[provider.id] ?? [], []).families
    return own.map((family) => ({ ...family, providerId: provider.id }))
  })

  return { ...base, families, providers, defaultProviderId }
}

/**
 * The provider serving `modelId`: its catalog entry's, else its `provider:` prefix (which counts
 * even for a provider no longer configured, as on the server), else the default provider. Null
 * when the server names no providers.
 */
export const providerOf = (catalog: ModelCatalog, modelId: string): string | null => {
  if (!hasProviders(catalog)) {
    return null
  }

  const listed = familyOf(catalog, modelId)?.providerId
  if (listed !== undefined) {
    return listed
  }

  const separator = modelId.indexOf(':')
  const prefix = modelId.slice(0, separator)
  if (separator > 0 && separator < modelId.length - 1 && PROVIDER_ID.test(prefix)) {
    return prefix
  }
  return catalog.defaultProviderId ?? null
}

/** `providerId`'s display label; the raw id for a provider that is no longer configured. */
export const providerLabel = (catalog: ModelCatalog, providerId: string): string =>
  catalog.providers?.find((provider) => provider.id === providerId)?.label ?? providerId

export const isLocalInference = (catalog: ModelCatalog, providerId: string | null): boolean =>
  providerId !== null && catalog.providers?.find((provider) => provider.id === providerId)?.localInference === true

/** `catalog` narrowed to `providerId`'s models: the only ones the model picker offers. */
export const providerCatalog = (catalog: ModelCatalog, providerId: string | null): ModelCatalog =>
  providerId === null || !hasProviders(catalog)
    ? catalog
    : {
        ...catalog,
        families: catalog.families.filter((family) => family.providerId === providerId),
        providers: (catalog.providers ?? []).filter((provider) => provider.id === providerId),
      }

// The id `modelId`'s own provider knows it by: canonical keys prefix every non-default provider's ids.
const ownModelId = (catalog: ModelCatalog, modelId: string): string => {
  const providerId = providerOf(catalog, modelId)
  return providerId !== null && providerId !== catalog.defaultProviderId && modelId.startsWith(`${providerId}:`)
    ? modelId.slice(providerId.length + 1)
    : modelId
}

/** The key of `modelId`'s model on `providerId` when that provider offers the same model, else null. */
export const sameModelOn = (catalog: ModelCatalog, modelId: string, providerId: string): string | null => {
  const own = ownModelId(catalog, modelId)
  const key = providerId === catalog.defaultProviderId ? own : `${providerId}:${own}`
  return findModel(providerCatalog(catalog, providerId), key)?.id ?? null
}
