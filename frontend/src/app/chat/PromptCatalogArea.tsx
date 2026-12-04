import { useEffect, useState } from 'react'

import { useContainer, useContainerStore } from '@/app/bootstrap/container-context'
import { MESSAGING_COPY } from '@/shared/copy/messaging'
import { composerAvailability } from '@/domains/messaging/presentation/composer-policy'
import { allRequiredVariableNames } from '@/domains/prompt-catalog/domain/public'
import { PresetPromptBar } from '@/domains/prompt-catalog/presentation/PresetPromptBar'
import { PresetVariablePanel } from '@/domains/prompt-catalog/presentation/PresetVariablePanel'

const usePresetAvailability = () => {
  const { bootstrap } = useContainer()
  const { inputEnabled } = useContainerStore('identity')
  const { connection, awaitingResponse } = useContainerStore('chatSession')

  return composerAvailability(
    {
      inputEnabled,
      connected: connection.kind === 'connected',
      awaitingResponse,
      lockWhileResponding: bootstrap.lockInputWhileResponding,
    },
    MESSAGING_COPY.composer.disabled,
  )
}

const AREA_CLASS = 'mx-auto flex w-full max-w-4xl min-w-0 flex-col gap-6 text-left'

export type PromptCatalogAreaProps = {
  /** When set, presets open the skill of the same name in the composer instead of filling variables here. */
  readonly skill?: { readonly names: ReadonlySet<string>; readonly onPick: (name: string) => void }
}

// Skill mode: the ids are filled in the composer's own fields once the skill is chosen.
function SkillPresetBar({ names, onPick }: NonNullable<PromptCatalogAreaProps['skill']>) {
  const { promptCatalog } = useContainer()
  const { bindings } = useContainerStore('promptCatalog')
  const availability = usePresetAvailability()
  const presets = promptCatalog.catalog.presets.filter((preset) => names.has(preset.id))

  return (
    <div className={AREA_CLASS}>
      <PresetPromptBar
        catalog={{ ...promptCatalog.catalog, presets }}
        bindings={bindings}
        locked={!availability.enabled}
        lockedReason={availability.reason ?? ''}
        skipVariableChecks
        onActivate={onPick}
      />
    </div>
  )
}

function VariablePresetArea() {
  const { promptCatalog, replyNotifications } = useContainer()
  const { bindings, detected } = useContainerStore('promptCatalog')
  const [showValidationErrors, setShowValidationErrors] = useState(false)
  const availability = usePresetAvailability()

  // FR-PROMPT-008a/016: retried on every readiness change (mount, reconnect) — the store itself
  // guarantees at most one send no matter how many times this fires.
  useEffect(() => {
    promptCatalog.tryAutoSend(availability.enabled)
  }, [promptCatalog, availability.enabled])

  return (
    <div className={AREA_CLASS}>
      <PresetVariablePanel
        variableNames={allRequiredVariableNames(promptCatalog.catalog)}
        variables={promptCatalog.catalog.variables}
        bindings={bindings}
        detected={detected}
        showValidationErrors={showValidationErrors}
        onBindingChange={(name, value) => promptCatalog.bindVariable(name, value)}
      />
      <PresetPromptBar
        catalog={promptCatalog.catalog}
        bindings={bindings}
        locked={!availability.enabled}
        lockedReason={availability.reason ?? ''}
        onActivate={(presetId) => {
          setShowValidationErrors(true)
          // A preset click is a user send; the deep-link autosend above deliberately is not.
          if (promptCatalog.activatePreset(presetId).kind === 'sent') {
            replyNotifications.userSent()
          }
        }}
      />
    </div>
  )
}

// SPEC-013 §5 (Task 23 Phase 2): the one place `prompt-catalog` and `messaging` meet, alongside
// `ConversationView` — neither context imports the other (DESIGN-002 §3). Self-contained so
// `ConversationView` only has to render it as `ChatPanel`'s `presetArea`.
export function PromptCatalogArea({ skill }: PromptCatalogAreaProps = {}) {
  return skill === undefined ? <VariablePresetArea /> : <SkillPresetBar {...skill} />
}
