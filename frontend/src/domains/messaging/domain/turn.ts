import type { ConversationId, TurnId } from '@/shared/kernel/branded'
import { err, ok, type Result } from '@/shared/kernel/result'

import type { ChatMessage } from '@/domains/messaging/domain/message'
import type { UsagePurpose } from '@/shared/ws/usage-frames'

import type { TokenCount } from '@/domains/telemetry/domain/public'

// DESIGN-001 §3.1. The typing frame enters `streaming`; T-071 applies its cumulative text.
export type TurnStatus = 'composing' | 'sent' | 'streaming' | 'answered' | 'failed' | 'abandoned'

// ADR-008: `typing.message` is cumulative, never a delta — applying it always replaces.
export type StreamingSnapshotKind = 'text' | 'tool-progress'

export type ToolCall = {
  readonly id: string
  readonly name: string
  readonly arguments: unknown
}

export type ToolResult = {
  readonly toolCallId: string | null
  readonly name: string
  readonly result: unknown
  readonly error: unknown | null
}

export type LiveToolStatus = 'running' | 'succeeded' | 'failed'

/** A tool call as it happens, from its start frame through its end frame. */
export type LiveToolCall = {
  readonly id: string
  readonly name: string
  readonly arguments: unknown
  readonly status: LiveToolStatus
  readonly error: string | null
  readonly durationMs: number | null
}

export type KbCitation = {
  readonly documentId: string | null
  readonly title: string | null
  readonly source: string | null
  readonly url: string | null
  readonly score: number
}

/** One call purpose (`chat`, `summarization`, `title`, ...) of a turn's usage. */
export type PurposeUsage = {
  readonly purpose: UsagePurpose
  readonly tokens: TokenCount
}

/** How full the conversation leaves the model's input window, as of this answer. */
export type ContextFill = {
  readonly usedTokens: number
  readonly maxTokens: number
}

/** Every AI call a turn caused, summed; `final` is false while a later call can still add to it. */
export type TurnUsage = {
  readonly tokens: TokenCount
  readonly byPurpose: readonly PurposeUsage[]
  /** Null when any model used is unpriced: unknown, never zero. */
  readonly estimatedCost: number | null
  readonly currency: string | null
  readonly final: boolean
  /** Null when the model's input window is unknown. */
  readonly context: ContextFill | null
}

/** The model that wrote an answer, as the server reported it. */
export type AnswerModel = {
  readonly id: string
  /** The server's display name; null for loaded history, whose metadata carries only the id. */
  readonly name: string | null
  /** Null when the server did not say (loaded history): the id's provider prefix tells then. */
  readonly providerId: string | null
}

export type TurnActivity = {
  readonly toolCalls: readonly ToolCall[]
  readonly toolResults: readonly ToolResult[]
  readonly citations: readonly KbCitation[]
  /** The server condensed older context before answering this turn. */
  readonly truncated: boolean
  /** How long each call took, by tool call id, when it was watched live. */
  readonly toolDurationsMs?: Readonly<Record<string, number>>
  /** Null when the server reported none (older servers, failed turns). */
  readonly usage: TurnUsage | null
  /** Absent when the server did not name the model (older servers). */
  readonly model?: AnswerModel
}

export const NO_ACTIVITY: TurnActivity = {
  toolCalls: [],
  toolResults: [],
  citations: [],
  truncated: false,
  usage: null,
}

// A turn can end without an answer two ways, and they read differently to the user: the frame never
// left, or it left and the connection died before the answer landed.
export type AbandonReason = 'never-sent' | 'connection-lost'

export type Turn = {
  readonly id: TurnId
  readonly conversationId: ConversationId | null
  readonly request: ChatMessage
  readonly response: ChatMessage | null
  readonly status: TurnStatus
  /** The cumulative assistant snapshot so far (FR-MSG-006). Never the final `response`. */
  readonly streamText: string | null
  /** The latest tool-progress string (ADR-008), rendered instead of `streamText` while present. */
  readonly toolProgress: string | null
  /** Every tool call this turn has started so far, in start order, while the answer is pending. */
  readonly liveTools: readonly LiveToolCall[]
  /** Why the turn was abandoned; `null` for every other status. */
  readonly abandonReason: AbandonReason | null
  /** Final response provenance and context-loss notice data (FR-MSG-015...023). */
  readonly activity: TurnActivity
}

export type IllegalTransition = {
  readonly kind: 'illegal-transition'
  readonly from: TurnStatus
  readonly to: TurnStatus
}

export type TurnResult = Result<Turn, IllegalTransition>

const UNRESOLVED: readonly TurnStatus[] = ['sent', 'streaming']

// I3: one-way. Every resolution is only reachable from an unresolved turn, so a late duplicate
// frame cannot revive or re-answer a turn that already settled.
const transition = (turn: Turn, to: TurnStatus, next: Omit<Turn, 'status'>): TurnResult =>
  UNRESOLVED.includes(turn.status)
    ? ok({ ...next, status: to })
    : err({ kind: 'illegal-transition', from: turn.status, to })

export const createTurn = (
  id: TurnId,
  request: ChatMessage,
  conversationId: ConversationId | null = null,
): Turn => ({
  id,
  conversationId,
  request,
  response: null,
  status: 'sent',
  streamText: null,
  toolProgress: null,
  liveTools: [],
  abandonReason: null,
  activity: NO_ACTIVITY,
})

export const isUnresolved = (turn: Turn): boolean => UNRESOLVED.includes(turn.status)

// ADR-008: a `typing` frame matching "Calling {fn}... (n/total)" reports tool progress, not
// assistant content (FR-MSG-006). The server's "AI is thinking..." placeholder is a status notice
// too. Everything else is streamed text.
const TOOL_PROGRESS_PATTERN = /^(?:Calling .+\.\.\. \(\d+\/\d+\)|AI is thinking\.\.\.)$/

export const classifyTypingFrame = (text: string): StreamingSnapshotKind =>
  TOOL_PROGRESS_PATTERN.test(text) ? 'tool-progress' : 'text'

// I4: rejected outside {sent, streaming}. Text snapshots are cumulative (ADR-008): a snapshot
// shorter than what is already applied is a duplicate or an out-of-order replay and is dropped,
// so the final rendered text never regresses regardless of delivery order. Tool-progress strings
// are not cumulative — each is its own point-in-time status and always replaces the last one.
export const applyStreamingSnapshot = (
  turn: Turn,
  text: string,
  kind: StreamingSnapshotKind,
): TurnResult => {
  if (kind === 'tool-progress') {
    // Once tool calls are shown individually, the legacy "Calling fn... (n/total)" text is redundant.
    const toolProgress = turn.liveTools.length > 0 ? null : text
    return transition(turn, 'streaming', { ...turn, toolProgress })
  }

  const current = turn.streamText ?? ''
  const streamText = text.length >= current.length ? text : current

  // A text frame supersedes any tool-progress notice: the assistant is producing an answer again.
  return transition(turn, 'streaming', { ...turn, streamText, toolProgress: null })
}

// A new tool round ends whatever the model streamed before it, and the next model call streams
// from an empty snapshot again — so the text baseline resets rather than rejecting it as shorter.
export const startLiveTool = (
  turn: Turn,
  call: Pick<LiveToolCall, 'id' | 'name' | 'arguments'>,
): TurnResult => {
  if (turn.liveTools.some((tool) => tool.id === call.id)) {
    return transition(turn, 'streaming', turn)
  }

  const tool: LiveToolCall = {
    id: call.id,
    name: call.name,
    arguments: call.arguments,
    status: 'running',
    error: null,
    durationMs: null,
  }
  return transition(turn, 'streaming', {
    ...turn,
    streamText: null,
    toolProgress: null,
    liveTools: [...turn.liveTools, tool],
  })
}

export const finishLiveTool = (
  turn: Turn,
  id: string,
  error: string | null,
  durationMs: number | null,
): TurnResult =>
  transition(turn, 'streaming', {
    ...turn,
    liveTools: turn.liveTools.map((tool) =>
      tool.id === id ? { ...tool, status: error === null ? 'succeeded' : 'failed', error, durationMs } : tool,
    ),
  })

// I2: a response is attached exactly when the turn reaches `answered` or `failed`.
export const answerTurn = (
  turn: Turn,
  response: ChatMessage,
  conversationId: ConversationId | null = turn.conversationId,
  activity: TurnActivity = NO_ACTIVITY,
): TurnResult => {
  const watched = turn.liveTools.flatMap((tool) =>
    tool.durationMs === null ? [] : [[tool.id, tool.durationMs] as const],
  )
  const withDurations = watched.length > 0 ? { ...activity, toolDurationsMs: Object.fromEntries(watched) } : activity
  return transition(turn, 'answered', { ...turn, response, conversationId, activity: withDurations })
}

export const failTurn = (turn: Turn, response: ChatMessage): TurnResult =>
  transition(turn, 'failed', { ...turn, response })

// FR-MSG-024: a socket close abandons the pending turn rather than leaving it awaiting forever.
export const abandonTurn = (
  turn: Turn,
  reason: AbandonReason = 'connection-lost',
): TurnResult => transition(turn, 'abandoned', { ...turn, response: null, abandonReason: reason })
