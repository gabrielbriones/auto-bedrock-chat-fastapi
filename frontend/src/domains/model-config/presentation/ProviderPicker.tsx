import { ServerIcon } from 'lucide-react'

import { Button } from '@/components/ui/button'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { MODEL_CONFIG_COPY } from '@/shared/copy/model-config'

import type { ProviderOption } from '@/domains/model-config/domain/model-catalog'

const { provider: COPY } = MODEL_CONFIG_COPY

export type ProviderPickerProps = {
  readonly providers: readonly ProviderOption[]
  readonly selectedProviderId: string | null
  /** The label of the selected provider, also when it is no longer configured. */
  readonly selectedLabel: string
  readonly disabled?: boolean
  /** False when the allow-list forbids choosing a model: the label stays, the menu goes. */
  readonly selectable?: boolean
  readonly onSelect: (providerId: string) => void
}

const TRIGGER = (
  <Button
    type="button"
    variant="ghost"
    size="sm"
    className="max-w-48 text-sm text-muted-foreground hover:bg-transparent hover:text-foreground aria-expanded:bg-transparent aria-expanded:text-foreground dark:hover:bg-transparent"
  />
)

// The menu only exists with a choice to make; one provider is just named next to the model.
export function ProviderPicker({
  providers, selectedProviderId, selectedLabel, disabled = false, selectable = true, onSelect,
}: ProviderPickerProps) {
  if (selectedProviderId === null) {
    return null
  }

  if (providers.length < 2 || !selectable) {
    return (
      <span className="inline-flex max-w-48 items-center gap-1.5 px-2 text-sm text-muted-foreground" title={COPY.current(selectedLabel)}>
        <ServerIcon aria-hidden className="size-4 shrink-0" />
        <span className="truncate">{selectedLabel}</span>
      </span>
    )
  }

  return (
    <DropdownMenu>
      <DropdownMenuTrigger disabled={disabled} render={TRIGGER} aria-label={COPY.trigger(selectedLabel)}>
        <ServerIcon aria-hidden />
        <span className="truncate">{selectedLabel}</span>
      </DropdownMenuTrigger>
      <DropdownMenuContent className="w-auto min-w-48">
        <DropdownMenuGroup>
          <DropdownMenuLabel>{COPY.label}</DropdownMenuLabel>
          <DropdownMenuRadioGroup
            value={selectedProviderId}
            onValueChange={(value: unknown) => {
              if (typeof value === 'string' && value !== selectedProviderId) {
                onSelect(value)
              }
            }}
          >
            {providers.map((provider) => (
              <DropdownMenuRadioItem key={provider.id} value={provider.id}>
                {provider.label}
              </DropdownMenuRadioItem>
            ))}
          </DropdownMenuRadioGroup>
        </DropdownMenuGroup>
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
