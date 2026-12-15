import type { SendResult, Unsubscribe } from '@/shared/ws/socket-client'

import type { OverrideKey, OverrideValue } from '@/domains/model-config/domain/override-key'

export type ConfigUpdatedEvent = {
  readonly activeOverrides: Readonly<Partial<Record<OverrideKey, OverrideValue>>>
  readonly appliedOverrides: Readonly<Partial<Record<OverrideKey, OverrideValue>>>
  readonly rejectedOverrides: readonly string[]
}

// `provider` is sent but never kept as an override: the confirmed `model_id` already names its provider.
export type ConfigurationUpdate = Readonly<Partial<Record<OverrideKey, OverrideValue>>> & {
  readonly provider?: string
}

export interface ConfigurationGateway {
  update(overrides: ConfigurationUpdate): SendResult
  reset(): SendResult
  onUpdated(callback: (event: ConfigUpdatedEvent) => void): Unsubscribe
}
