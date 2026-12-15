import { createTokenCount, type TokenCount } from '@/domains/telemetry/domain/public'

import type { TranscriptEntry } from '@/domains/messaging/domain/transcript'
import type { AnswerModel, ContextFill, TurnUsage } from '@/domains/messaging/domain/turn'

/** Usage of every answer in the open conversation that reported any. */
export type SessionUsage = {
  readonly tokens: TokenCount
  /** Sum of the priced answers; null when none is priced. */
  readonly estimatedCost: number | null
  readonly currency: string | null
  /** Answers whose usage carries no estimate, so the sum leaves them out. */
  readonly unpricedAnswers: number
  readonly answers: number
  /** Some answer's totals are still pending. */
  readonly pending: boolean
  /** Every answer came from a local-inference provider: there is no cost to speak of. */
  readonly costHidden: boolean
  /** As of the latest answer only: an older reading would be stale once the conversation grew. */
  readonly context: ContextFill | null
}

type AnswerUsage = { readonly usage: TurnUsage; readonly local: boolean }

const usages = (entries: readonly TranscriptEntry[], hidesCost: (model: AnswerModel) => boolean): AnswerUsage[] =>
  entries.flatMap((entry) =>
    entry.message.role === 'assistant' && entry.activity?.usage
      ? [{ usage: entry.activity.usage, local: entry.activity.model !== undefined && hidesCost(entry.activity.model) }]
      : [],
  )

const isCompletedAnswer = (entry: TranscriptEntry): boolean =>
  entry.message.role === 'assistant' &&
  !entry.transient &&
  !entry.progress &&
  !entry.pending &&
  !entry.streaming &&
  entry.interrupted === null

// Local-inference answers (`hidesCost`) count toward tokens only: they are neither priced nor unpriced.
export const sessionUsage = (
  entries: readonly TranscriptEntry[],
  hidesCost: (model: AnswerModel) => boolean = () => false,
): SessionUsage | null => {
  const answered = usages(entries, hidesCost)
  if (answered.length === 0) {
    return null
  }
  const all = answered.map(({ usage }) => usage)
  const costed = answered.filter(({ local }) => !local).map(({ usage }) => usage)

  // Independent of `all`: a newer answer without usage must not leave an older reading standing.
  const latestAnswer = entries.filter(isCompletedAnswer).at(-1)

  const currency = costed.find((usage) => usage.estimatedCost !== null)?.currency ?? null
  // A second currency cannot be added to the first, so it counts as unpriced.
  const priced = costed.filter((usage) => usage.estimatedCost !== null && usage.currency === currency)
  const sum = (pick: (tokens: TokenCount) => number): number =>
    all.reduce((total, usage) => total + pick(usage.tokens), 0)

  return {
    tokens: createTokenCount(
      sum((tokens) => tokens.input),
      sum((tokens) => tokens.output),
      sum((tokens) => tokens.cacheRead),
      sum((tokens) => tokens.cacheWrite),
    ),
    estimatedCost: priced.length === 0 ? null : priced.reduce((total, usage) => total + (usage.estimatedCost ?? 0), 0),
    currency,
    unpricedAnswers: costed.length - priced.length,
    answers: all.length,
    pending: all.some((usage) => !usage.final),
    costHidden: costed.length === 0,
    context: latestAnswer?.activity?.usage?.context ?? null,
  }
}
