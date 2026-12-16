// Frontend-facing shape of BC-001's `GET {chat}/config` response (CONTRACT-001 §6). Splitting
// this into `IamPolicy` / `PromptCatalog` / `ConfigurationProfile` / `FeatureFlags` (DESIGN-001 §8)
// happens once those bounded contexts land; today's consumers (container, provider) need one type.
import type { AuthExpirationBehaviour } from '@/domains/iam/domain/auth-policy'

export type PresetPromptConfig = {
  readonly id: string;
  readonly label: string;
  readonly description: string;
  readonly template: string;
  readonly group?: string | undefined;
};

export type AvailableModel = {
  readonly id: string;
  readonly name: string;
  readonly modelFamily: string;
  readonly supportsTemperature: boolean;
  readonly maxInputTokens: number | null;
  readonly maxOutputTokens: number | null;
};

export type ProviderConfig = {
  readonly id: string;
  readonly label: string;
  /** Served on our own hardware: no cost is shown and its models keep the default settings. */
  readonly localInference: boolean;
};

export type AvailableModelGroup = {
  readonly modelFamily: string;
  readonly models: readonly AvailableModel[];
};

export type ChatBootstrap = {
  readonly websocketUrl: string;
  readonly uiEndpoint: string;
  readonly authEnabled: boolean;
  readonly requireAuth: boolean;
  readonly supportedAuthTypes: readonly string[];
  readonly defaultAuthType: string;
  readonly modelId: string;
  /** Inference-profile prefix the server resolves bare model ids to; null from older backends. */
  readonly defaultRegion: string | null;
  readonly presetPrompts: readonly PresetPromptConfig[];
  readonly variables: readonly Readonly<Record<string, unknown>>[];
  readonly ssoEnabled: boolean;
  readonly authExpirationBehaviour: AuthExpirationBehaviour
  readonly ssoSessionRenewalIntervalSeconds: number;
  readonly ssoLoginUrl: string;
  readonly ssoLogoutUrl: string;
  readonly ssoRefreshUrl: string;
  readonly ssoAuthenticated: boolean;
  readonly ssoUserDisplay: string | null;
  readonly feedbackEnabled: boolean;
  readonly lockInputWhileResponding: boolean;
  readonly adminEnabled: boolean;
  readonly adminPrefix: string;
  readonly dashboardUrl: string;
  readonly conversationPersistenceEnabled: boolean;
  readonly skillsEnabled: boolean;
  readonly enableConfigSidebar: boolean;
  readonly allowedDynamicOverrides: readonly string[] | null;
  readonly availableModels: readonly AvailableModel[];
  readonly availableModelGroups: readonly AvailableModelGroup[];
  /** Selectable providers in configuration order; empty from older backends. */
  readonly providers: readonly ProviderConfig[];
  readonly defaultProvider: string | null;
  /** Each provider's model catalog, model ids as the `model_id` override accepts them. */
  readonly providerModels: Readonly<Record<string, readonly AvailableModel[]>>;
  readonly overrideDefaults: Readonly<Record<string, unknown>>;
  readonly uiTitle: string;
  readonly appTitle: string;
  readonly modelDisplayName: string;
  readonly uiWelcomeMessage: string;
};
