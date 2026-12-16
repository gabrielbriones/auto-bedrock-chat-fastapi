/* eslint-disable max-lines -- every conversation use case goes through this one store (SPEC-011 §4) */
import type { ConversationId } from '@/shared/kernel/branded'
import { CONVERSATION_COPY } from '@/shared/copy/conversation'
import { isOk } from '@/shared/kernel/result'
import type { ConnectionState, Unsubscribe } from '@/shared/ws/socket-client'

import type { ConversationEvent } from '@/domains/conversation/domain/events'
import { isTurnInProgress } from '@/domains/conversation/domain/pending-turn'
import { reconcileRoster } from '@/domains/conversation/domain/reconcile-roster'
import {
  applyReplyActivity,
  leaveFollowed,
  noRunningReplies,
  type ReplyActivity,
  type RunningReplies,
} from '@/domains/conversation/domain/running-replies'
import {
  awaitFirstTurnId,
  beginBulkDelete,
  clearActive,
  clearSelection,
  emptyRoster,
  findConversation,
  selectAll,
  selectionState,
  toggleSelection,
  type ConversationRoster,
} from '@/domains/conversation/domain/roster'
import { PendingTurnWatcher } from '@/domains/conversation/application/pending-turn.watcher'
import {
  askForNewTitle,
  confirmBulkDelete,
  confirmDelete,
} from '@/domains/conversation/application/conversation-prompts'
import {
  reportConversationError,
  reportPartialDelete,
} from '@/domains/conversation/application/conversation-reporting'
import type {
  ConversationSnapshot,
  ConversationStoreOptions,
} from '@/domains/conversation/application/conversation-state'

export type {
  ConversationSnapshot,
  ConversationStoreOptions,
} from '@/domains/conversation/application/conversation-state'

// Frames that removed items; FR-CONV-016 refills the single page they left short.
const REFILLING: readonly ConversationEvent['kind'][] = ['deleted', 'bulk-deleted', 'all-deleted']

// SPEC-011 §4. Owns the roster read model and every conversation use case. All state changes go
// through `reconcileRoster`; nothing here patches the aggregate directly.
export class ConversationStore {
  readonly #options: ConversationStoreOptions
  readonly #listeners = new Set<() => void>()
  readonly #pendingTurn: PendingTurnWatcher
  #roster: ConversationRoster = emptyRoster
  #authenticated = false
  #verified = false
  #persistenceDisabled = false
  #connected: boolean
  #notice: string | null = null
  #requestedId: ConversationId | null | undefined
  #running: RunningReplies = noRunningReplies
  #unknownId: ConversationId | null = null
  #snapshot: ConversationSnapshot
  #subscriptions: readonly Unsubscribe[] = []

  constructor(options: ConversationStoreOptions) {
    this.#options = options
    this.#connected = options.connection.state.status === 'open'
    this.#pendingTurn = new PendingTurnWatcher({
      scheduler: options.scheduler,
      poll: (id) => {
        this.#requestLoad(id)
      },
      onChange: () => {
        this.#emit()
      },
    })
    this.#snapshot = this.#build()

    this.#subscriptions = [
      options.gateway.onEvent((event) => {
        this.#handleEvent(event)
      }),
      options.gateway.onReplyActivity((activity) => {
        this.#applyReplyActivity(activity)
      }),
      options.connection.onStateChange((state) => {
        this.#handleConnectionState(state)
      }),
    ]
  }

  subscribe = (listener: () => void): (() => void) => {
    this.#listeners.add(listener)

    return () => {
      this.#listeners.delete(listener)
    }
  }

  /** Identity-stable between emissions, as `useSyncExternalStore` requires. */
  getSnapshot = (): ConversationSnapshot => this.#snapshot

  // FR-CONV-001: the composition root owns the identity dependency, so `conv` never imports `iam`.
  // `authenticated` keeps the roster on screen; `verified` says this socket has been authenticated,
  // which the server requires before it answers any conversation frame. A principal re-verified
  // after a reconnect is the first without the second (XMGPLAT-11999).
  setAuthenticated(authenticated: boolean, verified: boolean = authenticated): void {
    const wasVisible = this.#visible()
    const wasReady = this.#ready()
    this.#authenticated = authenticated
    this.#verified = authenticated && verified && this.#connected

    if (!this.#visible() && wasVisible) {
      this.#roster = clearActive(this.#roster)
      this.#requestedId = null
      this.#running = noRunningReplies
      this.#pendingTurn.stop()
      this.#emit()
      return
    }

    // P4: the first verification on a socket is what reloads the roster and the open conversation.
    if (this.#ready() && !wasReady) {
      this.#onBecameVisible()
      return
    }

    if (this.#visible() !== wasVisible) {
      this.#emit()
    }
  }

  // FR-CONV-002 / P3: no reply frame is expected — the id arrives later. False when offline.
  startNew(): boolean {
    if (!this.#guard(CONVERSATION_COPY.offline.create)) {
      return false
    }

    this.#options.gateway.create()
    this.#roster = awaitFirstTurnId(this.#roster)
    this.#requestedId = null
    this.#running = leaveFollowed(this.#running, null)
    this.#pendingTurn.stop()
    this.#notice = null
    this.#unknownId = null
    this.#emit()
    return true
  }

  // FR-CONV-003. Opening a different conversation abandons any pending-turn watch on the old one
  // (FR-CONV-009b) before the reply that would otherwise extend it can arrive.
  open(id: ConversationId): void {
    if (!this.#guard(CONVERSATION_COPY.offline.load)) {
      return
    }

    if (this.#roster.activeId !== id) {
      this.#pendingTurn.stop()
    }

    this.#unknownId = null
    this.#requestLoad(id)
  }

  acceptsLoadedConversation(id: ConversationId): boolean {
    return this.#requestedId === undefined || this.#requestedId === id
  }

  // FR-CONV-009c: resumes from zero, because the user asked rather than because a frame arrived.
  retryPendingTurn(): void {
    if (this.#guard(CONVERSATION_COPY.offline.load)) {
      this.#pendingTurn.retry()
    }
  }

  /** FR-MSG-008: leaves the recovery state without loading anything. */
  dismissUnknownId(): void {
    this.#unknownId = null
    this.#emit()
  }

  refresh(): void {
    if (!this.#guard(CONVERSATION_COPY.offline.refresh)) {
      return
    }

    this.#options.gateway.requestRoster()
  }

  // FR-CONV-004 / FIX-15: the shared prompt, never `window.prompt`. Cancelling resolves null and
  // makes no request; the dialog itself refuses to submit a blank title.
  async rename(id: ConversationId): Promise<void> {
    const conversation = findConversation(this.#roster, id)

    if (conversation === undefined) {
      return
    }

    const title = await askForNewTitle(this.#options.confirmations, conversation.title)

    if (title === null) {
      return
    }

    if (title === 'empty') {
      this.#options.notifications.error(CONVERSATION_COPY.rename.empty)
      return
    }

    if (this.#guard(CONVERSATION_COPY.offline.rename)) {
      this.#options.gateway.rename(id, title)
    }
  }

  // FR-CONV-005 / FIX-15: the confirmation names the conversation, never `window.confirm`.
  async remove(id: ConversationId): Promise<void> {
    const conversation = findConversation(this.#roster, id)

    if (conversation === undefined) {
      return
    }

    const confirmed = await confirmDelete(this.#options.confirmations, conversation.title)

    if (confirmed && this.#guard(CONVERSATION_COPY.offline.delete)) {
      this.#options.gateway.remove(id)
    }
  }

  // FR-CONV-006: the guard is checked before the confirmation is even offered, so a second
  // activation cannot queue behind the first and send a duplicate frame when both resolve.
  async removeSelected(): Promise<void> {
    const ids = [...this.#roster.selection]

    if (ids.length === 0) {
      return
    }

    if (this.#roster.pendingBulkDelete !== null) {
      this.#options.notifications.warning(CONVERSATION_COPY.bulk.inFlight)
      return
    }

    if (await confirmBulkDelete(this.#options.confirmations, ids.length)) {
      this.#startBulkDelete(ids)
    }
  }

  toggleSelected(id: ConversationId): void {
    this.#roster = toggleSelection(this.#roster, id)
    this.#emit()
  }

  // FR-CONV-006: the select-all control drives both directions from one indeterminate checkbox.
  toggleSelectAll(): void {
    this.#roster =
      selectionState(this.#roster) === 'all' ? clearSelection(this.#roster) : selectAll(this.#roster)
    this.#emit()
  }

  clearSelected(): void {
    this.#roster = clearSelection(this.#roster)
    this.#emit()
  }

  dispose(): void {
    for (const unsubscribe of this.#subscriptions) {
      unsubscribe()
    }

    this.#pendingTurn.dispose()
    this.#subscriptions = []
    this.#listeners.clear()
  }

  #startBulkDelete(ids: readonly ConversationId[]): void {
    if (!this.#guard(CONVERSATION_COPY.offline.delete)) {
      return
    }

    const guarded = beginBulkDelete(this.#roster, ids)

    if (!isOk(guarded)) {
      this.#options.notifications.warning(CONVERSATION_COPY.bulk.inFlight)
      return
    }

    this.#roster = guarded.value
    this.#options.gateway.removeMany(ids)
    this.#emit()
  }

  #handleEvent(event: ConversationEvent): void {
    if (event.kind === 'loaded' && !this.acceptsLoadedConversation(event.id)) {
      return
    }

    if (event.kind === 'created' && this.#roster.awaitingIdForFirstTurn) {
      this.#requestedId = event.id
    }

    if (event.kind === 'error') {
      this.#applyError(event)
    }

    // Another tab's bulk delete says nothing about the ids this tab asked to delete.
    if (event.kind === 'bulk-deleted' && event.fromOtherTab !== true) {
      reportPartialDelete(
        this.#roster.pendingBulkDelete,
        event.deletedIds,
        this.#options.notifications,
        this.#options.logger,
      )
    }

    // FR-CONV-009 / P8: whether the server is still working is decided on every load — including
    // the ones this watch itself issued. A turn the server streams to this tab needs no polling.
    if (event.kind === 'loaded') {
      this.#unknownId = null
      this.#running = leaveFollowed(this.#running, event.id)
      // A reload once the answer is checkpointed is sent no `ai_response`: the load says it ended.
      if (event.inProgress === false) {
        this.#running = applyReplyActivity(this.#running, { kind: 'ended', id: event.id })
      }
      this.#pendingTurn.observe(
        event.id,
        event.live !== true && isTurnInProgress(event.inProgress, event.messages),
      )
    }

    const removesOpen = this.#removesOpenConversation(event)
    const serverStillOnShown = this.#leavesServerOnShownConversation(event)
    this.#roster = reconcileRoster(this.#roster, event, this.#options.clock.now())

    // The server has detached this tab from it, like a new chat, and nothing more comes for it: a
    // turn this tab was following must not keep the composer waiting for an answer.
    if (removesOpen) {
      this.#roster = awaitFirstTurnId(this.#roster)
      this.#requestedId = null
      // Only then is there anything left to detach. In every other case the server detached this
      // tab before it sent the notice, and a detach sent now could land after a chat sent since has
      // created its conversation, leaving the server and this tab on different ones.
      if (this.#ready() && serverStillOnShown) {
        this.#options.gateway.create()
      }
    }

    // FR-CONV-016: refetch rather than trusting the in-place mutation, so the list and its total
    // come from the server (FIX-16).
    if (REFILLING.includes(event.kind) && this.#visible() && this.#connected) {
      this.#options.gateway.requestRoster()
    }

    if (this.#roster.activeId === null) {
      this.#pendingTurn.stop()
    }

    this.#emit()
  }

  // XMGPLAT-12310: a reply keeps running in its conversation while the user is in another one.
  #applyReplyActivity(activity: ReplyActivity): void {
    const running = applyReplyActivity(this.#running, activity)

    if (running !== this.#running) {
      this.#running = running
      this.#emit()
    }
  }

  #removesOpenConversation(event: ConversationEvent): boolean {
    // An open still awaiting its reply decides what is open: the server switches this tab to it.
    const openId = this.#requestedId === undefined ? this.#roster.activeId : this.#requestedId

    switch (event.kind) {
      case 'deleted':
        return openId !== null && event.id === openId
      case 'bulk-deleted':
        return openId !== null && event.deletedIds.includes(openId)
      case 'all-deleted':
        return (
          this.#roster.activeId !== null ||
          (this.#requestedId ?? null) !== null ||
          this.#roster.awaitingIdForFirstTurn
        )
      default:
        return false
    }
  }

  // A deleted open that had not loaded yet: the server never switched to it, so it is still on the
  // conversation shown before, unless that one was deleted with it.
  #leavesServerOnShownConversation(event: ConversationEvent): boolean {
    const requested = this.#requestedId ?? null
    const shown = this.#roster.activeId

    if (requested === null || shown === null || requested === shown) {
      return false
    }

    switch (event.kind) {
      case 'deleted':
        return event.id !== shown
      case 'bulk-deleted':
        return !event.deletedIds.includes(shown)
      default:
        return false
    }
  }

  #applyError(event: Extract<ConversationEvent, { kind: 'error' }>): void {
    // FR-MSG-008 / T-096: an id the server has never heard of has a recovery state of its own, not
    // an error boundary and not a blank transcript.
    if (event.code === 'conversation_not_found') {
      this.#unknownId = event.id
      this.#pendingTurn.stop()
    }

    const outcome = reportConversationError(event, this.#options.notifications, this.#options.logger)
    this.#notice = outcome.notice
    this.#persistenceDisabled = this.#persistenceDisabled || outcome.disablePersistence

    if (outcome.refresh) {
      this.#refreshIfVisible()
    }
  }

  // FR-CONV-012 / P2 / P4: the server session is stateless across sockets, so a reconnect re-asks
  // for everything rather than assuming the roster it already rendered is still current.
  #handleConnectionState(state: ConnectionState): void {
    const connected = state.status === 'open'
    const reconnected = connected && !this.#connected
    this.#connected = connected

    // FR-CONV-009b: a closed socket cannot answer a poll, so the watch stops rather than burning
    // its remaining attempts against nothing. FR-IAM-010: authentication is per socket, so the
    // next one is not verified until the composition root says so again.
    if (!connected) {
      this.#pendingTurn.stop()
      this.#verified = false
      // The server lets the replies finish but sends nothing more of them to a new socket.
      this.#running = noRunningReplies
    }

    if (reconnected) {
      this.#refreshIfVisible()
    }

    this.#emit()
  }

  #onBecameVisible(): void {
    this.#refreshIfVisible()
    this.#emit()
  }

  #refreshIfVisible(): void {
    if (!this.#ready()) {
      return
    }

    this.#options.gateway.requestRoster()

    // P4: an active conversation has to be reloaded explicitly — the new socket has no memory of it.
    if (this.#roster.activeId !== null) {
      this.#requestLoad(this.#roster.activeId)
    }
  }

  #requestLoad(id: ConversationId): void {
    this.#requestedId = id
    this.#options.gateway.load(id)
  }

  // FR-CONV-001.
  #visible(): boolean {
    return this.#options.persistenceEnabled && this.#authenticated && !this.#persistenceDisabled
  }

  // Whether a conversation request sent now would be answered rather than rejected as anonymous.
  #ready(): boolean {
    return this.#visible() && this.#verified && this.#connected
  }

  // FR-CONV-017 / ADR-012: no optimistic mutation while the socket is closed, and the user is told
  // which mutation did not happen rather than being left to notice nothing changed.
  #guard(offlineMessage: string): boolean {
    if (this.#connected) {
      return true
    }

    this.#options.notifications.error(offlineMessage)
    return false
  }

  #build(): ConversationSnapshot {
    return {
      visible: this.#visible(),
      items: this.#roster.items,
      activeId: this.#roster.activeId,
      selection: this.#roster.selection,
      selectionState: selectionState(this.#roster),
      bulkDeleteInFlight: this.#roster.pendingBulkDelete !== null,
      connected: this.#connected,
      notice: this.#notice,
      pendingTurn: this.#pendingTurn.watch,
      unknownId: this.#unknownId,
      awaitingId: this.#roster.awaitingIdForFirstTurn,
      running: new Set(this.#running.keys()),
    }
  }

  #emit(): void {
    this.#snapshot = this.#build()

    for (const listener of this.#listeners) {
      listener()
    }
  }
}
