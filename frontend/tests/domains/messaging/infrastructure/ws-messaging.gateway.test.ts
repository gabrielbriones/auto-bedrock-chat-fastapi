import { describe, expect, it, jest } from '@jest/globals'

import type { ServerFrame, ServerFrameSubscriber } from '@/shared/ws/message-bus'

import type { MessagingEvent } from '@/domains/messaging/application/ports'
import { WsMessagingGateway } from '@/domains/messaging/infrastructure/ws-messaging.gateway'

const TIMESTAMP = '2026-08-28T10:00:00Z'

const createHarness = () => {
  const send = jest.fn<(frame: string) => 'sent' | 'dropped-closed'>(() => 'sent')
  let subscriber: ServerFrameSubscriber | undefined
  const subscribe = jest.fn((next: ServerFrameSubscriber) => {
    subscriber = next
    return () => {
      subscriber = undefined
    }
  })
  const gateway = new WsMessagingGateway({ send }, { subscribe })
  const events: MessagingEvent[] = []
  const unsubscribe = gateway.onEvent((event) => events.push(event))

  return {
    events,
    gateway,
    send,
    unsubscribe,
    emit(frame: ServerFrame) {
      subscriber?.(frame)
    },
  }
}

const answer = (overrides: Partial<Extract<ServerFrame, { type: 'ai_response' }>> = {}) =>
  ({
    type: 'ai_response',
    timestamp: TIMESTAMP,
    message: 'here you go',
    message_id: 'm-1',
    tool_calls: [],
    tool_results: [],
    metadata: {
      model_id: 'claude',
      model_name: 'Claude',
      tool_call_rounds: 0,
      total_tool_calls: 0,
      preprocessing_applied: false,
    },
    conversation_id: 'c-1',
    ...overrides,
  }) as Extract<ServerFrame, { type: 'ai_response' }>

describe('WsMessagingGateway', () => {
  it('serialises a chat frame per CONTRACT-001 §2.2 and never adds a token', () => {
    const { gateway, send } = createHarness()

    expect(gateway.sendChat('analyse job 42')).toBe('sent')
    expect(JSON.parse(send.mock.calls[0]?.[0] ?? '')).toEqual({
      type: 'chat',
      message: 'analyse job 42',
    })
  })

  it('reports a closed socket back to the caller rather than queueing', () => {
    const { gateway, send } = createHarness()
    send.mockReturnValue('dropped-closed')

    expect(gateway.sendChat('hello')).toBe('dropped-closed')
  })

  it('maps connection_established to the session id', () => {
    const { emit, events } = createHarness()

    emit({ type: 'connection_established', timestamp: TIMESTAMP, session_id: 's-1', message: 'hi' })

    expect(events).toEqual([{ kind: 'session-established', sessionId: 's-1' }])
  })

  it('maps turn_started from another tab to an observed turn', () => {
    const { emit, events } = createHarness()

    emit({ type: 'turn_started', timestamp: TIMESTAMP, conversation_id: 'c-1', message: 'validate job' })

    expect(events).toEqual([{ kind: 'turn-observed', text: 'validate job', conversationId: 'c-1' }])
  })

  it('drops turn_started for a conversation this tab did not open', () => {
    const send = jest.fn<(frame: string) => 'sent' | 'dropped-closed'>(() => 'sent')
    let subscriber: ServerFrameSubscriber | undefined
    const gateway = new WsMessagingGateway(
      { send },
      {
        subscribe: (next) => {
          subscriber = next
          return () => undefined
        },
      },
      (id) => id === 'c-1',
    )
    const events: MessagingEvent[] = []
    gateway.onEvent((event) => events.push(event))

    subscriber?.({ type: 'turn_started', timestamp: TIMESTAMP, conversation_id: 'c-2', message: 'other' })

    expect(events).toEqual([])
  })

  it('maps a successful ai_response to an answered event with its ids', () => {
    const { emit, events } = createHarness()

    emit(answer())

    expect(events).toEqual([
      {
        kind: 'answered',
        text: 'here you go',
        messageId: 'm-1',
        conversationId: 'c-1',
        toolCalls: [],
        toolResults: [],
        citations: [],
        truncated: false,
        usage: null,
        configuredModel: { id: 'claude', name: 'Claude', providerId: null },
      },
    ])
  })

  it('carries the provider that served an answer (XMGPLAT-12426)', () => {
    const { emit, events } = createHarness()

    emit(answer({
      metadata: {
        model_id: 'local:qwen3',
        model_name: 'Qwen 3',
        provider_id: 'local',
        tool_call_rounds: 0,
        total_tool_calls: 0,
        preprocessing_applied: false,
      },
    }))

    expect(events[0]).toMatchObject({ kind: 'answered', configuredModel: { id: 'local:qwen3', name: 'Qwen 3', providerId: 'local' } })
  })

  describe('per-message usage', () => {
    const metadata = (usage: Record<string, unknown>) =>
      ({
        model_id: 'claude',
        model_name: 'Claude',
        tool_call_rounds: 0,
        total_tool_calls: 0,
        preprocessing_applied: false,
        usage,
      }) as Extract<ServerFrame, { type: 'ai_response' }>['metadata']

    it('maps the turn usage summary of an answer, pending until final', () => {
      const { emit, events } = createHarness()

      emit(
        answer({
          metadata: metadata({
            input_tokens: 1320,
            output_tokens: 280,
            cache_read: 400,
            cache_write: 12,
            by_purpose: {
              chat: { input_tokens: 1200, output_tokens: 250 },
              summarization: { input_tokens: 120, output_tokens: 30 },
            },
            estimated_cost: 0.00792,
            currency: 'USD',
            final: false,
          }),
        }),
      )

      expect(events[0]).toMatchObject({
        kind: 'answered',
        usage: {
          tokens: { input: 1320, output: 280, cacheRead: 400, cacheWrite: 12, total: 1600 },
          byPurpose: [
            { purpose: 'chat', tokens: { input: 1200, output: 250 } },
            { purpose: 'summarization', tokens: { input: 120, output: 30 } },
          ],
          estimatedCost: 0.00792,
          currency: 'USD',
          final: false,
        },
      })
    })

    it('reads a per-call usage without a ledger as final, with its cache subsets', () => {
      const { emit, events } = createHarness()

      emit(answer({ metadata: metadata({ input_tokens: 6143, output_tokens: 102, cache_read_tokens: 5120 }) }))

      expect(events[0]).toMatchObject({
        usage: {
          tokens: { input: 6143, output: 102, cacheRead: 5120, cacheWrite: 0 },
          byPurpose: [],
          estimatedCost: null,
          currency: null,
          final: true,
        },
      })
    })

    it('reports no usage when neither token count is known', () => {
      const { emit, events } = createHarness()

      emit(answer({ metadata: metadata({ input_tokens: null, output_tokens: null }) }))

      expect(events[0]).toMatchObject({ kind: 'answered', usage: null })
    })

    it('maps usage_updated to the final usage of its message', () => {
      const { emit, events } = createHarness()

      emit({
        type: 'usage_updated',
        timestamp: TIMESTAMP,
        message_id: 'm-1',
        usage: { input_tokens: 1410, output_tokens: 288, cache_read: 400, cache_write: 0, estimated_cost: null, currency: null, final: true },
      })

      expect(events).toEqual([
        {
          kind: 'usage-updated',
          messageId: 'm-1',
          usage: {
            tokens: { input: 1410, output: 288, cacheRead: 400, cacheWrite: 0, total: 1698 },
            byPurpose: [],
            estimatedCost: null,
            currency: null,
            final: true,
            context: null,
          },
        },
      ])
    })

    it('maps the context fill when the server knows the model window', () => {
      const { emit, events } = createHarness()

      emit(
        answer({
          metadata: metadata({ input_tokens: 10, output_tokens: 5, context: { used_tokens: 126_000, max_tokens: 1_000_000 } }),
        }),
      )

      expect(events[0]).toMatchObject({ usage: { context: { usedTokens: 126_000, maxTokens: 1_000_000 } } })
    })

    it('hydrates persisted usage on a loaded answer, even without tool activity', () => {
      const { emit, events } = createHarness()

      emit({
        type: 'conversation_loaded',
        timestamp: TIMESTAMP,
        conversation_id: 'c-2',
        conversation: {},
        messages: [
          {
            message_id: 'm-3',
            role: 'assistant',
            content: 'Done.',
            timestamp: TIMESTAMP,
            tool_calls: [],
            tool_results: [],
            metadata: { usage: { input_tokens: 10, output_tokens: 5, estimated_cost: 0.0001, currency: 'USD', final: true } },
          },
          {
            message_id: 'm-4',
            role: 'assistant',
            content: 'Older server.',
            timestamp: TIMESTAMP,
            tool_calls: [],
            tool_results: [],
            metadata: { usage: { unexpected: true } },
          },
        ],
      })

      expect(events[0]).toMatchObject({
        messages: [
          {
            id: 'm-3',
            activity: {
              toolCalls: [],
              usage: { tokens: { input: 10, output: 5 }, estimatedCost: 0.0001, currency: 'USD', final: true },
            },
          },
          { id: 'm-4', activity: null },
        ],
      })
    })
  })

  it('keeps the model a loaded answer names, and its provider when stored (XMGPLAT-12426)', () => {
    const { emit, events } = createHarness()
    const stored = (id: string, metadata: Record<string, unknown>) => ({
      message_id: id, role: 'assistant', content: 'Done.', timestamp: TIMESTAMP, tool_calls: [], tool_results: [], metadata,
    })

    emit({
      type: 'conversation_loaded',
      timestamp: TIMESTAMP,
      conversation_id: 'c-2',
      conversation: {},
      messages: [
        stored('m-1', { model_id: 'local:qwen3' }),
        stored('m-2', { model_id: 'us.anthropic.claude-sonnet-5', provider_id: 'bedrock' }),
        stored('m-3', { model_id: '' }),
      ],
    })

    expect(events[0]).toMatchObject({
      messages: [
        { id: 'm-1', activity: { usage: null, model: { id: 'local:qwen3', name: null, providerId: null } } },
        { id: 'm-2', activity: { model: { id: 'us.anthropic.claude-sonnet-5', name: null, providerId: 'bedrock' } } },
        { id: 'm-3', activity: null },
      ],
    })
  })

  it('maps an anonymous ai_response to an answer without a conversation id', () => {
    const { emit, events } = createHarness()

    emit(answer({ conversation_id: null }))

    expect(events[0]).toMatchObject({ kind: 'answered', conversationId: null, text: 'here you go' })
  })

  it('maps final response provenance and context truncation metadata', () => {
    const { emit, events } = createHarness()

    emit(
      answer({
        tool_calls: [{ id: 'call-1', name: 'get_jobs', args: { api_key: 'secret' } }],
        tool_results: [{ tool_call_id: 'call-1', name: 'get_jobs', result: { count: 2 } }],
        metadata: {
          model_id: 'model-1',
          model_name: 'Model 1',
          tool_call_rounds: 1,
          total_tool_calls: 1,
          preprocessing_applied: true,
          kb_sources: [
            { document_id: 'doc-1', title: 'Jobs', source: 'kb://jobs', url: 'https://example.com/jobs', score: 0.9 },
          ],
        },
      }),
    )

    expect(events[0]).toMatchObject({
      kind: 'answered',
      truncated: true,
      toolCalls: [{ id: 'call-1', name: 'get_jobs', arguments: { api_key: 'secret' } }],
      toolResults: [{ toolCallId: 'call-1', name: 'get_jobs', result: { count: 2 }, error: null }],
      citations: [{ documentId: 'doc-1', title: 'Jobs', source: 'kb://jobs', url: 'https://example.com/jobs', score: 0.9 }],
    })
  })

  it('maps the ai_response error variant and the error frame to failed', () => {
    const { emit, events } = createHarness()

    emit(answer({ error: true, message: 'model unavailable' }))
    emit({ type: 'error', timestamp: TIMESTAMP, message: 'bad request' })

    expect(events).toEqual([
      { kind: 'failed', text: 'model unavailable' },
      { kind: 'failed', text: 'bad request' },
    ])
  })

  it('reports a skill_error as a rejected command and ignores skill_loaded', () => {
    const { emit, events } = createHarness()

    emit({ type: 'skill_loaded', timestamp: TIMESTAMP, name: 'job-triage', revision: 3, message_id: 'm-1', conversation_id: null })
    emit({ type: 'skill_error', timestamp: TIMESTAMP, code: 'unknown_skill', message: "Unknown skill: 'x'" })

    expect(events).toEqual([{ kind: 'command-rejected', text: "Unknown skill: 'x'" }])
  })

  it('surfaces typing frames verbatim so P1 can be observed without applying them', () => {
    const { emit, events } = createHarness()

    emit({ type: 'typing', timestamp: TIMESTAMP, message: 'Hello wor' })

    expect(events).toEqual([{ kind: 'typing', text: 'Hello wor' }])
  })

  it('maps tool call start and end frames to live tool events', () => {
    const { emit, events } = createHarness()

    emit({
      type: 'tool_call_start',
      timestamp: TIMESTAMP,
      tool_call_id: 'call-1',
      name: 'get_jobs',
      arguments: { status: 'running' },
      position: 1,
      total: 2,
      conversation_id: null,
    })
    emit({
      type: 'tool_call_end',
      timestamp: TIMESTAMP,
      tool_call_id: 'call-1',
      name: 'get_jobs',
      status: 'error',
      error: 'HTTP 500',
      duration_ms: 42,
      conversation_id: null,
    })
    emit({
      type: 'tool_call_end',
      timestamp: TIMESTAMP,
      tool_call_id: 'call-2',
      name: 'get_job',
      status: 'success',
      error: null,
      duration_ms: 7,
    })

    expect(events).toEqual([
      { kind: 'tool-started', id: 'call-1', name: 'get_jobs', arguments: { status: 'running' } },
      { kind: 'tool-finished', id: 'call-1', error: 'HTTP 500', durationMs: 42 },
      { kind: 'tool-finished', id: 'call-2', error: null, durationMs: 7 },
    ])
  })

  it('maps loaded conversation messages into persisted history', () => {
    const { emit, events } = createHarness()

    emit({
      type: 'conversation_loaded',
      timestamp: TIMESTAMP,
      conversation_id: 'c-2',
      conversation: {},
      messages: [
        {
          message_id: 'm-2',
          role: 'user',
          content: 'Show the Stream triad results',
          timestamp: TIMESTAMP,
          tool_calls: [],
          tool_results: [],
          metadata: {},
        },
      ],
    })

    expect(events).toEqual([
      {
        kind: 'history-loaded',
        conversationId: 'c-2',
        messages: [
          {
            id: 'm-2',
            role: 'user',
            text: 'Show the Stream triad results',
            at: expect.objectContaining({ epochMilliseconds: Date.parse(TIMESTAMP) }),
            activity: null,
          },
        ],
        live: false,
      },
    ])
  })

  it('maps backend history without per-message ids or timestamps', () => {
    const { emit, events } = createHarness()

    emit({
      type: 'conversation_loaded',
      timestamp: TIMESTAMP,
      conversation_id: 'c-2',
      conversation: {},
      messages: [
        {
          message_id: null,
          role: 'assistant',
          content: 'Persisted answer',
          timestamp: null,
          tool_calls: [],
          tool_results: [],
          metadata: {},
        },
      ],
    })

    expect(events).toEqual([
      {
        kind: 'history-loaded',
        conversationId: 'c-2',
        messages: [
          {
            id: null,
            role: 'assistant',
            text: 'Persisted answer',
            at: expect.objectContaining({ epochMilliseconds: Date.parse(TIMESTAMP) }),
            activity: null,
          },
        ],
        live: false,
      },
    ])
  })

  // The checkpoint is the graph's raw message list. The legacy client rendered only user/assistant
  // text; this keeps that and folds the tool rounds into the answer as the live frame would.
  it('folds a raw checkpoint into user and assistant text with tool activity on the answer', () => {
    const { emit, events } = createHarness()
    const history = (
      overrides: Partial<Extract<ServerFrame, { type: 'conversation_loaded' }>['messages'][number]>,
    ) => ({
      message_id: null,
      role: 'assistant',
      content: '',
      timestamp: null,
      tool_calls: [],
      tool_results: [],
      metadata: {},
      ...overrides,
    })

    emit({
      type: 'conversation_loaded',
      timestamp: '2026-08-28T12:00:00Z',
      conversation_id: 'c-3',
      conversation: {},
      messages: [
        history({ role: 'system', content: 'You are the Workload Analyzer assistant.' }),
        history({ role: 'user', content: 'What is the status of job 42?' }),
        history({
          message_id: 'm-call',
          timestamp: '2026-08-28T10:00:01Z',
          tool_calls: [{ id: 'call-1', name: 'get_job', args: { id: 42 } }],
        }),
        history({
          role: 'tool',
          content: '[{"JobRequestID": "42"}]',
          timestamp: '2026-08-28T10:00:02Z',
          tool_results: [{ tool_call_id: 'call-1', name: 'get_job', result: { JobRequestID: '42' } }],
        }),
        history({ message_id: 'm-answer', content: 'Job 42 is complete.', timestamp: '2026-08-28T10:00:03Z' }),
        history({ role: 'user', content: 'Thanks' }),
        history({ message_id: 'm-bye', content: 'Any time.', timestamp: '2026-08-28T10:00:05Z' }),
      ],
    })

    const loaded = events[0]
    if (loaded?.kind !== 'history-loaded') {
      throw new Error('expected history-loaded')
    }

    expect(loaded.messages.map((message) => [message.role, message.text, message.at.toIso()])).toEqual([
      ['user', 'What is the status of job 42?', '2026-08-28T10:00:01.000Z'],
      ['assistant', 'Job 42 is complete.', '2026-08-28T10:00:03.000Z'],
      ['user', 'Thanks', '2026-08-28T10:00:05.000Z'],
      ['assistant', 'Any time.', '2026-08-28T10:00:05.000Z'],
    ])
    expect(loaded.messages[1]).toMatchObject({
      id: 'm-answer',
      activity: {
        toolCalls: [{ id: 'call-1', name: 'get_job', arguments: { id: 42 } }],
        toolResults: [{ toolCallId: 'call-1', name: 'get_job', result: { JobRequestID: '42' }, error: null }],
      },
    })
    expect(loaded.messages[3]?.activity).toBeNull()
  })

  it('keeps an unfinished tool round visible as an empty answer carrying its activity', () => {
    const { emit, events } = createHarness()

    emit({
      type: 'conversation_loaded',
      timestamp: TIMESTAMP,
      conversation_id: 'c-4',
      conversation: {},
      messages: [
        { message_id: null, role: 'user', content: 'Run it', timestamp: null, tool_calls: [], tool_results: [], metadata: {} },
        {
          message_id: 'm-call',
          role: 'assistant',
          content: '',
          timestamp: TIMESTAMP,
          tool_calls: [{ id: 'call-1', name: 'run_job', args: {} }],
          tool_results: [],
          metadata: {},
        },
      ],
    })

    expect(events[0]).toMatchObject({
      kind: 'history-loaded',
      messages: [
        { role: 'user', text: 'Run it', activity: null },
        { role: 'assistant', text: '', activity: { toolCalls: [{ id: 'call-1', name: 'run_job' }], toolResults: [] } },
      ],
    })
  })

  // XMGPLAT-11977: the server closes an interrupted tool loop with an assistant message; it becomes an
  // interruption notice and the cut-off tool round behind it is dropped.
  it('maps an interrupted tool round to an interruption notice without its tool activity', () => {
    const { emit, events } = createHarness()

    emit({
      type: 'conversation_loaded',
      timestamp: TIMESTAMP,
      conversation_id: 'c-5',
      conversation: {},
      messages: [
        { message_id: null, role: 'user', content: 'Validate it', timestamp: null, tool_calls: [], tool_results: [], metadata: {} },
        {
          message_id: 'm-call',
          role: 'assistant',
          content: '',
          timestamp: TIMESTAMP,
          tool_calls: [{ id: 'call-1', name: 'get_job', args: {} }],
          tool_results: [],
          metadata: {},
        },
        {
          message_id: null,
          role: 'tool',
          content: '',
          timestamp: TIMESTAMP,
          tool_calls: [],
          tool_results: [{ tool_call_id: 'call-1', name: 'get_job', error: 'Request interrupted' }],
          metadata: {},
        },
        {
          message_id: 'm-closing',
          role: 'assistant',
          content: 'Request interrupted',
          timestamp: TIMESTAMP,
          tool_calls: [],
          tool_results: [],
          metadata: { interrupted: true },
        },
      ],
      in_progress: false,
    })

    expect(events[0]).toMatchObject({
      kind: 'history-loaded',
      messages: [
        { role: 'user', text: 'Validate it' },
        { id: 'm-closing', role: 'assistant', text: '', activity: null, interrupted: true },
      ],
    })
    const loaded = events[0]
    if (loaded?.kind !== 'history-loaded') {
      throw new Error('expected history-loaded')
    }
    expect(loaded.messages).toHaveLength(2)
  })

  it('drops history rejected by the conversation selection coordinator', () => {
    const send = jest.fn<(frame: string) => 'sent' | 'dropped-closed'>(() => 'sent')
    let subscriber: ServerFrameSubscriber | undefined
    const gateway = new WsMessagingGateway(
      { send },
      {
        subscribe: (next) => {
          subscriber = next
          return () => { subscriber = undefined }
        },
      },
      (conversationId) => conversationId === 'current',
    )
    const events: MessagingEvent[] = []
    gateway.onEvent((event) => events.push(event))

    subscriber?.({
      type: 'conversation_loaded',
      timestamp: TIMESTAMP,
      conversation_id: 'stale',
      conversation: {},
      messages: [],
    })

    expect(events).toEqual([])
  })

  // XMGPLAT-11999: a turn keeps running after the user switches away, and its answer used to land
  // in the newly opened conversation's transcript.
  it('drops progress and answers for a conversation the user has switched away from', () => {
    const send = jest.fn<(frame: string) => 'sent' | 'dropped-closed'>(() => 'sent')
    let subscriber: ServerFrameSubscriber | undefined
    const gateway = new WsMessagingGateway(
      { send },
      {
        subscribe: (next) => {
          subscriber = next
          return () => { subscriber = undefined }
        },
      },
      (conversationId) => conversationId === 'current',
    )
    const events: MessagingEvent[] = []
    gateway.onEvent((event) => events.push(event))

    subscriber?.({ type: 'typing', timestamp: TIMESTAMP, message: 'Calling get_jobs...', conversation_id: 'stale' })
    subscriber?.(answer({ conversation_id: 'stale' }))
    subscriber?.({ type: 'ai_response', timestamp: TIMESTAMP, message: 'boom', error: true, conversation_id: 'stale' })
    subscriber?.({ type: 'typing', timestamp: TIMESTAMP, message: 'Calling get_jobs...', conversation_id: 'current' })
    subscriber?.(answer({ conversation_id: null, message: 'anonymous' }))

    expect(events.map((event) => event.kind)).toEqual(['typing', 'answered'])
    expect(events[1]).toMatchObject({ kind: 'answered', text: 'anonymous' })
  })

  // XMGPLAT-12310: a reply runs in another conversation while this one has its own pending; that
  // reply's error or final usage must not settle the one shown.
  it('routes errors and usage updates by conversation like the rest of a reply', () => {
    const send = jest.fn<(frame: string) => 'sent' | 'dropped-closed'>(() => 'sent')
    let subscriber: ServerFrameSubscriber | undefined
    const gateway = new WsMessagingGateway(
      { send },
      {
        subscribe: (next) => {
          subscriber = next
          return () => { subscriber = undefined }
        },
      },
      (conversationId) => conversationId === 'current',
    )
    const events: MessagingEvent[] = []
    gateway.onEvent((event) => events.push(event))
    const usage = { input_tokens: 10, output_tokens: 2, final: true }

    subscriber?.({ type: 'error', timestamp: TIMESTAMP, message: 'elsewhere', conversation_id: 'other' })
    subscriber?.({ type: 'usage_updated', timestamp: TIMESTAMP, message_id: 'm-9', usage, conversation_id: 'other' })
    subscriber?.({
      type: 'error',
      timestamp: TIMESTAMP,
      code: 'parallel_reply_limit',
      message: 'too many',
      conversation_id: 'current',
    })
    subscriber?.({ type: 'error', timestamp: TIMESTAMP, code: 'parallel_reply_limit', message: 'new chat', conversation_id: null })
    subscriber?.({ type: 'usage_updated', timestamp: TIMESTAMP, message_id: 'm-1', usage, conversation_id: 'current' })

    expect(events.map((event) => event.kind)).toEqual(['failed', 'failed', 'usage-updated'])
    expect(events[0]).toMatchObject({ text: 'too many' })
    expect(events[1]).toMatchObject({ text: 'new chat' })
  })

  // The thread exists but its checkpoint is gone: the transcript treats that as an empty load.
  it('maps unavailable history to an empty history load for that conversation', () => {
    const { events, emit } = createHarness()

    emit({
      type: 'conversation_error',
      timestamp: TIMESTAMP,
      code: 'conversation_history_unavailable',
      message: 'gone',
      conversation_id: 'c-1',
    })
    emit({ type: 'conversation_error', timestamp: TIMESTAMP, code: 'conversation_not_found', message: 'nope' })

    expect(events).toEqual([{ kind: 'history-loaded', conversationId: 'c-1', messages: [], live: false }])
  })

  it('marks a load whose running turn is replayed next as live', () => {
    const { emit, events } = createHarness()

    emit({ type: 'conversation_loaded', timestamp: TIMESTAMP, conversation_id: 'c-1', conversation: {}, messages: [], live: true })

    expect(events).toEqual([expect.objectContaining({ kind: 'history-loaded', live: true })])
  })

  it('ignores frames owned by other contexts and ones this slice does not use', () => {
    const { emit, events } = createHarness()

    emit({ type: 'pong', timestamp: TIMESTAMP })
    emit({ type: 'auth_configured', timestamp: TIMESTAMP, message: 'ok', auth_type: 'sso' })

    expect(events).toEqual([])
  })
})
