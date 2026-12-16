import type { ConnectionState, SendResult, Unsubscribe } from '@/shared/ws/socket-client'
import type { Instant } from '@/shared/kernel/instant'
import type { MessageRole } from '@/domains/messaging/domain/message'
import type { KbCitation, ToolCall, ToolResult, TurnActivity, TurnUsage } from '@/domains/messaging/domain/turn'

export type LoadedHistoryMessage = {
  readonly id: string | null
  readonly role: MessageRole
  readonly text: string
  readonly at: Instant
  /** Tool rounds that produced this answer, already folded by the gateway; null for user messages. */
  readonly activity: TurnActivity | null
  /** The server closed this turn because it was cut off mid execution (`metadata.interrupted`). */
  readonly interrupted?: boolean
}

// SPEC-012 §3. The gateway hands the application layer protocol-free facts: no frame types, no
// snake_case, no `timestamp` strings. Phase 4 extends this union with tool activity and metadata.
export type MessagingEvent =
  | { readonly kind: 'session-established'; readonly sessionId: string }
  | {
      readonly kind: 'answered'
      readonly text: string
      readonly messageId: string | null
      readonly conversationId: string | null
      readonly toolCalls: readonly ToolCall[]
      readonly toolResults: readonly ToolResult[]
      readonly citations: readonly KbCitation[]
      readonly truncated: boolean
      readonly usage: TurnUsage | null
      readonly configuredModel: { readonly id: string; readonly name: string; readonly providerId: string | null }
    }
  /** The final usage of an answer that arrived with `final: false`, matched by its message id. */
  | { readonly kind: 'usage-updated'; readonly messageId: string; readonly usage: TurnUsage }
  | { readonly kind: 'failed'; readonly text: string }
  /** A slash command the server refused before starting a turn (`skill_error`). */
  | { readonly kind: 'command-rejected'; readonly text: string }
  /** A turn this tab did not send is running on the conversation it shows; its frames follow. */
  | { readonly kind: 'turn-observed'; readonly text: string; readonly conversationId: string }
  /** ADR-008 / P1: typing moves the unresolved turn into streaming; text application is T-071. */
  | { readonly kind: 'typing'; readonly text: string }
  | {
      readonly kind: 'tool-started'
      readonly id: string
      readonly name: string
      readonly arguments: unknown
    }
  | {
      readonly kind: 'tool-finished'
      readonly id: string
      readonly error: string | null
      readonly durationMs: number | null
    }
  | {
      readonly kind: 'history-loaded'
      readonly conversationId: string
      readonly messages: readonly LoadedHistoryMessage[]
      /** The conversation's running turn is replayed in the frames that follow. */
      readonly live?: boolean
    }

export interface MessagingGateway {
  sendChat(text: string): SendResult
  onEvent(callback: (event: MessagingEvent) => void): Unsubscribe
}

// The slice of `ChatSocketPort` the store consumes. The socket itself is owned by the composition
// root (ADR-004), so the store never connects or closes it.
export interface ConnectionSource {
  readonly state: ConnectionState
  onStateChange(callback: (state: ConnectionState) => void): Unsubscribe
}
