import { describe, expect, it, jest } from '@jest/globals'

import { conversationId } from '@/shared/kernel/branded'
import { ServerFrameSchema, type ServerFrame, type ServerFrameSubscriber } from '@/shared/ws/message-bus'

import type { ConversationEvent } from '@/domains/conversation/domain/events'
import type { ReplyActivity } from '@/domains/conversation/domain/running-replies'
import { WsConversationGateway } from '@/domains/conversation/infrastructure/ws-conversation.gateway'

import { loadWsFixtures } from '../../../msw/fixtures/ws/load'

// CT-1: the recorded wire fixtures, not hand-written objects, are what the mapping is proved against.
const recorded: Record<string, unknown> = loadWsFixtures(/^conversation_/)

const frameTypeOf = (path: string): string => path.replace(/^.*\/([^/]+)\.json$/, '$1')

const parse = (fixture: unknown): ServerFrame => {
  const parsed = ServerFrameSchema.safeParse(fixture)

  if (!parsed.success) {
    throw new Error(`fixture does not match the server-frame schema: ${parsed.error.message}`)
  }

  return parsed.data
}

const createHarness = () => {
  const send = jest.fn<(frame: string) => 'sent' | 'dropped-closed'>(() => 'sent')
  let subscriber: ServerFrameSubscriber | undefined
  const subscribe = jest.fn((next: ServerFrameSubscriber) => {
    subscriber = next
    return () => {
      subscriber = undefined
    }
  })
  const gateway = new WsConversationGateway({ send }, { subscribe })
  const events: ConversationEvent[] = []
  gateway.onEvent((event) => events.push(event))

  return {
    events,
    gateway,
    sent: () => send.mock.calls.map((call) => JSON.parse(call[0]) as Record<string, unknown>),
    send,
    emit(frame: ServerFrame) {
      subscriber?.(frame)
    },
  }
}

describe('WsConversationGateway frame mapping', () => {
  it.each(Object.entries(recorded).map(([path, fixture]) => [frameTypeOf(path), fixture] as const))(
    'maps the recorded %s frame',
    (_type, fixture) => {
      const harness = createHarness()

      harness.emit(parse(fixture))

      expect(harness.events).toHaveLength(1)
      expect(harness.events[0]?.kind).toBeTypeOf('string')
    },
  )

  // P8 / FR-CONV-009: only what the pending-turn rule reads crosses the context boundary.
  it('reduces a loaded message to its role and tool-call count', () => {
    const harness = createHarness()

    harness.emit({
      type: 'conversation_loaded',
      timestamp: '2026-08-25T12:00:00Z',
      conversation_id: 'c-1',
      conversation: {},
      messages: [
        {
          message_id: 'm-1',
          role: 'assistant',
          content: 'working',
          timestamp: '2026-08-25T12:00:00Z',
          tool_calls: [{}, {}],
          tool_results: [],
          metadata: {},
        },
      ],
    })

    expect(harness.events[0]).toEqual({
      kind: 'loaded',
      id: conversationId('c-1'),
      messages: [{ role: 'assistant', toolCallCount: 2 }],
      inProgress: null,
      live: false,
    })
  })

  it.each([true, false])('carries the server in_progress=%s flag onto the loaded event', (inProgress) => {
    const harness = createHarness()

    harness.emit({
      type: 'conversation_loaded',
      timestamp: '2026-08-25T12:00:00Z',
      conversation_id: 'c-1',
      conversation: {},
      messages: [],
      in_progress: inProgress,
    })

    expect(harness.events[0]).toMatchObject({ kind: 'loaded', inProgress })
  })

  it('maps a conversation_updated frame to an updated summary, normalising an empty title', () => {
    const harness = createHarness()

    harness.emit({
      type: 'conversation_updated',
      timestamp: '2026-08-25T12:00:00Z',
      conversation: { id: 'c-9', title: '', updated_at: '2026-08-25T12:05:00Z', message_count: 2 },
    })

    expect(harness.events[0]).toMatchObject({
      kind: 'updated',
      conversation: { id: conversationId('c-9'), title: null, messageCount: 2 },
    })
  })

  it.each([
    [true, true],
    [undefined, false],
  ])('carries from_other_connection=%s as %s onto the bulk-deleted event', (fromOther, expected) => {
    const harness = createHarness()

    harness.emit({
      type: 'conversation_bulk_deleted',
      timestamp: '2026-08-25T12:00:00Z',
      deleted_ids: ['c-1'],
      active_conversation_deleted: false,
      ...(fromOther === undefined ? {} : { from_other_connection: fromOther }),
    })

    expect(harness.events[0]).toMatchObject({ kind: 'bulk-deleted', fromOtherTab: expected })
  })

  it.each([
    [true, true],
    [undefined, false],
  ])('carries live=%s as %s onto the loaded event', (live, expected) => {
    const harness = createHarness()

    harness.emit({
      type: 'conversation_loaded',
      timestamp: '2026-08-25T12:00:00Z',
      conversation_id: 'c-1',
      conversation: {},
      messages: [],
      in_progress: true,
      ...(live === undefined ? {} : { live }),
    })

    expect(harness.events[0]).toMatchObject({ kind: 'loaded', live: expected })
  })

  it.each(['  ', null])('normalises a %j server title to null so FR-CONV-014 can supply the fallback', (title) => {
    const harness = createHarness()

    harness.emit({
      type: 'conversation_list',
      timestamp: '2026-08-25T12:00:00Z',
      conversations: [{ id: 'c-1', title, updated_at: '2026-08-25T12:00:00Z', message_count: 0 }],
    })

    expect(harness.events[0]).toMatchObject({ kind: 'listed', items: [{ title: null }] })
  })

  // XMGPLAT-11970: a conversation with no title yet arrives with `title: null` (not an empty
  // string) — a brand-new, not-yet-auto-titled thread. Reconciling one of these alongside an
  // already-titled thread in the same list is the exact shape that reproduced the bug.
  it('reconciles a conversation list containing an untitled (null title) conversation', () => {
    const harness = createHarness()

    harness.emit({
      type: 'conversation_list',
      timestamp: '2026-10-08T12:00:00Z',
      conversations: [
        { id: 'c-new', title: null, updated_at: '2026-10-08T12:00:00Z', message_count: 1 },
        { id: 'c-old', title: 'Existing titled conversation', updated_at: '2026-10-07T12:00:00Z', message_count: 4 },
      ],
    })

    expect(harness.events[0]).toMatchObject({
      kind: 'listed',
      items: [{ title: null }, { title: 'Existing titled conversation' }],
    })
  })

  // An unparseable timestamp must not sort the thread to an arbitrary place in the list.
  it('floors an unparseable updated_at at the epoch', () => {
    const harness = createHarness()

    harness.emit({
      type: 'conversation_list',
      timestamp: '2026-08-25T12:00:00Z',
      conversations: [{ id: 'c-1', title: 'x', updated_at: 'not-a-date', message_count: 0 }],
    })

    const event = harness.events[0]
    expect(event?.kind === 'listed' && event.items[0]?.updatedAt.epochMilliseconds).toBe(0)
  })

  it('carries an absent conversation_id on an error frame through as null', () => {
    const harness = createHarness()

    harness.emit({
      type: 'conversation_error',
      timestamp: '2026-08-25T12:00:00Z',
      code: 'conversation_not_found',
      message: 'gone',
    })

    expect(harness.events[0]).toEqual({
      kind: 'error',
      code: 'conversation_not_found',
      message: 'gone',
      id: null,
    })
  })
})

describe('WsConversationGateway client frames', () => {
  // CONTRACT-001 §2.2.
  it('writes each mutation as its documented frame', () => {
    const harness = createHarness()
    const id = conversationId('c-1')

    harness.gateway.requestRoster({ limit: 50, offset: 0 })
    harness.gateway.create()
    harness.gateway.load(id)
    harness.gateway.rename(id, 'Job 42')
    harness.gateway.remove(id)
    harness.gateway.removeMany([id, conversationId('c-2')])
    harness.gateway.removeAll()

    expect(harness.sent()).toEqual([
      { type: 'conversation_list', limit: 50, offset: 0 },
      { type: 'conversation_new' },
      { type: 'conversation_load', conversation_id: 'c-1' },
      { type: 'conversation_rename', conversation_id: 'c-1', title: 'Job 42' },
      { type: 'conversation_delete', conversation_id: 'c-1' },
      { type: 'conversation_delete_bulk', conversation_ids: ['c-1', 'c-2'] },
      { type: 'conversation_delete_all' },
    ])
  })

  it('omits paging fields the caller did not supply', () => {
    const harness = createHarness()

    harness.gateway.requestRoster()

    expect(harness.sent()[0]).toEqual({ type: 'conversation_list' })
  })
})

// XMGPLAT-12310: which conversations have a reply running, read off the reply frames of any of them.
describe('WsConversationGateway reply activity', () => {
  const TIMESTAMP = '2026-12-01T10:00:00Z'

  const activityOf = (frames: readonly ServerFrame[]): ReplyActivity[] => {
    const subscribers: ServerFrameSubscriber[] = []
    const gateway = new WsConversationGateway(
      { send: () => 'sent' },
      { subscribe: (next) => { subscribers.push(next); return () => {} } },
    )
    const activity: ReplyActivity[] = []
    gateway.onReplyActivity((next) => activity.push(next))
    for (const frame of frames) {
      for (const subscriber of subscribers) subscriber(frame)
    }
    return activity
  }

  it('maps reply frames to progress, followed and ended for their conversation', () => {
    expect(
      activityOf([
        { type: 'typing', timestamp: TIMESTAMP, message: 'AI is thinking...', conversation_id: 'a' },
        { type: 'turn_started', timestamp: TIMESTAMP, message: 'hi', conversation_id: 'b' },
        { type: 'tool_call_start', timestamp: TIMESTAMP, tool_call_id: 't-1', name: 'x', position: 1, total: 1, conversation_id: 'a' },
        { type: 'tool_call_end', timestamp: TIMESTAMP, tool_call_id: 't-1', name: 'x', status: 'success', conversation_id: 'a' },
        { type: 'ai_response', timestamp: TIMESTAMP, message: 'boom', error: true, conversation_id: 'a' },
        { type: 'error', timestamp: TIMESTAMP, message: 'Message processing error', conversation_id: 'b' },
      ]),
    ).toEqual([
      { kind: 'progress', id: conversationId('a') },
      { kind: 'followed', id: conversationId('b') },
      { kind: 'progress', id: conversationId('a') },
      { kind: 'progress', id: conversationId('a') },
      { kind: 'ended', id: conversationId('a') },
      { kind: 'ended', id: conversationId('b') },
    ])
  })

  it('ignores frames with no conversation and refusals, which leave the running reply alone', () => {
    expect(
      activityOf([
        { type: 'typing', timestamp: TIMESTAMP, message: 'AI is thinking...', conversation_id: null },
        { type: 'error', timestamp: TIMESTAMP, code: 'reply_in_progress', message: 'wait', conversation_id: 'a' },
        { type: 'error', timestamp: TIMESTAMP, message: 'Session not found' },
        { type: 'conversation_created', timestamp: TIMESTAMP, conversation_id: 'a' },
      ]),
    ).toEqual([])
  })
})
