import { XIcon } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { MESSAGING_COPY } from '@/shared/copy/messaging'

import type { SlashCommandOption } from '@/domains/messaging/domain/slash-command'
import { builtinsFor, unshadowedSkills } from '@/domains/messaging/presentation/builtin-commands'
import type { ComposerCommands } from '@/domains/messaging/presentation/useSlashCommandMenu'

const { help: COPY } = MESSAGING_COPY.composer.slashMenu

function CommandRow({ option }: { readonly option: SlashCommandOption }) {
  return (
    <li className="flex flex-col gap-0.5 px-2 py-1.5 text-sm">
      <span className="flex min-w-0 items-baseline gap-2">
        <span className="font-mono font-medium">/{option.name}</span>
        <span className="truncate text-muted-foreground">{option.title}</span>
      </span>
      {option.description !== '' && <span className="text-xs text-muted-foreground">{option.description}</span>}
      <span className="truncate font-mono text-xs text-muted-foreground">{option.usage}</span>
    </li>
  )
}

function CommandSection({ heading, options, empty }: {
  readonly heading: string
  readonly options: readonly SlashCommandOption[]
  readonly empty?: string
}) {
  return (
    <section>
      <h3 className="px-2 pb-1 pt-2 text-xs font-semibold uppercase tracking-wide text-muted-foreground">{heading}</h3>
      {options.length === 0 ? (
        <p className="px-2 text-sm text-muted-foreground">{empty}</p>
      ) : (
        <ul>
          {options.map((option) => (
            <CommandRow key={option.name} option={option} />
          ))}
        </ul>
      )}
    </section>
  )
}

export type SlashCommandHelpProps = {
  readonly commands: ComposerCommands | undefined
  readonly onClose: () => void
}

// What `/help` shows above the composer: every command grouped, with its usage.
export function SlashCommandHelp({ commands, onClose }: SlashCommandHelpProps) {
  const builtins = builtinsFor(commands?.onClear !== undefined)
  const skills = unshadowedSkills(commands?.options ?? [])
  return (
    <div
      role="region"
      aria-label={COPY.label}
      className="absolute inset-x-0 bottom-full z-20 mb-2 max-h-80 overflow-auto rounded-xl border border-border bg-popover p-2 text-popover-foreground shadow-lg"
    >
      <div className="flex items-center justify-between gap-2 px-2">
        <h2 className="text-sm font-semibold">{COPY.heading}</h2>
        <Button type="button" variant="ghost" size="icon" className="size-7" aria-label={COPY.close} onClick={onClose}>
          <XIcon className="size-4" aria-hidden="true" />
        </Button>
      </div>
      <p className="px-2 pb-1 text-xs text-muted-foreground">{COPY.tip}</p>
      <CommandSection heading={COPY.builtinsHeading} options={builtins} />
      <CommandSection heading={COPY.skillsHeading} options={skills} empty={COPY.noSkills} />
    </div>
  )
}
