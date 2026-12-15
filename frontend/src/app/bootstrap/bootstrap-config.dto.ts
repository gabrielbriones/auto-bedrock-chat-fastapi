import { z } from 'zod';

import { err, ok, type Result } from '@/shared/kernel/result';

import type { ChatBootstrap } from '@/app/bootstrap/chat-bootstrap';
import { AUTH_EXPIRATION_BEHAVIOURS } from '@/domains/iam/domain/auth-policy';

// Wire shape for BC-001's `GET {chat}/config` (CONTRACT-001 §6), already camelCased by the
// backend mapper. Unknown keys are ignored by default `z.object` (not `.strict()`/`.passthrough()`).
const presetPromptSchema = z.object({
  id: z.string(),
  label: z.string(),
  description: z.string(),
  template: z.string(),
  group: z.string().optional(),
});

// The backend only camelCases top-level `ChatConfig` keys; nested model objects come through
// as the raw backend catalog shape (snake_case), so this one is translated explicitly.
const availableModelSchema = z
  .object({
    id: z.string(),
    name: z.string(),
    model_family: z.string(),
    supports_temperature: z.boolean(),
    // Older backends omit it; null when the model's profile does not say.
    max_input_tokens: z.number().nullable().default(null),
    // Null when the model's profile is unknown (e.g. a custom OpenAI-compatible model).
    max_output_tokens: z.number().nullable(),
  })
  .transform(({ model_family, supports_temperature, max_input_tokens, max_output_tokens, ...rest }) => ({
    ...rest,
    modelFamily: model_family,
    supportsTemperature: supports_temperature,
    maxInputTokens: max_input_tokens,
    maxOutputTokens: max_output_tokens,
  }));

const availableModelGroupSchema = z
  .object({
    model_family: z.string(),
    models: z.array(availableModelSchema),
  })
  .transform(({ model_family, models }) => ({ modelFamily: model_family, models }));

// Only `id`, `label` and `local_inference` are kept: any other provider detail is stripped, never stored or rendered.
const providerSchema = z
  .object({ id: z.string().min(1), label: z.string().min(1), local_inference: z.boolean().default(false) })
  .transform(({ local_inference, ...rest }) => ({ ...rest, localInference: local_inference }));

const bootstrapConfigSchema = z.object({
  websocketUrl: z.string(),
  uiEndpoint: z.string().regex(/^\/(?:[^/]+\/)*ui\/?$/, 'UI endpoint must end in /ui').default('/chat/ui'),
  authEnabled: z.boolean(),
  requireAuth: z.boolean(),
  supportedAuthTypes: z.array(z.string()),
  defaultAuthType: z.string(),
  modelId: z.string(),
  // Older backends omit it; bare ids then keep their "Default" region entry.
  defaultRegion: z.string().nullable().default(null),
  presetPrompts: z.array(presetPromptSchema),
  variables: z.array(z.record(z.string(), z.unknown())),
  ssoEnabled: z.boolean(),
  authExpirationBehaviour: z.enum(AUTH_EXPIRATION_BEHAVIOURS).default('none'),
  // Capped so `setInterval` (max 2^31-1 ms) never overflows into a tight renewal loop.
  ssoSessionRenewalIntervalSeconds: z.number().int().positive().max(2_147_483).default(3600),
  ssoLoginUrl: z.string(),
  ssoLogoutUrl: z.string(),
  // Older backends omit it; they also omit `authExpirationBehaviour`, so renewal never calls it.
  ssoRefreshUrl: z.string().default(''),
  ssoAuthenticated: z.boolean(),
  ssoUserDisplay: z.string().nullable(),
  feedbackEnabled: z.boolean(),
  lockInputWhileResponding: z.boolean(),
  adminEnabled: z.boolean(),
  adminPrefix: z.string(),
  dashboardUrl: z.string(),
  conversationPersistenceEnabled: z.boolean(),
  // Older backends omit it, and have no skill catalog either.
  skillsEnabled: z.boolean().default(false),
  enableConfigSidebar: z.boolean(),
  allowedDynamicOverrides: z.array(z.string()).nullable(),
  availableModels: z.array(availableModelSchema),
  availableModelGroups: z.array(availableModelGroupSchema),
  // Older backends omit the provider catalog: their single provider stays unnamed.
  providers: z.array(providerSchema).default([]),
  defaultProvider: z.string().nullable().default(null),
  providerModels: z.record(z.string(), z.array(availableModelSchema)).default({}),
  overrideDefaults: z.record(z.string(), z.unknown()),
  uiTitle: z.string(),
  appTitle: z.string(),
  modelDisplayName: z.string(),
  uiWelcomeMessage: z.string(),
});

export type BootstrapParseError = {
  readonly code: 'invalid-response';
  readonly title: string;
  readonly issues: readonly string[];
};

// Anti-corruption layer entry point (DESIGN-001 §8): the only place allowed to know the
// bootstrap wire shape. Never throws — malformed/incomplete input returns `err`.
export const toChatBootstrap = (input: unknown): Result<ChatBootstrap, BootstrapParseError> => {
  const parsed = bootstrapConfigSchema.safeParse(input);

  if (!parsed.success) {
    return err({
      code: 'invalid-response',
      title: 'Invalid bootstrap configuration',
      issues: parsed.error.issues.map((issue) => `${issue.path.join('.') || '(root)'}: ${issue.message}`),
    });
  }

  return ok(parsed.data);
};
