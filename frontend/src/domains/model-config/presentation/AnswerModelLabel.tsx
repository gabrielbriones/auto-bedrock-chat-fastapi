import { useContainerStore } from '@/app/bootstrap/container-context'
import { MODEL_CONFIG_COPY } from '@/shared/copy/model-config'

import { modelDisplayName } from '@/domains/model-config/domain/model-catalog'
import { providerLabel, providerOf } from '@/domains/model-config/domain/provider-catalog'

export type AnswerModelLabelProps = {
  readonly modelId: string
  /** The server's display name when it sent one; else the catalog's, else the raw id. */
  readonly modelName: string | null
  /** The provider the server reported; else the one `modelId` names. */
  readonly providerId: string | null
  readonly unpriced: boolean
}

function Separator() {
  return <span aria-hidden="true">·</span>
}

// Which model and provider wrote an answer, so a mid-conversation switch shows on the replies after it.
export function AnswerModelLabel({ modelId, modelName, providerId, unpriced }: AnswerModelLabelProps) {
  const { catalog } = useContainerStore('modelConfig').profile
  const provider = providerId ?? providerOf(catalog, modelId)

  return (
    <span data-slot="answer-source" className="inline-flex min-w-0 items-center gap-1 text-xs text-muted-foreground">
      <span className="truncate">{modelName ?? modelDisplayName(catalog, modelId)}</span>
      {provider === null ? null : (
        <>
          <Separator />
          <span className="truncate">{providerLabel(catalog, provider)}</span>
        </>
      )}
      {unpriced ? (
        <>
          <Separator />
          <span className="shrink-0">{MODEL_CONFIG_COPY.answer.costUnavailable}</span>
        </>
      ) : null}
    </span>
  )
}
