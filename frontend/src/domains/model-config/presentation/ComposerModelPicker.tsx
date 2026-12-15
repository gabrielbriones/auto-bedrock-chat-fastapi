import { useState } from 'react'
import { InfoIcon, Loader2Icon, SlidersHorizontalIcon } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { DropdownMenuItem, DropdownMenuSeparator } from '@/components/ui/dropdown-menu'
import { MODEL_CONFIG_COPY } from '@/shared/copy/model-config'

import { useContainer, useContainerStore } from '@/app/bootstrap/container-context'
import type { ConfigurationProfile } from '@/domains/model-config/domain/configuration-profile'
import { effectiveModelId, effectiveProviderId, resolveEffectiveModel } from '@/domains/model-config/domain/effective-model'
import { representativeModel } from '@/domains/model-config/domain/model-catalog'
import { isLocalInference, providerCatalog, providerLabel } from '@/domains/model-config/domain/provider-catalog'
import { visibleFields } from '@/domains/model-config/domain/visible-fields'
import { ModelInfoDialog } from '@/domains/model-config/presentation/ModelInfoDialog'
import { ModelPicker } from '@/domains/model-config/presentation/ModelPicker'
import { ModelFamilyLogo } from '@/domains/model-config/presentation/ModelFamilyLogo'
import { ProviderPicker } from '@/domains/model-config/presentation/ProviderPicker'
import { SettingsDialog } from '@/domains/model-config/presentation/SettingsDialog'

export type ComposerModelPickerProps = {
  readonly configuredModel: { readonly id: string; readonly name: string } | null
}

const TRIGGER = (
  <Button
    type="button"
    variant="ghost"
    size="sm"
    className="max-w-64 text-sm text-muted-foreground hover:bg-transparent hover:text-foreground aria-expanded:bg-transparent aria-expanded:text-foreground dark:hover:bg-transparent"
  />
)

function TriggerContent({ name, modelFamily, pending }: { readonly name: string; readonly modelFamily: string | null; readonly pending: boolean }) {
  return (
    <>
      {pending ? (
        <>
          <Loader2Icon aria-hidden className="animate-spin" />
          <span className="sr-only">{MODEL_CONFIG_COPY.pending}</span>
        </>
      ) : <ModelFamilyLogo modelFamily={modelFamily} />}
      <span className="truncate">{name}</span>
    </>
  )
}

const displayedModelName = (
  profile: ConfigurationProfile,
  configuredModel: ComposerModelPickerProps['configuredModel'],
  fallback: string,
): string => {
  const modelId = effectiveModelId(profile)
  const baseModel = modelId === null ? undefined : (representativeModel(profile.catalog, modelId) ?? undefined)
  if (baseModel !== undefined && baseModel.id !== modelId) {
    return baseModel.name
  }
  return configuredModel?.id === modelId ? configuredModel.name : (resolveEffectiveModel(profile)?.name ?? modelId ?? fallback)
}

type ComposerProviderPickerProps = {
  readonly profile: ConfigurationProfile
  readonly disabled: boolean
  readonly selectable: boolean
  readonly onSelect: (providerId: string) => void
}

function ComposerProviderPicker({ profile, disabled, selectable, onSelect }: ComposerProviderPickerProps) {
  const providerId = effectiveProviderId(profile)

  return (
    <ProviderPicker
      providers={profile.catalog.providers ?? []}
      selectedProviderId={providerId}
      selectedLabel={providerId === null ? '' : providerLabel(profile.catalog, providerId)}
      disabled={disabled}
      selectable={selectable}
      onSelect={onSelect}
    />
  )
}

type ComposerDialogProps = {
  readonly open: boolean
  readonly onOpenChange: (open: boolean) => void
  readonly localInference: boolean
}

// Local-inference models keep the default settings: they get a read-only information dialog instead.
function ComposerDialog({ open, onOpenChange, localInference }: ComposerDialogProps) {
  const { modelConfig } = useContainer()
  const { profile, pendingKeys, resetPending, rejectionReasons } = useContainerStore('modelConfig')

  return localInference ? (
    <ModelInfoDialog
      open={open}
      onOpenChange={onOpenChange}
      model={resolveEffectiveModel(profile)}
      modelId={effectiveModelId(profile) ?? ''}
    />
  ) : (
    <SettingsDialog
      open={open}
      onOpenChange={onOpenChange}
      profile={profile}
      pendingKeys={pendingKeys}
      resetPending={resetPending}
      rejectionReasons={rejectionReasons}
      onCommit={(key, value) => modelConfig.commit(key, value)}
      onDismissRejections={() => modelConfig.dismissRejections()}
      onReset={() => modelConfig.reset()}
    />
  )
}

// Lives in the composer (as in Copilot/ChatGPT/Gemini): the model is the setting that changes
// often; the rest (temperature, max tokens, ...) sits one step away in `SettingsDialog`. The
// provider sits right before it, and the model menu only lists that provider's models.
export function ComposerModelPicker({ configuredModel }: ComposerModelPickerProps) {
  const { bootstrap, modelConfig } = useContainer()
  const { profile, pendingKeys, resetPending } = useContainerStore('modelConfig')
  const [open, setOpen] = useState(false)
  const effectiveModel = resolveEffectiveModel(profile)
  const modelName = displayedModelName(profile, configuredModel, bootstrap.modelDisplayName)
  const pending = pendingKeys.size > 0 || resetPending
  const selectable = visibleFields(profile).includes('model_id')
  const localInference = isLocalInference(profile.catalog, effectiveProviderId(profile))

  return (
    <>
      <ComposerProviderPicker
        profile={profile}
        disabled={pendingKeys.has('model_id')}
        selectable={selectable}
        onSelect={(id) => modelConfig.selectProvider(id)}
      />
      <ModelPicker
        catalog={providerCatalog(profile.catalog, effectiveProviderId(profile))}
        selectedModelId={effectiveModelId(profile)}
        disabled={pendingKeys.has('model_id')}
        selectable={selectable}
        onSelect={(id) => modelConfig.commit('model_id', id)}
        triggerRender={TRIGGER}
        triggerContent={<TriggerContent name={modelName} modelFamily={effectiveModel?.modelFamily ?? null} pending={pending} />}
        footer={
          <>
            {selectable ? <DropdownMenuSeparator /> : null}
            <DropdownMenuItem onClick={() => setOpen(true)}>
              {localInference ? <InfoIcon aria-hidden /> : <SlidersHorizontalIcon aria-hidden />}
              {localInference ? MODEL_CONFIG_COPY.info.open : MODEL_CONFIG_COPY.dialog.open}
            </DropdownMenuItem>
          </>
        }
      />
      <ComposerDialog open={open} onOpenChange={setOpen} localInference={localInference} />
    </>
  )
}
