import type { ComponentProps } from 'react'
import { act, fireEvent, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, jest } from '@jest/globals'
import { axe } from 'jest-axe'

import { ContainerContext } from '@/app/bootstrap/container-context'
import { fakeContainer } from '../../../app/bootstrap/container.fixture'
import { CONVERSATION_COPY } from '@/shared/copy/conversation'

import {
  createHarness,
  type HarnessOptions,
} from '../application/conversation.store.fixture'
import { aConversation, anEvent, id } from '../domain/conversation.fixture'
import { BulkDeleteBar } from '@/domains/conversation/presentation/BulkDeleteBar'
import { ConversationSidebar } from '@/domains/conversation/presentation/ConversationSidebar'

const renderSidebar = (
  options: HarnessOptions = {},
  props: Partial<ComponentProps<typeof ConversationSidebar>> = {},
) => {
  const harness = createHarness(options)
  harness.gateway.emit(
    anEvent.listed([aConversation('a', 9, 'Job 42'), aConversation('b', 0, null)]),
  )
  harness.gateway.calls.length = 0

  const container = fakeContainer({ conversations: harness.store })

  const view = render(
    <ContainerContext.Provider value={container}>
      <ConversationSidebar {...props} />
    </ContainerContext.Provider>,
  )

  return {
    ...harness,
    view,
    // Frames arrive from outside React, so the re-render they cause has to be flushed explicitly.
    emit: (event: Parameters<typeof harness.gateway.emit>[0]) => {
      act(() => {
        harness.gateway.emit(event)
      })
    },
  }
}

const itemFor = (title: string) =>
  screen.getByRole('button', { name: title }).closest('li') as HTMLElement

const enterSelectionMode = (user: ReturnType<typeof userEvent.setup>) =>
  user.click(screen.getByRole('button', { name: CONVERSATION_COPY.sidebar.select }))

describe('ConversationSidebar', () => {
  it('renders nothing when the roster is not available (FR-CONV-001)', () => {
    renderSidebar({ persistenceEnabled: false })

    expect(screen.queryByRole('navigation')).not.toBeInTheDocument()
  })

  // FR-CONV-014.
  it('renders a null title as the untitled fallback', () => {
    renderSidebar()

    expect(screen.getByRole('button', { name: CONVERSATION_COPY.untitled })).toBeInTheDocument()
  })

  // FR-CONV-013.
  it('lists conversations newest first', () => {
    renderSidebar()

    const titles = screen.getAllByRole('listitem').map((item) => item.textContent)
    expect(titles[0]).toContain('Job 42')
  })

  // NFR-A11Y-002: every control of an item is reachable in order, with nothing focus-trapped.
  it('reaches the whole first item by keyboard alone', async () => {
    renderSidebar()
    const user = userEvent.setup()
    await enterSelectionMode(user)
    const reached: (string | null)[] = []

    for (let step = 0; step < 4; step += 1) {
      await user.tab()
      const active = document.activeElement
      reached.push(active?.getAttribute('aria-label') ?? active?.textContent ?? null)
    }

    expect(reached).toEqual([
      CONVERSATION_COPY.sidebar.newChat,
      CONVERSATION_COPY.item.select('Job 42'),
      'Job 42',
      CONVERSATION_COPY.item.options('Job 42'),
    ])
  })

  it('shows row checkboxes only in selection mode and clears the selection on Done', async () => {
    const harness = renderSidebar()
    const user = userEvent.setup()

    expect(screen.queryByRole('checkbox')).not.toBeInTheDocument()

    await enterSelectionMode(user)
    await user.click(
      within(itemFor('Job 42')).getByRole('checkbox', { name: CONVERSATION_COPY.item.select('Job 42') }),
    )
    expect(harness.store.getSnapshot().selection.has(id('a'))).toBe(true)

    await user.click(screen.getByRole('button', { name: CONVERSATION_COPY.sidebar.done }))
    expect(screen.queryByRole('checkbox')).not.toBeInTheDocument()
    expect(harness.store.getSnapshot().selection.size).toBe(0)
  })

  it('offers a collapse control that reports back to the shell', async () => {
    const onToggleCollapsed = jest.fn()
    const user = userEvent.setup()
    renderSidebar({}, { onToggleCollapsed })

    await user.click(screen.getByRole('button', { name: CONVERSATION_COPY.sidebar.collapse }))

    expect(onToggleCollapsed).toHaveBeenCalledTimes(1)
  })

  it('reduces to an icon rail when collapsed', () => {
    renderSidebar({}, { collapsed: true, onToggleCollapsed: () => {} })

    expect(screen.queryByRole('button', { name: 'Job 42' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: CONVERSATION_COPY.sidebar.select })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: CONVERSATION_COPY.sidebar.expand })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: CONVERSATION_COPY.sidebar.newChat })).toBeInTheDocument()
  })

  it('offers a subtle new-chat action when the roster is empty', async () => {
    const harness = renderSidebar()
    const user = userEvent.setup()

    harness.emit(anEvent.listed([]))
    await user.click(screen.getByRole('button', { name: CONVERSATION_COPY.sidebar.emptyAction }))

    expect(harness.gateway.calls).toContainEqual(['create'])
  })

  // FR-CONV-015: the title is a real button, so Enter and Space activate it with no key handler.
  it.each(['{Enter}', ' '])('opens a conversation from the keyboard with %s', async (key) => {
    const harness = renderSidebar()
    const user = userEvent.setup()

    act(() => {
      screen.getByRole('button', { name: 'Job 42' }).focus()
    })
    await user.keyboard(key)

    expect(harness.gateway.calls).toContainEqual(['load', id('a')])
  })

  // FR-CONV-015: activating the row must not fire from the checkbox or the options control,
  // whether by pointer or keyboard.
  it('does not open the conversation from its row controls', async () => {
    const harness = renderSidebar()
    const user = userEvent.setup()
    await enterSelectionMode(user)

    await user.click(
      within(itemFor('Job 42')).getByRole('checkbox', {
        name: CONVERSATION_COPY.item.select('Job 42'),
      }),
    )
    expect(harness.store.getSnapshot().selection.has(id('a'))).toBe(true)

    await user.click(
      screen.getByRole('button', { name: CONVERSATION_COPY.item.options('Job 42') }),
    )
    expect(await screen.findByRole('menuitem', { name: CONVERSATION_COPY.item.rename })).toBeVisible()
    for (const name of [CONVERSATION_COPY.item.rename, CONVERSATION_COPY.item.delete]) {
      expect(screen.getByRole('menuitem', { name }).querySelector('svg')).toHaveAttribute('aria-hidden', 'true')
    }
    await user.keyboard('{Escape}')

    act(() => { screen.getByRole('button', { name: 'Job 42' }).focus() })
    await user.tab()
    expect(screen.getByRole('button', { name: CONVERSATION_COPY.item.options('Job 42') })).toHaveFocus()
    await user.keyboard('{Enter}')
    expect(await screen.findByRole('menuitem', { name: CONVERSATION_COPY.item.rename })).toBeVisible()

    expect(harness.gateway.methods()).not.toContain('load')
  })

  // The slide animation is the only preview; a native tooltip would duplicate it.
  it('shows no native tooltip on a long title', () => {
    const harness = renderSidebar()
    const title = 'Low-IPC Network Test with a very long conversation title'
    harness.emit(anEvent.listed([aConversation('a', 9, title)]))

    expect(screen.getByRole('button', { name: title })).not.toHaveAttribute('title')
  })

  it('slides far enough to clear the trigger gap and the fade', () => {
    renderSidebar()
    const row = itemFor('Job 42')
    const viewport = row.querySelector<HTMLElement>('.conversation-title-viewport')!
    const text = row.querySelector<HTMLElement>('.conversation-title-text')!
    viewport.style.paddingRight = '24px'
    viewport.style.setProperty('--title-fade', '16px')
    Object.defineProperty(viewport, 'clientWidth', { configurable: true, value: 200 })
    Object.defineProperty(text, 'scrollWidth', { configurable: true, value: 300 })

    fireEvent.mouseEnter(row)

    expect(text.style.getPropertyValue('--title-slide-distance')).toBe('140px')
  })

  it('moves overflowing titles at the same speed regardless of their length', () => {
    renderSidebar()

    const durations = [
      { row: itemFor('Job 42'), width: 180 },
      { row: itemFor(CONVERSATION_COPY.untitled), width: 340 },
    ].map(({ row, width }) => {
      const viewport = row.querySelector<HTMLElement>('.conversation-title-viewport')!
      const text = row.querySelector<HTMLElement>('.conversation-title-text')!
      viewport.style.paddingRight = '0px'
      Object.defineProperty(viewport, 'clientWidth', { configurable: true, value: 100 })
      Object.defineProperty(text, 'scrollWidth', { configurable: true, value: width })

      fireEvent.mouseEnter(row)
      return parseFloat(text.style.getPropertyValue('--title-slide-duration'))
    })

    expect(durations).toEqual([2.75, 6.75])
  })

  it('rests at each end of the title for half a second before reversing', () => {
    renderSidebar()
    const row = itemFor('Job 42')
    const viewport = row.querySelector<HTMLElement>('.conversation-title-viewport')!
    const text = row.querySelector<HTMLElement>('.conversation-title-text')!
    viewport.style.paddingRight = '0px'
    Object.defineProperty(viewport, 'clientWidth', { configurable: true, value: 100 })
    Object.defineProperty(text, 'scrollWidth', { configurable: true, value: 120 })

    fireEvent.mouseEnter(row)

    // The 0.5s of travel is bracketed by 0.375s holds, doubled at each end by `alternate`.
    expect(text.style.getPropertyValue('--title-slide-duration')).toBe('1.25s')
    expect(text.style.getPropertyValue('--title-slide-easing')).toBe('linear(0, 0 30%, 1 70%, 1)')
  })

  // FR-CONV-006: the indeterminate state is real, not a checked/unchecked approximation.
  it('reports a partial selection as indeterminate on the select-all control', async () => {
    renderSidebar()
    const user = userEvent.setup()
    await enterSelectionMode(user)
    const selectAll = screen.getByRole('checkbox', { name: CONVERSATION_COPY.bulk.selectAll })

    await user.click(
      within(itemFor('Job 42')).getByRole('checkbox', {
        name: CONVERSATION_COPY.item.select('Job 42'),
      }),
    )

    expect(selectAll).toHaveAttribute('aria-checked', 'mixed')
  })

  it('hides the bulk bar outside selection mode and shows the count once something is selected', async () => {
    renderSidebar()
    const user = userEvent.setup()

    expect(screen.queryByRole('button', { name: CONVERSATION_COPY.bulk.action })).not.toBeInTheDocument()
    await enterSelectionMode(user)
    expect(screen.getByRole('button', { name: CONVERSATION_COPY.bulk.action })).toBeDisabled()
    await user.click(screen.getByRole('checkbox', { name: CONVERSATION_COPY.bulk.selectAll }))

    expect(screen.getByText(CONVERSATION_COPY.bulk.selected(2))).toBeInTheDocument()
    expect(screen.getByRole('button', { name: CONVERSATION_COPY.bulk.action })).toBeEnabled()
  })

  it('keeps a double-digit selection count visible above the full-width delete action', () => {
    render(
      <BulkDeleteBar
        count={12}
        inFlight={false}
        selectionState="partial"
        onToggleSelectAll={() => {}}
        onClear={() => {}}
        onDelete={() => {}}
      />,
    )

    const count = screen.getByText(CONVERSATION_COPY.bulk.selected(12))
    expect(count).toHaveClass('whitespace-nowrap', 'tabular-nums', 'me-auto')
    expect(screen.getByRole('button', { name: CONVERSATION_COPY.bulk.clear })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: CONVERSATION_COPY.bulk.action })).toHaveClass('w-full')
  })

  // FR-CONV-019: the transient error stays put instead of expiring with a toast.
  it('shows an unavailable-history notice in place', () => {
    const harness = renderSidebar()

    harness.emit(anEvent.error('conversation_history_unavailable', 'History is down'))

    expect(screen.getByRole('status')).toHaveTextContent('History is down')
  })

  // XMGPLAT-12310: a reply left running in one conversation is visible from any other.
  it('marks a conversation whose reply is still running until it ends', async () => {
    const harness = renderSidebar()
    const reply = (kind: 'progress' | 'ended') => {
      act(() => {
        harness.gateway.emitReply({ kind, id: id('a') })
      })
    }

    reply('progress')

    const indicator = screen.getByRole('status', { name: CONVERSATION_COPY.item.running })
    expect(indicator.closest('li')).toHaveTextContent('Job 42')
    expect(screen.getAllByRole('status')).toHaveLength(1)
    expect((await axe(harness.view.container)).violations.map((violation) => violation.id)).toEqual([])

    reply('ended')

    expect(screen.queryByRole('status')).not.toBeInTheDocument()
  })

  // NFR-A11Y-002.
  it('has no axe violations', async () => {
    const { view } = renderSidebar()

    const results = await axe(view.container)

    expect(results.violations.map((violation) => violation.id)).toEqual([])
  })
})
