import { ArrowUp } from 'lucide-react'
import {
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  type FormEvent,
  type KeyboardEvent,
  type ReactNode,
  type RefObject,
} from 'react'

import { Button } from '@/components/ui/button'
import { Textarea } from '@/components/ui/textarea'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import { MESSAGING_COPY } from '@/shared/copy/messaging'

import {
  composerKeyIntent,
  type ComposerAvailability,
} from '@/domains/messaging/presentation/composer-policy'
import { SkillParameterForm } from '@/domains/messaging/presentation/SkillParameterForm'
import { SlashCommandMenu } from '@/domains/messaging/presentation/SlashCommandMenu'
import { SlashCommandHelp } from '@/domains/messaging/presentation/SlashCommandHelp'
import { useComposerDraft } from '@/domains/messaging/presentation/useComposerDraft'
import type { ComposerCommands } from '@/domains/messaging/presentation/useSlashCommandMenu'

const { composer: COPY } = MESSAGING_COPY

/** FR-MSG-011: grow with the content up to here, then scroll. */
const MAX_HEIGHT_PX = 150

export type MessageComposerProps = {
  readonly value: string
  readonly availability: ComposerAvailability
  readonly awaitingResponse: boolean
  readonly onChange: (text: string) => void
  readonly onSend: (text: string) => void
  /** Controls shown beside the send button (e.g. the model picker), supplied from `src/app`. */
  readonly toolbar?: ReactNode
  /** Offered in a menu while the draft is `/` plus a partial name; none means no menu. */
  readonly commands?: ComposerCommands | undefined
  /** Bumped when `value` is replaced from outside; drops any skill chosen for the old draft. */
  readonly draftEpoch?: number
}

const autosize = (field: HTMLTextAreaElement): void => {
  // Collapsing first is what lets this shrink as well as grow: `scrollHeight` never reports less
  // than the height already set.
  field.style.height = 'auto'
  field.style.height = `${Math.min(field.scrollHeight, MAX_HEIGHT_PX)}px`
  field.style.overflowY = field.scrollHeight > MAX_HEIGHT_PX ? 'auto' : 'hidden'
}

const insertNewline = (field: HTMLTextAreaElement, onChange: (text: string) => void): void => {
  const start = field.selectionStart
  const end = field.selectionEnd

  onChange(`${field.value.slice(0, start)}\n${field.value.slice(end)}`)
  // The controlled re-render would otherwise park the caret at the end of the draft.
  requestAnimationFrame(() => field.setSelectionRange(start + 1, start + 1))
}

const useComposerField = (
  value: string,
  locked: boolean,
): RefObject<HTMLTextAreaElement | null> => {
  const field = useRef<HTMLTextAreaElement>(null)
  const wasLocked = useRef(locked)

  useLayoutEffect(() => {
    if (field.current !== null) {
      autosize(field.current)
    }
  }, [value])

  // FR-MSG-012 "on unlock, focus returns to the composer" — including the unlock a recycled (stale
  // or dropped) turn produces, which is otherwise a dead end for a keyboard user.
  useEffect(() => {
    if (wasLocked.current && !locked) {
      field.current?.focus()
    }

    wasLocked.current = locked
  }, [locked])

  return field
}

// Exposed on the parent so siblings stuck above the composer (JumpToLatestButton) clear it whatever
// its height — wrapped input, the hint line and narrow viewports all change it.
const useComposerHeightVar = () =>
  useCallback((form: HTMLFormElement | null) => {
    const host = form?.parentElement

    if (form == null || host == null || typeof ResizeObserver === 'undefined') {
      return undefined
    }

    const observer = new ResizeObserver(() => {
      host.style.setProperty('--composer-height', `${form.offsetHeight}px`)
    })
    observer.observe(form)

    return () => {
      observer.disconnect()
      host.style.removeProperty('--composer-height')
    }
  }, [])

type KeyDownDeps = {
  readonly locked: boolean
  readonly hasText: boolean
  readonly onChange: (text: string) => void
  readonly submit: (event: FormEvent) => void
}

const handleKeyDown = (
  event: KeyboardEvent<HTMLTextAreaElement>,
  { locked, hasText, onChange, submit }: KeyDownDeps,
): void => {
  const intent = composerKeyIntent(
    {
      key: event.key,
      shiftKey: event.shiftKey,
      ctrlKey: event.ctrlKey,
      metaKey: event.metaKey,
      altKey: event.altKey,
      isComposing: event.nativeEvent.isComposing,
    },
    { locked, hasText },
  )

  switch (intent) {
    case 'send':
      submit(event)
      return
    case 'newline':
      // Shift+Enter inserts one natively; Ctrl/Meta/Alt+Enter do not, so they are spliced in.
      if (!event.shiftKey) {
        event.preventDefault()
        insertNewline(event.currentTarget, onChange)
      }
      return
    case 'ignore':
      event.preventDefault()
      return
    case 'pass':
  }
}

function SendButton({ disabled }: { readonly disabled: boolean }) {
  return (
    <Tooltip>
      <TooltipTrigger
        render={
          <Button
            type="submit"
            size="icon"
            disabled={disabled}
            aria-label={COPY.send}
            className="size-9 shrink-0 rounded-lg shadow-sm disabled:bg-muted disabled:text-muted-foreground disabled:opacity-100"
          />
        }
      >
        <ArrowUp className="size-5" aria-hidden="true" />
      </TooltipTrigger>
      <TooltipContent>{COPY.send}</TooltipContent>
    </Tooltip>
  )
}

function ComposerHint({ id, availability }: { readonly id: string; readonly availability: ComposerAvailability }) {
  // Mid-turn the waiting placeholder already says why the composer is closed, so the footer would
  // only repeat it; it stays for assistive technology alone.
  const visible = availability.reason !== null && availability.reason !== COPY.disabled.responding

  return (
    <p id={id} className={visible ? 'mx-auto max-w-4xl px-2 pt-2 text-xs text-muted-foreground' : 'sr-only'}>
      {availability.reason ?? COPY.hint}
    </p>
  )
}

export function MessageComposer({
  value,
  availability,
  awaitingResponse,
  onChange,
  onSend,
  toolbar,
  commands,
  draftEpoch = 0,
}: MessageComposerProps) {
  const locked = !availability.enabled
  const field = useComposerField(value, locked)
  const formRef = useComposerHeightVar()
  const hintId = useId()
  const draft = useComposerDraft({ value, locked, commands, field, onChange, onSend, epoch: draftEpoch })

  return (
    // FR-SHELL-018: <main> is the only scroller, so the composer stays put by sticking to its bottom
    // edge rather than by owning a scroller of its own.
    <form ref={formRef} onSubmit={draft.submit} className="sticky bottom-0 z-10 shrink-0 bg-background px-3 pb-3 pt-2 sm:px-4 sm:pb-4">
      <div className="relative mx-auto flex max-w-4xl flex-col gap-1 rounded-xl border border-input bg-background p-2 shadow-sm transition-colors focus-within:border-ring focus-within:ring-2 focus-within:ring-ring/20 forced-colors:focus-within:outline-2 forced-colors:focus-within:outline-offset-2 forced-colors:focus-within:outline-ring dark:bg-input/30">
        <SlashCommandMenu menu={draft.menu} />
        {draft.helpOpen && !draft.menu.open && <SlashCommandHelp commands={commands} onClose={draft.closeHelp} />}
        {draft.skill !== null && (
          <SkillParameterForm skill={draft.skill} disabled={locked} onValue={draft.setValue} onCancel={draft.cancelSkill} />
        )}
        <Textarea
          ref={field}
          rows={1}
          value={value}
          disabled={locked}
          hidden={draft.textareaMode === 'hidden'}
          readOnly={draft.textareaMode === 'readonly'}
          aria-label={COPY.label}
          aria-describedby={hintId}
          {...draft.menu.fieldProps}
          placeholder={awaitingResponse ? COPY.waitingPlaceholder : (draft.placeholder ?? COPY.placeholder)}
          onChange={(event) => draft.change(event.target.value)}
          onKeyDown={(event) =>
            draft.handleKey(event) || handleKeyDown(event, { locked, hasText: draft.ready, onChange, submit: draft.submit })
          }
          className="min-h-11 max-h-[150px] min-w-0 resize-none rounded-none border-0 bg-transparent px-2 py-3 text-sm leading-5 shadow-none focus-visible:ring-0 disabled:bg-transparent dark:bg-transparent dark:disabled:bg-transparent"
        />
        <div className="flex min-w-0 items-center gap-2">
          <div className="flex min-w-0 flex-1 items-center gap-1">{toolbar}</div>
          <SendButton disabled={locked || !draft.ready} />
        </div>
      </div>
      <ComposerHint id={hintId} availability={availability} />
    </form>
  )
}
