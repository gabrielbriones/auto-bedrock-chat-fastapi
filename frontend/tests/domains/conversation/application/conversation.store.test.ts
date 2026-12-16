import { describe, expect, it } from '@jest/globals'

import { CONVERSATION_COPY } from '@/shared/copy/conversation'

import { createHarness, openState, closedState } from './conversation.store.fixture'
import { aConversation, anEvent, id } from '../domain/conversation.fixture'

type Store = ReturnType<typeof createHarness>['store']

describe('ConversationStore visibility', () => {
  // FR-CONV-001.
  it('stays hidden while persistence is disabled by the server config', () => {
    const { store } = createHarness({ persistenceEnabled: false })

    expect(store.getSnapshot().visible).toBe(false)
  })

  it('stays hidden until a principal is authenticated', () => {
    const { store, gateway } = createHarness({ authenticated: false })

    expect(store.getSnapshot().visible).toBe(false)
    expect(gateway.methods()).not.toContain('requestRoster')
  })

  it('requests the roster on becoming visible', () => {
    const { store, gateway } = createHarness({ authenticated: false })

    store.setAuthenticated(true)

    expect(gateway.methods()).toEqual(['requestRoster'])
    expect(store.getSnapshot().visible).toBe(true)
  })

  it('clears the active conversation on becoming hidden', () => {
    const { store, gateway } = createHarness()
    gateway.emit(anEvent.loaded('a'))

    store.setAuthenticated(false)

    expect(store.getSnapshot().activeId).toBeNull()
  })

  // FR-CONV-012 / P2 / P4 / FR-IAM-010: the new socket has to be authenticated before the server
  // answers anything, so the reload waits for that rather than for the socket to open.
  it('re-requests the roster and reloads the active conversation once a reconnect is verified', () => {
    const { store, gateway, connection } = createHarness()
    gateway.emit(anEvent.loaded('a'))
    connection.set(closedState)
    gateway.calls.length = 0

    connection.set(openState)
    store.setAuthenticated(true, false)

    expect(gateway.calls).toEqual([])
    expect(store.getSnapshot().visible).toBe(true)
    expect(store.getSnapshot().activeId).toBe(id('a'))

    store.setAuthenticated(true, true)

    expect(gateway.calls).toEqual([
      ['requestRoster', undefined],
      ['load', id('a')],
    ])
  })

  // XMGPLAT-11999: an unchanged "authenticated" never reached the store after a reconnect, so the
  // conversation was never reloaded and the next chat silently started a new one.
  it('does not trust a verification from before the socket dropped', () => {
    const { store, gateway, connection } = createHarness()
    gateway.emit(anEvent.loaded('a'))
    connection.set(closedState)
    connection.set(openState)
    gateway.calls.length = 0

    expect(gateway.calls).toEqual([])

    store.setAuthenticated(true, true)

    expect(gateway.calls).toEqual([
      ['requestRoster', undefined],
      ['load', id('a')],
    ])
  })
})

describe('ConversationStore mutations', () => {
  it('ignores a late load response after another conversation was requested or a new one is started', () => {
    const { store, gateway } = createHarness()
    gateway.emit(anEvent.listed([aConversation('a'), aConversation('b', 5)]))
    store.open(id('a'))
    store.open(id('b'))

    gateway.emit(anEvent.loaded('b'))
    gateway.emit(anEvent.loaded('a'))

    expect(store.getSnapshot().activeId).toBe(id('b'))

    store.startNew()
    gateway.emit(anEvent.loaded('b'))

    expect(store.getSnapshot().activeId).toBeNull()
  })

  // FR-CONV-002 / P3.
  it('starts a new conversation and waits for the id the first turn will produce', () => {
    const { store, gateway } = createHarness()

    store.startNew()

    expect(gateway.methods()).toEqual(['create'])
    expect(store.getSnapshot().activeId).toBeNull()
  })

  // FR-CONV-004 / FIX-15: the shared prompt is asked, pre-filled, and the frame carries the trim.
  it('renames through the confirmation port', async () => {
    const { store, gateway, confirmations } = createHarness({ answers: ['  Job 42  '] })
    gateway.emit(anEvent.listed([aConversation('a', 0, 'Old')]))

    await store.rename(id('a'))

    expect(confirmations.asked[0]).toMatchObject({ initialValue: 'Old' })
    expect(gateway.calls.at(-1)).toEqual(['rename', id('a'), 'Job 42'])
  })

  it.each<[string, boolean | null, (store: Store) => Promise<void>]>([
    ['rename', null, (store) => store.rename(id('a'))],
    ['remove', false, (store) => store.remove(id('a'))],
    ['removeMany', false, (store) => {
      store.toggleSelectAll()
      return store.removeSelected()
    }],
  ])('makes no %s request when the confirmation is declined', async (method, answer, act) => {
    const { store, gateway, confirmations } = createHarness({ answers: [answer] })
    gateway.emit(anEvent.listed([aConversation('a')]))

    await act(store)

    expect(confirmations.asked).toHaveLength(1)
    expect(gateway.methods()).not.toContain(method)
  })

  it.each(['', '   '])('rejects a blank rename %j with a field error and makes no request', async (answer) => {
    const { store, gateway, notifications } = createHarness({ answers: [answer] })
    gateway.emit(anEvent.listed([aConversation('a')]))

    await store.rename(id('a'))

    expect(notifications.messages()).toEqual([CONVERSATION_COPY.rename.empty])
    expect(gateway.methods()).not.toContain('rename')
  })

  // FR-CONV-005: the confirmation names the conversation, and the fallback title is used untitled.
  it('names the conversation in the delete confirmation', async () => {
    const { store, gateway, confirmations } = createHarness({ answers: [true] })
    gateway.emit(anEvent.listed([aConversation('a')]))

    await store.remove(id('a'))

    expect(confirmations.asked[0]).toMatchObject({
      message: CONVERSATION_COPY.delete.message(CONVERSATION_COPY.untitled),
      tone: 'destructive',
    })
    expect(gateway.calls.at(-1)).toEqual(['remove', id('a')])
  })

  // FR-CONV-016 / FIX-16: the list and its total come from the server, not an in-place mutation.
  it('refetches the roster after a deletion', () => {
    const { gateway } = createHarness()
    gateway.emit(anEvent.listed([aConversation('a'), aConversation('b', 5)]))
    gateway.calls.length = 0

    gateway.emit(anEvent.deleted('a'))

    expect(gateway.methods()).toEqual(['requestRoster'])
  })

  // The server detaches every tab from a deleted conversation, so the open one turns into a new
  // chat and stops accepting its frames, whichever tab deleted it.
  it.each([
    ['one', anEvent.deleted('a')],
    ['bulk', anEvent.bulkDeleted(['a'], true)],
    ['all', anEvent.allDeleted(2)],
  ])('turns the open conversation into a new chat when %s delete removes it', (_kind, event) => {
    const { store, gateway } = createHarness()
    gateway.emit(anEvent.listed([aConversation('a'), aConversation('b', 5)]))
    store.open(id('a'))
    gateway.emit(anEvent.loaded('a'))

    gateway.emit(event)

    expect(store.getSnapshot()).toMatchObject({ activeId: null, awaitingId: true })
    expect(store.acceptsLoadedConversation(id('a'))).toBe(false)
  })

  it('leaves the open conversation alone when another one is deleted', () => {
    const { store, gateway } = createHarness()
    gateway.emit(anEvent.listed([aConversation('a'), aConversation('b', 5)]))
    store.open(id('a'))
    gateway.emit(anEvent.loaded('a'))

    gateway.emit(anEvent.deleted('b'))
    gateway.emit(anEvent.bulkDeleted(['b'], false))

    expect(store.getSnapshot()).toMatchObject({ activeId: id('a'), awaitingId: false })
    expect(store.acceptsLoadedConversation(id('a'))).toBe(true)
  })

  // The server switches this tab to the one it asked for, even when the one on screen is deleted first.
  it.each([
    ['one', anEvent.deleted('a')],
    ['bulk', anEvent.bulkDeleted(['a'], true)],
  ])('keeps an outstanding open when %s delete removes the conversation on screen', (_kind, event) => {
    const { store, gateway } = createHarness()
    gateway.emit(anEvent.listed([aConversation('a'), aConversation('b', 5)]))
    store.open(id('a'))
    gateway.emit(anEvent.loaded('a'))
    store.open(id('b'))

    gateway.emit(event)

    expect(store.getSnapshot().awaitingId).toBe(false)
    expect(store.acceptsLoadedConversation(id('b'))).toBe(true)
    gateway.emit(anEvent.loaded('b'))
    expect(store.getSnapshot().activeId).toBe(id('b'))
  })

  it('drops an outstanding open when a delete removes the conversation it asked for', () => {
    const { store, gateway } = createHarness()
    gateway.emit(anEvent.listed([aConversation('a'), aConversation('b', 5)]))
    store.open(id('a'))
    gateway.emit(anEvent.loaded('a'))
    store.open(id('b'))

    gateway.emit(anEvent.bulkDeleted(['b'], false))

    expect(store.getSnapshot()).toMatchObject({ activeId: null, awaitingId: true })
    expect(store.acceptsLoadedConversation(id('b'))).toBe(false)
    // The server never switched to b, so it is told to leave a as well.
    expect(gateway.methods()).toContain('create')
  })

  // XMGPLAT-12228: the chat in flight may create its conversation before a detach would arrive.
  it('adopts the next conversation id after another tab deletes everything during a new chat', () => {
    const { store, gateway } = createHarness()
    gateway.emit(anEvent.listed([aConversation('a')]))
    store.startNew()
    gateway.calls.length = 0

    gateway.emit(anEvent.allDeleted(1))

    expect(gateway.methods()).not.toContain('create')
    expect(store.getSnapshot().awaitingId).toBe(true)
    gateway.emit(anEvent.created('c'))
    expect(store.acceptsLoadedConversation(id('c'))).toBe(true)
  })

  it('goes back to a new chat when everything is deleted after the new chat got its id', () => {
    const { store, gateway } = createHarness()
    gateway.emit(anEvent.listed([aConversation('a')]))
    store.startNew()
    gateway.emit(anEvent.created('c'))
    gateway.calls.length = 0

    gateway.emit(anEvent.allDeleted(1))

    expect(gateway.methods()).not.toContain('create')
    expect(store.getSnapshot().awaitingId).toBe(true)
    expect(store.acceptsLoadedConversation(id('c'))).toBe(false)
  })

  // The server detached this tab before it sent the notice. A chat sent in between has already
  // created a replacement there, and a detach sent on the notice would silently clear it.
  it.each([
    ['one', anEvent.deleted('a')],
    ['bulk', anEvent.bulkDeleted(['a'], true)],
    ['all', anEvent.allDeleted(1)],
  ])('sends no detach of its own when %s delete removes the conversation it has open', (_kind, event) => {
    const { store, gateway } = createHarness()
    gateway.emit(anEvent.listed([aConversation('a')]))
    store.open(id('a'))
    gateway.emit(anEvent.loaded('a'))
    gateway.calls.length = 0

    gateway.emit(event)

    expect(gateway.methods()).not.toContain('create')
    expect(store.getSnapshot()).toMatchObject({ activeId: null, awaitingId: true })
    gateway.emit(anEvent.created('c'))
    expect(store.getSnapshot().activeId).toBe(id('c'))
    expect(store.acceptsLoadedConversation(id('c'))).toBe(true)
  })

  it('sends no detach when the shown conversation is deleted together with an outstanding open', () => {
    const { store, gateway } = createHarness()
    gateway.emit(anEvent.listed([aConversation('a'), aConversation('b', 5)]))
    store.open(id('a'))
    gateway.emit(anEvent.loaded('a'))
    store.open(id('b'))
    gateway.calls.length = 0

    gateway.emit(anEvent.bulkDeleted(['a', 'b'], true))

    expect(gateway.methods()).not.toContain('create')
    expect(store.getSnapshot()).toMatchObject({ activeId: null, awaitingId: true })
  })
})

describe('ConversationStore bulk delete', () => {
  const seed = (harness: ReturnType<typeof createHarness>) => {
    harness.gateway.emit(
      anEvent.listed([aConversation('a', 0), aConversation('b', 5), aConversation('c', 9)]),
    )
    harness.store.toggleSelectAll()
    harness.gateway.calls.length = 0
  }

  // FR-CONV-006.
  it('confirms with the selection count before deleting', async () => {
    const harness = createHarness({ answers: [true] })
    seed(harness)

    await harness.store.removeSelected()

    expect(harness.confirmations.asked[0]).toMatchObject({
      title: CONVERSATION_COPY.bulk.title(3),
    })
    expect(harness.gateway.calls).toEqual([['removeMany', [id('c'), id('b'), id('a')]]])
  })

  // FR-CONV-006 / I3.
  it('refuses a second bulk delete while one is in flight', async () => {
    const harness = createHarness({ answers: [true] })
    seed(harness)
    await harness.store.removeSelected()

    await harness.store.removeSelected()

    expect(harness.gateway.methods()).toEqual(['removeMany'])
    expect(harness.notifications.messages()).toEqual([CONVERSATION_COPY.bulk.inFlight])
  })

  // P5 / FR-CONV-006a: a partly-failed batch is reported, not shown as a success.
  it('reports exactly how many ids the server did not delete, and refetches', async () => {
    const harness = createHarness({ answers: [true] })
    seed(harness)
    await harness.store.removeSelected()
    harness.gateway.calls.length = 0

    harness.gateway.emit(anEvent.bulkDeleted(['a']))

    expect(harness.notifications.messages()).toEqual([CONVERSATION_COPY.bulk.partial(2)])
    expect(harness.gateway.methods()).toEqual(['requestRoster'])
    expect(harness.store.getSnapshot().selection.size).toBe(0)
    expect(harness.store.getSnapshot().bulkDeleteInFlight).toBe(false)
  })

  // XMGPLAT-12228: two tabs bulk deleting at once must not settle each other's request.
  it('neither reports nor settles its own bulk delete on another tab\'s', async () => {
    const harness = createHarness({ answers: [true] })
    seed(harness)
    await harness.store.removeSelected()

    harness.gateway.emit(anEvent.bulkDeletedElsewhere(['c']))

    expect(harness.notifications.messages()).toEqual([])
    expect(harness.store.getSnapshot().bulkDeleteInFlight).toBe(true)

    harness.gateway.emit(anEvent.bulkDeleted(['a', 'b']))

    expect(harness.notifications.messages()).toEqual([CONVERSATION_COPY.bulk.partial(1)])
    expect(harness.store.getSnapshot().bulkDeleteInFlight).toBe(false)
  })

  it('says nothing when every requested id was deleted', async () => {
    const harness = createHarness({ answers: [true] })
    seed(harness)
    await harness.store.removeSelected()

    harness.gateway.emit(anEvent.bulkDeleted(['a', 'b', 'c']))

    expect(harness.notifications.messages()).toEqual([])
  })
})

describe('ConversationStore offline and error handling', () => {
  // FR-CONV-017 / ADR-012.
  it.each([
    ['startNew', CONVERSATION_COPY.offline.create],
    ['open', CONVERSATION_COPY.offline.load],
    ['refresh', CONVERSATION_COPY.offline.refresh],
  ] as const)('refuses %s while the socket is closed, with a stated reason', (method, message) => {
    const { store, gateway, notifications } = createHarness({ connected: false })

    if (method === 'open') {
      store.open(id('a'))
    } else {
      store[method]()
    }

    expect(gateway.calls).toEqual([])
    expect(notifications.messages()).toEqual([message])
  })

  it('refuses a confirmed delete while the socket is closed, without mutating the roster', async () => {
    const { store, gateway, notifications } = createHarness({
      connected: false,
      answers: [true],
    })
    gateway.emit(anEvent.listed([aConversation('a')]))

    await store.remove(id('a'))

    expect(gateway.methods()).not.toContain('remove')
    expect(notifications.messages()).toEqual([CONVERSATION_COPY.offline.delete])
    expect(store.getSnapshot().items).toHaveLength(1)
  })

  // FR-CONV-019.
  it('shows an unavailable-history error in place rather than as a toast', () => {
    const { store, gateway, notifications } = createHarness()

    gateway.emit(anEvent.error('conversation_history_unavailable', 'History is down'))

    expect(store.getSnapshot().notice).toBe(CONVERSATION_COPY.errors.transient('History is down'))
    expect(notifications.messages()).toEqual([])
  })

  it('toasts and refreshes when the server has never heard of the conversation', () => {
    const { gateway, notifications } = createHarness()
    gateway.calls.length = 0

    gateway.emit(anEvent.error('conversation_not_found'))

    expect(notifications.messages()).toEqual([CONVERSATION_COPY.errors.notFound])
    expect(gateway.methods()).toContain('requestRoster')
  })

  it('hides the sidebar for the session when persistence is switched off server-side', () => {
    const { store, gateway } = createHarness()

    gateway.emit(anEvent.error('conversation_persistence_disabled'))

    expect(store.getSnapshot().visible).toBe(false)
  })

  it('falls back to the frame message for a code it does not know', () => {
    const { gateway, notifications } = createHarness()

    gateway.emit(anEvent.error('something_new', 'Something new went wrong'))

    expect(notifications.messages()).toEqual(['Something new went wrong'])
  })
})

// XMGPLAT-12310: a reply keeps running in its conversation while the user is in another one.
describe('ConversationStore running replies', () => {
  const running = (store: Store) => [...store.getSnapshot().running]

  it('shows a reply of this tab running until its conversation reports it ended', () => {
    const { store, gateway } = createHarness()

    gateway.emitReply({ kind: 'progress', id: id('a') })
    gateway.emit(anEvent.loaded('b'))
    gateway.emitReply({ kind: 'progress', id: id('b') })

    expect(running(store)).toEqual([id('a'), id('b')])

    gateway.emitReply({ kind: 'ended', id: id('a') })

    expect(running(store)).toEqual([id('b')])
  })

  it('drops a followed reply once the tab leaves its conversation, whose frames then stop', () => {
    const { store, gateway } = createHarness()

    gateway.emit(anEvent.loaded('a'))
    gateway.emitReply({ kind: 'followed', id: id('a') })
    gateway.emitReply({ kind: 'progress', id: id('a') })
    gateway.emitReply({ kind: 'progress', id: id('mine') })

    gateway.emit(anEvent.loaded('b'))

    expect(running(store)).toEqual([id('mine')])
  })

  it("keeps this tab's own reply when it comes back to it and the reply is replayed", () => {
    const { store, gateway } = createHarness()

    gateway.emitReply({ kind: 'progress', id: id('a') })
    gateway.emit(anEvent.loaded('a'))
    gateway.emitReply({ kind: 'followed', id: id('a') })
    store.startNew()

    expect(running(store)).toEqual([id('a')])
  })

  it('ends a reply of this tab when reloading its conversation reports nothing running', () => {
    const { store, gateway } = createHarness()

    gateway.emitReply({ kind: 'progress', id: id('a') })
    gateway.emitReply({ kind: 'progress', id: id('b') })
    gateway.emit(anEvent.loaded('a', ['user', 'assistant'], false))
    gateway.emit(anEvent.loaded('b', ['user'], null))

    expect(running(store)).toEqual([id('b')])
  })

  it('forgets every running reply when the socket closes', () => {
    const { store, gateway, connection } = createHarness()

    gateway.emitReply({ kind: 'progress', id: id('a') })
    connection.set(closedState)

    expect(running(store)).toEqual([])
  })

  it('does not emit for activity that changes nothing', () => {
    const { store, gateway } = createHarness()
    gateway.emitReply({ kind: 'progress', id: id('a') })
    const before = store.getSnapshot()

    gateway.emitReply({ kind: 'progress', id: id('a') })
    gateway.emitReply({ kind: 'ended', id: id('b') })

    expect(store.getSnapshot()).toBe(before)
  })
})
