import { MESSAGING_COPY } from '@/shared/copy/messaging'

import type { BuiltinCommand, SlashCommandOption } from '@/domains/messaging/domain/slash-command'

const { builtins: COPY } = MESSAGING_COPY.composer.slashMenu

// Handled in the browser, so they work whether or not the server has skills, and are not skills.
export const BUILTIN_COMMANDS: readonly SlashCommandOption[] = [
  {
    name: 'clear',
    title: COPY.clear.title,
    description: COPY.clear.description,
    usage: '/clear',
    parameters: [],
    builtin: 'clear',
    aliases: [],
  },
  {
    name: 'help',
    title: COPY.help.title,
    description: COPY.help.description,
    usage: '/help',
    parameters: [],
    builtin: 'help',
    aliases: ['?'],
  },
]

const BUILTIN_TEXT = /^\/(clear|help|\?)\s*$/i

/** The built-ins the composer can run; `/clear` needs a way to start a new conversation. */
export const builtinsFor = (canClear: boolean): readonly SlashCommandOption[] =>
  BUILTIN_COMMANDS.filter((builtin) => canClear || builtin.builtin !== 'clear')

/** Skills whose name a built-in reserves are never offered or started, even when that built-in is off. */
export const unshadowedSkills = (skills: readonly SlashCommandOption[]): readonly SlashCommandOption[] =>
  skills.filter((skill) => !BUILTIN_COMMANDS.some((builtin) => builtin.name === skill.name))

export const withBuiltins = (skills: readonly SlashCommandOption[], canClear: boolean): readonly SlashCommandOption[] => [
  ...builtinsFor(canClear),
  ...unshadowedSkills(skills),
]

/** The built-in a whole draft names (`/clear`, `/help`, `/?`), else `null`. */
export const builtinOf = (text: string, canClear: boolean): BuiltinCommand | null => {
  const name = BUILTIN_TEXT.exec(text.trim())?.[1]?.toLowerCase()
  if (name === undefined || (name === 'clear' && !canClear)) {
    return null
  }
  return name === 'clear' ? 'clear' : 'help'
}
