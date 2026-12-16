import { XIcon } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { Dialog, DialogClose, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { MODEL_CONFIG_COPY } from '@/shared/copy/model-config'

import type { ModelDescriptor } from '@/domains/model-config/domain/model-descriptor'
import { formatTokenCount } from '@/domains/telemetry/domain/public'

const { info: COPY } = MODEL_CONFIG_COPY

export type ModelInfoDialogProps = {
  readonly open: boolean
  readonly onOpenChange: (open: boolean) => void
  /** Null when the selected model is not in the catalog: its id is all there is to show. */
  readonly model: ModelDescriptor | null
  readonly modelId: string
}

const tokens = (value: number | null | undefined): string =>
  value === null || value === undefined ? COPY.unknown : formatTokenCount(value, 'exact')

function Row({ label, value }: { readonly label: string; readonly value: string }) {
  return (
    <div className="flex justify-between gap-6">
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="text-end tabular-nums">{value}</dd>
    </div>
  )
}

// Read-only stand-in for `SettingsDialog` on local-inference providers, whose models keep the default settings.
export function ModelInfoDialog({ open, onOpenChange, model, modelId }: ModelInfoDialogProps) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent showCloseButton={false} className="flex flex-col gap-0 p-0 sm:max-w-md">
        <DialogHeader className="flex-row items-center gap-1 border-b border-border py-3 ps-6 pe-3">
          <DialogTitle className="me-auto">{COPY.title}</DialogTitle>
          <DialogClose render={<Button type="button" variant="ghost" size="icon-sm" aria-label={COPY.close} />}>
            <XIcon aria-hidden />
          </DialogClose>
        </DialogHeader>
        <div className="grid gap-4 px-6 py-5 text-sm">
          <DialogDescription>{COPY.defaults}</DialogDescription>
          <dl className="grid gap-2">
            <Row label={COPY.name} value={model?.name ?? modelId} />
            <Row label={COPY.family} value={model?.modelFamily || COPY.unknown} />
            <Row label={COPY.maxInputTokens} value={tokens(model?.maxInputTokens)} />
            <Row label={COPY.maxOutputTokens} value={tokens(model?.maxOutputTokens)} />
          </dl>
        </div>
      </DialogContent>
    </Dialog>
  )
}
