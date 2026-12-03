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

/** The built-ins first; a skill with the same name is shadowed, since the built-in always wins. */
export const withBuiltins = (skills: readonly SlashCommandOption[]): readonly SlashCommandOption[] => [
  ...BUILTIN_COMMANDS,
  ...skills.filter((skill) => !BUILTIN_COMMANDS.some((builtin) => builtin.name === skill.name)),
]

/** The built-in a whole draft names (`/clear`, `/help`, `/?`), else `null`. */
export const builtinOf = (text: string): BuiltinCommand | null => {
  const name = BUILTIN_TEXT.exec(text.trim())?.[1]?.toLowerCase()
  if (name === undefined) {
    return null
  }
  return name === 'clear' ? 'clear' : 'help'
}
