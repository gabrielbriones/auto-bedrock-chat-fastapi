import { renderHook, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { describe, expect, it, jest } from '@jest/globals'

import type { Container } from '@/app/bootstrap/container'
import { ContainerContext } from '@/app/bootstrap/container-context'
import { isOnRouteConversation, useSkillCommands, useSkillsActive } from '@/app/chat/slash-commands'
import { conversationId } from '@/shared/kernel/branded'
import { err, ok, type Result } from '@/shared/kernel/result'
import { SystemClock } from '@/shared/kernel/instant'
import type { Problem } from '@/shared/http/exception'

import { SkillCatalogStore } from '@/domains/skills/application/skill-catalog.store'
import type { SkillCatalogEntry } from '@/domains/skills/domain/public'
import { fakeContainer } from '../bootstrap/container.fixture'

const ENTRY: SkillCatalogEntry = { name: 'triage', displayName: 'Triage', description: '', parameters: [], revision: 1 }

const render = (skillsEnabled: boolean, result: Result<readonly SkillCatalogEntry[], Problem>) => {
  const base = fakeContainer()
  const skillCatalog = new SkillCatalogStore({
    gateway: { list: async () => result },
    clock: new SystemClock(),
    logger: { debug: jest.fn(), info: jest.fn(), warn: jest.fn(), error: jest.fn() },
  })
  const container: Container = { ...base, skillCatalog, bootstrap: { ...base.bootstrap, skillsEnabled } }
  const wrapper = ({ children }: { children: ReactNode }) => (
    <ContainerContext.Provider value={container}>{children}</ContainerContext.Provider>
  )
  const hook = renderHook(() => useSkillsActive(), { wrapper })
  return { ...hook, skillCatalog }
}

describe('isOnRouteConversation', () => {
  const A = conversationId('a')
  const loaded = { visible: true, activeId: A, unknownId: null, pendingTurn: null }

  it('is ready once the conversation the URL names is the one loaded', () => {
    expect(isOnRouteConversation(loaded, A)).toBe(true)
    expect(isOnRouteConversation({ ...loaded, activeId: null }, null)).toBe(true)
  })

  it.each([
    ['another conversation is still loaded', { ...loaded, activeId: conversationId('b') }],
    ['nothing is loaded yet', { ...loaded, activeId: null }],
    ['the id is unknown', { ...loaded, unknownId: A }],
    ['a turn is still running there', { ...loaded, pendingTurn: { conversationId: A } }],
  ])('waits while %s', (_case, state) => {
    expect(isOnRouteConversation(state, A)).toBe(false)
  })

  it('does not wait without conversations', () => {
    expect(isOnRouteConversation({ ...loaded, visible: false, activeId: null }, A)).toBe(true)
  })
})

describe('useSkillCommands /clear', () => {
  const renderCommands = ({ visible, started }: { visible: boolean; started: boolean }) => {
    const container = fakeContainer()
    const snapshot = { ...container.conversations.getSnapshot(), visible }
    jest.spyOn(container.conversations, 'getSnapshot').mockReturnValue(snapshot)
    const startNew = jest.spyOn(container.conversations, 'startNew').mockReturnValue(started)
    const resetTranscript = jest.spyOn(container.chatSession, 'startNew')
    const wrapper = ({ children }: { children: ReactNode }) => (
      <ContainerContext.Provider value={container}>{children}</ContainerContext.Provider>
    )
    const { result } = renderHook(() => useSkillCommands(), { wrapper })
    return { commands: result.current, startNew, resetTranscript }
  }

  it('is not offered when conversations cannot start a new thread', () => {
    expect(renderCommands({ visible: false, started: true }).commands.onClear).toBeUndefined()
  })

  it('resets the transcript on every clear, not only the first', () => {
    const { commands, resetTranscript } = renderCommands({ visible: true, started: true })

    commands.onClear?.()
    commands.onClear?.()

    expect(resetTranscript).toHaveBeenCalledTimes(2)
  })

  it('keeps the transcript when the new conversation could not be started', () => {
    const { commands, startNew, resetTranscript } = renderCommands({ visible: true, started: false })

    commands.onClear?.()

    expect(startNew).toHaveBeenCalledTimes(1)
    expect(resetTranscript).not.toHaveBeenCalled()
  })
})

describe('useSkillsActive', () => {
  it('is off when the server has no skills', () => {
    expect(render(false, ok([ENTRY])).result.current).toBe(false)
  })

  it('hides the presets until the catalog is read, and keeps them hidden when it lists skills', async () => {
    const { result, skillCatalog } = render(true, ok([ENTRY]))
    expect(result.current).toBe(true)

    await skillCatalog.refresh()

    await waitFor(() => expect(result.current).toBe(true))
  })

  it.each([
    ['empty', ok([])],
    ['unreadable', err({ code: 'network-error' as const, title: 'offline' })],
  ])('brings the presets back when the catalog is %s', async (_case, outcome) => {
    const { result, skillCatalog } = render(true, outcome as Result<readonly SkillCatalogEntry[], Problem>)

    await skillCatalog.refresh()

    await waitFor(() => expect(result.current).toBe(false))
  })
})
