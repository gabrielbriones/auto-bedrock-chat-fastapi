import type { ConversationId } from '@/shared/kernel/branded'

// XMGPLAT-12310. What a reply frame says about the reply running in its conversation.
export type ReplyActivity =
  /** Progress of a reply: this tab's own, unless a `turn_started` said this tab follows it. */
  | { readonly kind: 'progress'; readonly id: ConversationId }
  /** `turn_started`: another tab's reply, or this tab's own replayed on a reload. */
  | { readonly kind: 'followed'; readonly id: ConversationId }
  | { readonly kind: 'ended'; readonly id: ConversationId }

// A tab is sent every frame of its own replies wherever it is, but those of a reply it follows only
// while it shows that conversation.
export type RunningReplies = ReadonlyMap<ConversationId, 'own' | 'followed'>

export const noRunningReplies: RunningReplies = new Map()

// Returns `running` itself when nothing changed, so the store can skip an emission.
export const applyReplyActivity = (running: RunningReplies, activity: ReplyActivity): RunningReplies => {
  const current = running.get(activity.id)

  if (activity.kind === 'ended') {
    if (current === undefined) {
      return running
    }
    const next = new Map(running)
    next.delete(activity.id)
    return next
  }

  // A replay of this tab's own reply keeps it its own.
  const origin = current ?? (activity.kind === 'followed' ? 'followed' : 'own')
  return origin === current ? running : new Map(running).set(activity.id, origin)
}

/** Once the tab no longer shows a followed reply's conversation its end never arrives, so it is dropped. */
export const leaveFollowed = (running: RunningReplies, shown: ConversationId | null): RunningReplies => {
  const kept = [...running].filter(([id, origin]) => origin === 'own' || id === shown)
  return kept.length === running.size ? running : new Map(kept)
}
