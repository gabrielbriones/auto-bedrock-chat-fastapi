import { describe, expect, it, jest } from '@jest/globals'

import type { Logger } from '@/shared/logging/logger'
import { ClientFrameSchema, FRAME_OWNER, MessageBus, ServerFrameSchema } from '@/shared/ws/message-bus'

const logger = (): Logger => ({ debug: jest.fn(), info: jest.fn(), warn: jest.fn(), error: jest.fn() })

describe('ClientFrameSchema', () => {
  it('parses the refresh-session-token frame without a server timestamp', () => {
    expect(ClientFrameSchema.safeParse({ type: 'refresh_session_token' })).toMatchObject({ success: true })
  })

  it('rejects unexpected fields on the refresh-session-token frame', () => {
    expect(ClientFrameSchema.safeParse({ type: 'refresh_session_token', timestamp: '2026-10-07T12:00:00Z' }).success).toBe(false)
  })
})

describe('ServerFrameSchema', () => {
  it('parses contract frames with their required envelope and payload fields', () => {
    expect(
      ServerFrameSchema.safeParse({
        type: 'connection_established',
        timestamp: '2026-08-25T12:00:00Z',
        session_id: 'session-1',
        message: 'Connected',
      }).success,
    ).toBe(true)
  })

  it('requires ai response data unless the frame is an error variant', () => {
    expect(
      ServerFrameSchema.safeParse({
        type: 'ai_response',
        timestamp: '2026-08-25T12:00:00Z',
        message: 'response',
      }).success,
    ).toBe(false)
    expect(
      ServerFrameSchema.safeParse({
        type: 'ai_response',
        timestamp: '2026-08-25T12:00:00Z',
        message: 'response failed',
        error: true,
      }).success,
    ).toBe(true)
  })

  // The variants below are all shapes the backend really emits. Live-backend regression
  // (2026-08-31): it copies its own per-message metadata (message_id/usage/timestamp) into the
  // wire metadata verbatim, and any of the nullable fields (`stop_reason`, usage tokens, the KB
  // `source_url` column) can arrive as null — `.strict()` rejected every real frame until then,
  // freezing the UI on "AI is typing" forever.
  it.each([
    [
      'without optional knowledge-base metadata',
      {
        message_id: 'message-1',
        usage: { input_tokens: 10, output_tokens: 5 },
        timestamp: '2026-08-25T12:00:00Z',
        model_id: 'model-1',
        model_name: 'Test model',
        tool_call_rounds: 0,
        total_tool_calls: 0,
        preprocessing_applied: false,
      },
    ],
    [
      'in the real shape observed from a live backend',
      {
        message_id: 'ad001382-5c05-40ae-92dd-7d3d321f2154',
        model_id: 'us.anthropic.claude-sonnet-5',
        usage: { input_tokens: 6143, output_tokens: 102 },
        stop_reason: 'end_turn',
        timestamp: '2026-08-31T14:07:53.902641',
        model_name: 'Claude Sonnet 5 (US)',
        tool_call_rounds: 0,
        total_tool_calls: 0,
        preprocessing_applied: false,
        input_tokens: 6143,
        output_tokens: 102,
      },
    ],
    [
      'with the nullable fields the backend can emit',
      {
        message_id: 'message-1',
        model_id: 'model-1',
        model_name: 'Test model',
        usage: { input_tokens: null, output_tokens: null },
        stop_reason: null,
        timestamp: '2026-08-31T14:07:53.902641',
        tool_call_rounds: 0,
        total_tool_calls: 0,
        preprocessing_applied: false,
        kb_used: true,
        kb_chunks: 1,
        kb_sources: [
          { document_id: 'doc-1', title: 'Doc', source: 'kb', url: null, score: 0.42 },
        ],
      },
    ],
    [
      // XMGPLAT-11867: `usage` is strict, so the prompt-cache counts must be known keys.
      'with prompt-cache token counts',
      {
        message_id: 'message-1',
        model_id: 'model-1',
        model_name: 'Test model',
        usage: { input_tokens: 6143, output_tokens: 102, cache_read_tokens: 5120, cache_write_tokens: 0 },
        tool_call_rounds: 0,
        total_tool_calls: 0,
        preprocessing_applied: false,
        input_tokens: 6143,
        output_tokens: 102,
        cache_read_tokens: 5120,
        cache_write_tokens: 0,
      },
    ],
    [
      'with null prompt-cache token counts',
      {
        message_id: 'message-1',
        model_id: 'model-1',
        model_name: 'Test model',
        usage: { input_tokens: null, output_tokens: null, cache_read_tokens: null, cache_write_tokens: null },
        tool_call_rounds: 0,
        total_tool_calls: 0,
        preprocessing_applied: false,
      },
    ],
  ])('accepts an ai response with metadata %s', (_label, metadata) => {
    expect(
      ServerFrameSchema.safeParse({
        type: 'ai_response',
        message_id: 'message-1',
        message: 'response',
        tool_calls: [],
        tool_results: [],
        timestamp: '2026-08-31T14:07:53.914062',
        metadata,
        conversation_id: 'conversation-1',
      }).success,
    ).toBe(true)
  })

  it('accepts an ai response whose metadata omits the graph-copied fields', () => {
    expect(
      ServerFrameSchema.safeParse({
        type: 'ai_response',
        message_id: 'message-1',
        message: 'answer',
        tool_calls: [],
        tool_results: [],
        timestamp: '2026-08-31T14:07:53.914062',
        metadata: {
          model_id: 'model-1',
          model_name: 'Test model',
          tool_call_rounds: 0,
          total_tool_calls: 0,
          preprocessing_applied: false,
        },
        conversation_id: 'conversation-1',
      }).success,
    ).toBe(true)
  })

  // XMGPLAT-11999: a strict schema dropped every tool-using answer once the backend added a key.
  it('delivers an ai response whose metadata carries keys the client does not know, without them', () => {
    const bus = new MessageBus(logger())
    const subscriber = jest.fn()
    bus.subscribe(subscriber)
    const metadata = {
      model_id: 'model-1',
      model_name: 'Test model',
      tool_call_rounds: 1,
      total_tool_calls: 2,
      preprocessing_applied: false,
    }
    const frame = {
      type: 'ai_response',
      message_id: 'message-1',
      message: 'answer',
      tool_calls: [],
      tool_results: [],
      timestamp: '2026-10-14T17:49:59.968042',
      metadata: { ...metadata, tool_result_sizes: [{ name: 'list_job_files', bytes: 512 }] },
      conversation_id: 'conversation-1',
    }

    bus.receive(JSON.stringify(frame))

    expect(bus.invalidFrameCount('ai_response')).toBe(0)
    expect(subscriber).toHaveBeenCalledExactlyOnceWith({ ...frame, metadata })
  })

  // XMGPLAT-12425: the backend sends the reasons as a list (e.g. a rejected provider override).
  it('delivers an ai response carrying rejected overrides and the provider that served it', () => {
    const bus = new MessageBus(logger())
    const subscriber = jest.fn()
    bus.subscribe(subscriber)
    const frame = {
      type: 'ai_response',
      message_id: 'message-1',
      message: 'answer',
      tool_calls: [],
      tool_results: [],
      timestamp: '2026-12-11T10:00:00.000000',
      metadata: {
        model_id: 'us.anthropic.claude-sonnet-5',
        model_name: 'Claude Sonnet 5 (US)',
        tool_call_rounds: 0,
        total_tool_calls: 0,
        preprocessing_applied: false,
        rejected_overrides: ["provider 'nope' is not a configured provider; the provider and model selection was not applied"],
      },
      conversation_id: 'conversation-1',
    }

    bus.receive(JSON.stringify({ ...frame, metadata: { ...frame.metadata, provider_id: 'bedrock' } }))

    expect(bus.invalidFrameCount('ai_response')).toBe(0)
    expect(subscriber).toHaveBeenCalledExactlyOnceWith(frame)
  })

  it('delivers an ai response whose usage carries prompt-cache counts instead of dropping it', () => {
    const bus = new MessageBus(logger())
    const subscriber = jest.fn()
    bus.subscribe(subscriber)
    const frame = {
      type: 'ai_response',
      message_id: 'message-1',
      message: 'answer',
      tool_calls: [],
      tool_results: [],
      timestamp: '2026-11-03T12:00:00',
      metadata: {
        message_id: 'message-1',
        usage: { input_tokens: 6143, output_tokens: 102, cache_read_tokens: 5120, cache_write_tokens: null },
        model_id: 'model-1',
        model_name: 'Test model',
        tool_call_rounds: 0,
        total_tool_calls: 0,
        preprocessing_applied: false,
        input_tokens: 6143,
        output_tokens: 102,
        cache_read_tokens: 5120,
        cache_write_tokens: 0,
      },
      conversation_id: 'conversation-1',
    }

    bus.receive(JSON.stringify(frame))

    expect(bus.invalidFrameCount('ai_response')).toBe(0)
    expect(subscriber).toHaveBeenCalledExactlyOnceWith(frame)
  })

  it('delivers an ai response whose usage is the per-turn summary with an estimated cost', () => {
    const bus = new MessageBus(logger())
    const subscriber = jest.fn()
    bus.subscribe(subscriber)
    const frame = {
      type: 'ai_response',
      message_id: 'message-1',
      message: 'answer',
      tool_calls: [],
      tool_results: [],
      timestamp: '2026-11-12T12:00:00',
      metadata: {
        message_id: 'message-1',
        usage: {
          input_tokens: 1320,
          output_tokens: 280,
          cache_read: 400,
          cache_write: 0,
          estimated_cost: null,
          currency: null,
          final: false,
        },
        model_id: 'model-1',
        model_name: 'Test model',
        tool_call_rounds: 1,
        total_tool_calls: 1,
        preprocessing_applied: false,
      },
      conversation_id: 'conversation-1',
    }

    bus.receive(JSON.stringify(frame))

    expect(bus.invalidFrameCount('ai_response')).toBe(0)
    expect(subscriber).toHaveBeenCalledExactlyOnceWith(frame)
  })

  it('delivers a usage update that replaces the pending totals of a turn', () => {
    const bus = new MessageBus(logger())
    const subscriber = jest.fn()
    bus.subscribe(subscriber)
    const frame = {
      type: 'usage_updated',
      message_id: 'message-1',
      timestamp: '2026-11-12T12:00:06',
      usage: {
        input_tokens: 1410,
        output_tokens: 288,
        cache_read: 400,
        cache_write: 0,
        estimated_cost: null,
        currency: null,
        final: true,
      },
    }

    bus.receive(JSON.stringify(frame))

    expect(bus.unknownFrameCount('usage_updated')).toBe(0)
    expect(bus.invalidFrameCount('usage_updated')).toBe(0)
    expect(subscriber).toHaveBeenCalledExactlyOnceWith(frame)
  })

  it('delivers a usage update carrying its per-purpose breakdown', () => {
    const bus = new MessageBus(logger())
    const subscriber = jest.fn()
    bus.subscribe(subscriber)
    const frame = {
      type: 'usage_updated',
      message_id: 'message-1',
      timestamp: '2026-11-12T12:00:06',
      usage: {
        input_tokens: 1410,
        output_tokens: 288,
        cache_read: 400,
        cache_write: 0,
        by_purpose: {
          chat: { input_tokens: 1320, output_tokens: 280 },
          title: { input_tokens: 90, output_tokens: 8 },
        },
        estimated_cost: 0.00831,
        currency: 'USD',
        final: true,
      },
    }

    bus.receive(JSON.stringify(frame))

    expect(bus.invalidFrameCount('usage_updated')).toBe(0)
    expect(subscriber).toHaveBeenCalledExactlyOnceWith(frame)
  })

  it('rejects a per-purpose breakdown with unknown keys, since usage is strict', () => {
    const bus = new MessageBus(logger())
    const subscriber = jest.fn()
    bus.subscribe(subscriber)

    bus.receive(
      JSON.stringify({
        type: 'usage_updated',
        message_id: 'message-1',
        timestamp: '2026-11-12T12:00:06',
        usage: { input_tokens: 1, output_tokens: 1, by_purpose: { chat: { input_tokens: 1, output_tokens: 1, cost: 2 } } },
      }),
    )

    expect(bus.invalidFrameCount('usage_updated')).toBe(1)
    expect(subscriber).not.toHaveBeenCalled()
  })

  it('rejects a per-purpose breakdown keyed by a purpose the backend does not define', () => {
    const bus = new MessageBus(logger())
    const subscriber = jest.fn()
    bus.subscribe(subscriber)

    bus.receive(
      JSON.stringify({
        type: 'usage_updated',
        message_id: 'message-1',
        timestamp: '2026-11-12T12:00:06',
        usage: { input_tokens: 1, output_tokens: 1, by_purpose: { reranking: { input_tokens: 1, output_tokens: 1 } } },
      }),
    )

    expect(bus.invalidFrameCount('usage_updated')).toBe(1)
    expect(subscriber).not.toHaveBeenCalled()
  })

  it('delivers an anonymous ai response with no persisted conversation', () => {
    const bus = new MessageBus(logger())
    const subscriber = jest.fn()
    bus.subscribe(subscriber)
    const frame = {
      type: 'ai_response',
      message_id: 'message-1',
      message: 'Hello!',
      tool_calls: [],
      tool_results: [],
      timestamp: '2026-10-01T12:18:23',
      metadata: {
        model_id: 'us.anthropic.claude-sonnet-5',
        model_name: 'Claude Sonnet 5 (US)',
        tool_call_rounds: 0,
        total_tool_calls: 0,
        preprocessing_applied: false,
      },
      conversation_id: null,
    }

    bus.receive(JSON.stringify(frame))

    expect(bus.invalidFrameCount('ai_response')).toBe(0)
    expect(subscriber).toHaveBeenCalledExactlyOnceWith(frame)
  })

  it('accepts nullable identifiers and timestamps in loaded conversation history', () => {
    expect(
      ServerFrameSchema.safeParse({
        type: 'conversation_loaded',
        timestamp: '2026-09-17T12:00:00Z',
        conversation_id: 'conversation-1',
        conversation: {},
        messages: [
          {
            message_id: null,
            role: 'user',
            content: 'Analyse this workload',
            timestamp: null,
            tool_calls: [],
            tool_results: [],
            metadata: {},
          },
        ],
      }).success,
    ).toBe(true)
  })

  // XMGPLAT-11977.
  it('accepts conversation_loaded with or without the in_progress flag', () => {
    const frame = {
      type: 'conversation_loaded',
      timestamp: '2026-10-13T12:00:00Z',
      conversation_id: 'conversation-1',
      conversation: {},
      messages: [],
    }

    expect(ServerFrameSchema.safeParse(frame).success).toBe(true)
    expect(ServerFrameSchema.safeParse({ ...frame, in_progress: true }).success).toBe(true)
    expect(ServerFrameSchema.safeParse({ ...frame, in_progress: 'yes' }).success).toBe(false)
  })

  // XMGPLAT-12310: a refused chat carries a code, and a reply's error and final usage its conversation.
  it('accepts error and usage_updated frames scoped to a conversation', () => {
    const error = { type: 'error', timestamp: '2026-12-01T12:00:00Z', message: 'Too many replies' }
    const usage = { type: 'usage_updated', timestamp: '2026-12-01T12:00:00Z', message_id: 'm-1', usage: {} }

    expect(ServerFrameSchema.safeParse(error).success).toBe(true)
    expect(
      ServerFrameSchema.safeParse({ ...error, code: 'parallel_reply_limit', conversation_id: null }).success,
    ).toBe(true)
    expect(ServerFrameSchema.safeParse({ ...error, code: 'reply_in_progress', conversation_id: 'c-1' }).success).toBe(
      true,
    )
    expect(ServerFrameSchema.safeParse({ ...usage, conversation_id: 'c-1' }).success).toBe(true)
    expect(ServerFrameSchema.safeParse({ ...usage, conversation_id: null }).success).toBe(true)
  })

  // XMGPLAT-11970: a brand-new conversation has a null title until auto-titling runs in the
  // background. A non-nullable `title` here rejected the *entire* array for one untitled
  // conversation, silently dropping the whole roster refresh (the deep-link auto-send flow hits
  // this every time, since it re-fetches the list before the thread it just created is titled).
  it('accepts a conversation list containing an untitled (null title) conversation', () => {
    expect(
      ServerFrameSchema.safeParse({
        type: 'conversation_list',
        timestamp: '2026-10-08T12:00:00Z',
        conversations: [
          {
            id: 'conversation-new',
            title: null,
            updated_at: '2026-10-08T12:00:00Z',
            message_count: 1,
          },
          {
            id: 'conversation-old',
            title: 'Existing titled conversation',
            updated_at: '2026-10-07T12:00:00Z',
            message_count: 4,
          },
        ],
      }).success,
    ).toBe(true)
  })

  // XMGPLAT-11976: one untitled row used to reject the whole roster, emptying the sidebar.
  it('delivers a conversation list containing a null title', () => {
    const bus = new MessageBus(logger())
    const subscriber = jest.fn()
    bus.subscribe(subscriber)
    const frame = {
      type: 'conversation_list',
      timestamp: '2026-10-09T12:00:00Z',
      conversations: [
        { id: 'c-1', title: null, updated_at: '2026-10-09T12:00:00Z', message_count: 2 },
        { id: 'c-2', title: 'Job 42', updated_at: '2026-10-09T11:00:00Z', message_count: 4 },
      ],
    }

    bus.receive(JSON.stringify(frame))

    expect(bus.invalidFrameCount('conversation_list')).toBe(0)
    expect(subscriber).toHaveBeenCalledExactlyOnceWith(frame)
  })

  it('maps every contract frame type to its owning context', () => {
    expect(FRAME_OWNER).toEqual({
      connection_established: 'messaging',
      auth_configured: 'iam',
      auth_failed: 'iam',
      auth_expired: 'iam',
      logout_success: 'iam',
      typing: 'messaging',
      turn_started: 'messaging',
      tool_call_start: 'messaging',
      tool_call_end: 'messaging',
      ai_response: 'messaging',
      usage_updated: 'messaging',
      error: 'messaging',
      skill_loaded: 'messaging',
      skill_error: 'messaging',
      skill_catalog: 'skills',
      pong: 'messaging',
      history: 'messaging',
      history_cleared: 'messaging',
      feedback_ack: 'feedback',
      feedback_error: 'feedback',
      config_updated: 'model-config',
      conversation_created: 'conversation',
      conversation_titled: 'conversation',
      conversation_list: 'conversation',
      conversation_updated: 'conversation',
      conversation_loaded: 'conversation',
      conversation_renamed: 'conversation',
      conversation_deleted: 'conversation',
      conversation_bulk_deleted: 'conversation',
      conversation_all_deleted: 'conversation',
      conversation_error: 'conversation',
    })
  })
})

describe('MessageBus', () => {
  // The per-reason logging is asserted in the dedicated tests below; this one only proves that
  // a bad frame never poisons delivery of the valid frames that follow it.
  it('keeps delivering valid frames after malformed, unknown, and schema-invalid ones', () => {
    const bus = new MessageBus(logger())
    const subscriber = jest.fn()
    bus.subscribe(subscriber)

    bus.receive('{invalid json')
    bus.receive(new Blob(['not a text frame']))
    bus.receive(JSON.stringify({ type: 'not_in_the_contract', timestamp: '2026-08-25T12:00:00Z' }))
    bus.receive(JSON.stringify({ type: 'connection_established', timestamp: '2026-08-25T12:00:00Z' }))
    bus.receive(
      JSON.stringify({
        type: 'connection_established',
        timestamp: '2026-08-25T12:00:00Z',
        session_id: 'session-1',
        message: 'Connected',
      }),
    )

    expect(subscriber).toHaveBeenCalledExactlyOnceWith({
      type: 'connection_established',
      timestamp: '2026-08-25T12:00:00Z',
      session_id: 'session-1',
      message: 'Connected',
    })
  })

  it('stops delivering frames after a subscriber unsubscribes', () => {
    const bus = new MessageBus(logger())
    const subscriber = jest.fn()
    const unsubscribe = bus.subscribe(subscriber)
    unsubscribe()

    bus.receive(JSON.stringify({ type: 'pong', timestamp: '2026-08-25T12:00:00Z' }))

    expect(subscriber).not.toHaveBeenCalled()
  })

  it('counts every unknown frame and logs each type only once', () => {
    const testLogger = logger()
    const bus = new MessageBus(testLogger)
    const unknownFrame = JSON.stringify({
      type: 'not_in_the_contract',
      timestamp: '2026-08-25T12:00:00Z',
    })

    bus.receive(unknownFrame)
    bus.receive(unknownFrame)

    expect(bus.unknownFrameCount('not_in_the_contract')).toBe(2)
    expect(bus.unknownFrameCount('never_seen')).toBe(0)
    expect(testLogger.warn).toHaveBeenCalledExactlyOnceWith('ws_frame_unknown', {
      type: 'not_in_the_contract',
    })
  })

  it('treats a frame named after an Object prototype member as unknown', () => {
    const testLogger = logger()
    const bus = new MessageBus(testLogger)

    bus.receive(JSON.stringify({ type: 'toString', timestamp: '2026-08-25T12:00:00Z' }))

    expect(bus.unknownFrameCount('toString')).toBe(1)
    expect(testLogger.warn).toHaveBeenCalledExactlyOnceWith('ws_frame_unknown', { type: 'toString' })
  })

  it('reports a schema-invalid frame once per type and logs paths without payload values', () => {
    const testLogger = logger()
    const bus = new MessageBus(testLogger)
    const invalidFrame = JSON.stringify({
      type: 'connection_established',
      timestamp: '2026-08-25T12:00:00Z',
      session_id: 'session-1',
    })

    bus.receive(invalidFrame)
    bus.receive(invalidFrame)

    expect(bus.invalidFrameCount('connection_established')).toBe(2)
    expect(testLogger.warn).toHaveBeenCalledExactlyOnceWith('ws_frame_invalid', {
      type: 'connection_established',
      issues: [{ path: 'message', code: 'invalid_type' }],
    })
  })

  it('reports each malformed reason once and truncates an oversized sample', () => {
    const testLogger = logger()
    const bus = new MessageBus(testLogger)

    bus.receive(`{"type":"typing","message":"${'a'.repeat(500)}`)
    bus.receive('{invalid json')
    bus.receive(undefined)

    expect(bus.malformedFrameCount('invalid-json')).toBe(2)
    expect(bus.malformedFrameCount('non-string')).toBe(1)
    expect(testLogger.warn).toHaveBeenCalledTimes(2)
    expect(testLogger.warn).toHaveBeenNthCalledWith(1, 'ws_frame_malformed', {
      reason: 'invalid-json',
      sample: expect.stringMatching(/^.{200}\u2026$/u),
    })
    expect(testLogger.warn).toHaveBeenNthCalledWith(2, 'ws_frame_malformed', {
      reason: 'non-string',
      frame: 'undefined',
    })
  })
})
