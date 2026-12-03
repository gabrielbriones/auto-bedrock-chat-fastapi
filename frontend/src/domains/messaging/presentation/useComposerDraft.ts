import { useLayoutEffect, useRef, useState, type FormEvent, type KeyboardEvent, type RefObject } from 'react'

import { MESSAGING_COPY } from '@/shared/copy/messaging'

import {
  activeSlashCommand,
  buildSlashCommand,
  freeTextParameter,
  initialValues,
  missingParameters,
  parameterFields,
  type BuiltinCommand,
  type SlashCommandOption,
  type SlashCommandValues,
} from '@/domains/messaging/domain/slash-command'
import {
  useSlashCommandMenu,
  type ComposerCommands,
  type SlashCommandMenuState,
} from '@/domains/messaging/presentation/useSlashCommandMenu'
import { builtinOf, unshadowedSkills } from '@/domains/messaging/presentation/builtin-commands'

const { slashMenu: COPY } = MESSAGING_COPY.composer

/** A chosen skill and the values filled in for its parameter fields. */
export type SkillDraft = {
  readonly option: SlashCommandOption
  readonly values: SlashCommandValues
}

/** With a skill chosen the textarea holds its free text, or is hidden or read-only when it takes none. */
export type TextareaMode = 'text' | 'hidden' | 'readonly'

export type ComposerDraft = {
  readonly menu: SlashCommandMenuState
  readonly skill: SkillDraft | null
  readonly ready: boolean
  readonly textareaMode: TextareaMode
  /** Replaces the default placeholder while a skill is chosen. */
  readonly placeholder: string | null
  readonly change: (text: string) => void
  readonly setValue: (name: string, value: string) => void
  readonly cancelSkill: () => void
  readonly helpOpen: boolean
  readonly closeHelp: () => void
  readonly handleKey: (event: KeyboardEvent<HTMLTextAreaElement>) => boolean
  readonly submit: (event: FormEvent) => void
}

type DraftDeps = {
  readonly value: string
  readonly locked: boolean
  readonly commands: ComposerCommands | undefined
  readonly field: RefObject<HTMLTextAreaElement | null>
  readonly onChange: (text: string) => void
  readonly onSend: (text: string) => void
  readonly epoch: number
}

const NO_OPTIONS: readonly SlashCommandOption[] = []

const textareaModeOf = (skill: SkillDraft | null): TextareaMode => {
  if (skill === null || freeTextParameter(skill.option) !== null) {
    return 'text'
  }
  return parameterFields(skill.option).length > 0 ? 'hidden' : 'readonly'
}

const placeholderOf = (skill: SkillDraft | null): string | null => {
  if (skill === null) {
    return null
  }
  const freeText = freeTextParameter(skill.option)
  if (freeText === null) {
    return COPY.run(skill.option.name)
  }
  return freeText.placeholder || freeText.label || COPY.details
}

// The textarea re-renders (shown again, or emptied) before it can take focus.
const focusLater = (field: RefObject<HTMLTextAreaElement | null>) => requestAnimationFrame(() => field.current?.focus())

// The chosen skill belongs to the draft it was chosen for; replacing the draft from outside drops it.
const useChosenSkill = (epoch: number) => {
  const [skill, setSkill] = useState<SkillDraft | null>(null)
  const [seenEpoch, setSeenEpoch] = useState(epoch)
  if (epoch !== seenEpoch) {
    setSeenEpoch(epoch)
    setSkill(null)
  }
  return [skill, setSkill] as const
}

// An externally supplied `/name ` (e.g. a preset button) opens that skill's fields, as typing it would.
const useStartExternalSkill = ({ value, epoch, skills, start }: {
  readonly value: string
  readonly epoch: number
  readonly skills: readonly SlashCommandOption[]
  readonly start: (option: SlashCommandOption) => void
}) => {
  const handledEpoch = useRef(epoch)
  // Layout effect: the state change lands before paint, so the raw `/name ` text never shows.
  useLayoutEffect(() => {
    if (handledEpoch.current === epoch) {
      return
    }
    handledEpoch.current = epoch
    const typed = activeSlashCommand(value, skills)
    if (typed !== null && value === `/${typed.name} `) {
      start(typed)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [epoch])
}

// `/clear` and `/help` run in the browser and are never sent, so they work with or without skills.
const useBuiltinCommands = (
  commands: ComposerCommands | undefined,
  onChange: (text: string) => void,
  field: RefObject<HTMLTextAreaElement | null>,
) => {
  const [helpOpen, setHelpOpen] = useState(false)
  const run = (name: BuiltinCommand) => {
    onChange('')
    setHelpOpen(name === 'help')
    if (name === 'clear') {
      commands?.onClear?.()
    }
    focusLater(field)
  }
  // True when the whole draft was a built-in, now run.
  const runTyped = (text: string): boolean => {
    const name = builtinOf(text, commands?.onClear !== undefined)
    if (name !== null) {
      run(name)
    }
    return name !== null
  }
  return { helpOpen, closeHelp: () => setHelpOpen(false), run, runTyped }
}

type DraftKeyDeps = {
  readonly menu: SlashCommandMenuState
  readonly builtins: ReturnType<typeof useBuiltinCommands>
  readonly hasSkill: boolean
  readonly empty: boolean
  readonly cancelSkill: () => void
}

// Escape closes the help, then a chosen skill; Backspace on an empty draft removes the skill.
const handleDraftKey = (event: KeyboardEvent<HTMLTextAreaElement>, deps: DraftKeyDeps): boolean => {
  const { menu, builtins, hasSkill, empty, cancelSkill } = deps
  if (menu.handleKey(event)) {
    return true
  }
  if (builtins.helpOpen && event.key === 'Escape') {
    event.preventDefault()
    builtins.closeHelp()
    return true
  }
  if (!hasSkill || !(event.key === 'Escape' || (event.key === 'Backspace' && empty))) {
    return false
  }
  event.preventDefault()
  cancelSkill()
  return true
}

/**
 * The composer's draft: plain text, or a chosen skill whose parameters are filled in fields and
 * sent as `/name key=value ...` (the textarea then holds the skill's free text, if it takes any).
 */
export const useComposerDraft = ({ value, locked, commands, field, onChange, onSend, epoch }: DraftDeps): ComposerDraft => {
  const [skill, setSkill] = useChosenSkill(epoch)
  const start = (option: SlashCommandOption) => {
    onChange(freeTextParameter(option)?.defaultValue ?? '')
    setSkill({ option, values: initialValues(option) })
    focusLater(field)
  }
  const cancelSkill = () => {
    setSkill(null)
    focusLater(field)
  }
  const skills = unshadowedSkills(commands?.options ?? NO_OPTIONS)
  useStartExternalSkill({ value, epoch, skills, start })
  const builtins = useBuiltinCommands(commands, onChange, field)
  const choose = (option: SlashCommandOption) => (option.builtin === undefined ? start(option) : builtins.run(option.builtin))
  const menu = useSlashCommandMenu(skill === null ? value : '', commands, choose)
  const ready = skill === null ? value.trim() !== '' : missingParameters(skill.option, skill.values, value).length === 0

  return {
    menu,
    skill,
    ready,
    textareaMode: textareaModeOf(skill),
    placeholder: placeholderOf(skill),
    change: (text) => {
      const typed = skill === null ? activeSlashCommand(text, skills) : null
      return typed !== null && text === `/${typed.name} ` ? start(typed) : onChange(text)
    },
    setValue: (name, next) => setSkill((current) => current && { ...current, values: { ...current.values, [name]: next } }),
    cancelSkill,
    helpOpen: builtins.helpOpen,
    closeHelp: builtins.closeHelp,
    handleKey: (event) =>
      handleDraftKey(event, { menu, builtins, hasSkill: skill !== null, empty: value === '', cancelSkill }),
    submit: (event) => {
      event.preventDefault()
      if (locked || !ready || (skill === null && builtins.runTyped(value))) {
        return
      }
      onSend(skill === null ? value : buildSlashCommand(skill.option, skill.values, value))
      builtins.closeHelp()
      setSkill(null)
      field.current?.focus()
    },
  }
}
