import { useState, type ReactElement, type ReactNode } from 'react'

import { Button } from '@/components/ui/button'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuSub,
  DropdownMenuSubContent,
  DropdownMenuSubTrigger,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { MODEL_CONFIG_COPY } from '@/shared/copy/model-config'

import {
  baseModels,
  familyOf,
  findModel,
  representativeModel,
  withDefaultRegion,
  type ModelCatalog,
} from '@/domains/model-config/domain/model-catalog'

export type ModelPickerProps = {
  readonly catalog: ModelCatalog
  readonly selectedModelId: string | null
  readonly disabled?: boolean
  readonly onSelect: (modelId: string) => void
  /** False when the allow-list forbids `model_id`: the families are hidden, the footer stays. */
  readonly selectable?: boolean
  readonly triggerRender?: ReactElement
  readonly triggerContent?: ReactNode
  readonly footer?: ReactNode
}

type FamilyModelsProps = Pick<ModelPickerProps, 'selectedModelId' | 'onSelect'> & {
  readonly family: ModelCatalog['families'][number]
  readonly defaultRegion: string | null
}

function FamilyModels({ family, defaultRegion, selectedModelId, onSelect }: FamilyModelsProps) {
  return (
    <DropdownMenuRadioGroup
      value={selectedModelId}
      onValueChange={(value: unknown) => {
        if (typeof value === 'string') {
          onSelect(value)
        }
      }}
    >
      {baseModels(family, defaultRegion).map((model) => (
        // FR-CFG-003a: the built-in radio indicator marks the current model as selected. Regional
        // variants collapse into one entry; the region is picked in the settings dialog.
        <DropdownMenuRadioItem key={model.id} value={model.id}>
          {model.name}
        </DropdownMenuRadioItem>
      ))}
    </DropdownMenuRadioGroup>
  )
}

const DEFAULT_TRIGGER = <Button type="button" variant="outline" />

type FamilyMenusProps = Pick<ModelPickerProps, 'catalog' | 'selectedModelId' | 'onSelect'> & {
  readonly openFamily: string | null
  readonly onOpenFamilyChange: (update: (prev: string | null) => string | null) => void
}

// Provider > family > model: a provider-scoped catalog is headed by its provider's label.
function FamilyMenus({ catalog, selectedModelId, onSelect, openFamily, onOpenFamilyChange }: FamilyMenusProps) {
  const [provider] = catalog.providers ?? []
  const families = catalog.families.map((family) => (
    <DropdownMenuSub
      key={family.modelFamily}
      open={openFamily === family.modelFamily}
      onOpenChange={(open) => onOpenFamilyChange((prev) => (open ? family.modelFamily : prev === family.modelFamily ? null : prev))}
    >
      <DropdownMenuSubTrigger>{family.modelFamily}</DropdownMenuSubTrigger>
      <DropdownMenuSubContent
        sideOffset={10}
        // Grow upward from the family row: the picker lives at the bottom of the viewport.
        align="end"
        className="max-h-[min(70vh,36rem)] max-w-[calc(100vw-1rem)] overflow-y-auto"
      >
        <FamilyModels
          family={family}
          defaultRegion={catalog.defaultRegion ?? null}
          selectedModelId={selectedModelId}
          // A region-less entry stands for the model's "Default" region: send its concrete variant.
          onSelect={(id) => onSelect(withDefaultRegion(catalog, id))}
        />
      </DropdownMenuSubContent>
    </DropdownMenuSub>
  ))

  return catalog.providers?.length === 1 && provider !== undefined ? (
    <DropdownMenuGroup>
      <DropdownMenuLabel>{provider.label}</DropdownMenuLabel>
      {families}
    </DropdownMenuGroup>
  ) : families
}

// FR-CFG-003/003a/003b/016/017: a two-level family → model menu on Base UI's `Menu`
// (`SubmenuRoot`/`SubmenuTrigger`), never a hand-positioned portal — arrow keys, Enter/Space and
// Escape all come from the primitive for free.
export function ModelPicker({
  catalog, selectedModelId, disabled = false, onSelect, selectable = true, triggerRender = DEFAULT_TRIGGER, triggerContent, footer,
}: ModelPickerProps) {
  const currentFamily = selectedModelId === null ? null : familyOf(catalog, selectedModelId)
  const currentModel = selectedModelId === null ? null : findModel(catalog, selectedModelId)
  const selectedBaseId = selectedModelId === null ? null : (representativeModel(catalog, selectedModelId)?.id ?? selectedModelId)
  // FR-CFG-003a, deferred to onOpenChangeComplete: opened alongside the parent, the submenu anchors to a still-moving trigger and jumps.
  const [openFamily, setOpenFamily] = useState<string | null>(null)

  return (
    <DropdownMenu
      onOpenChange={(open) => {
        if (!open) {
          setOpenFamily(null)
        }
      }}
      onOpenChangeComplete={(open) => {
        if (open) {
          setOpenFamily((prev) => prev ?? currentFamily?.modelFamily ?? null)
        }
      }}
    >
      <DropdownMenuTrigger disabled={disabled} render={triggerRender}>
        {triggerContent ?? currentModel?.name ?? MODEL_CONFIG_COPY.modelPicker.trigger}
      </DropdownMenuTrigger>
      <DropdownMenuContent className="w-auto min-w-48">
        {selectable ? (
          <FamilyMenus
            catalog={catalog}
            selectedModelId={selectedBaseId}
            onSelect={onSelect}
            openFamily={openFamily}
            onOpenFamilyChange={setOpenFamily}
          />
        ) : null}
        {footer}
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
