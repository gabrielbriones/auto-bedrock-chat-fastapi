import { useEffect, useId, useRef, type KeyboardEvent } from 'react'

import { Input } from '@/components/ui/input'
import { MESSAGING_COPY } from '@/shared/copy/messaging'

import { parameterFields, type SlashCommandParameter } from '@/domains/messaging/domain/slash-command'
import type { SkillDraft } from '@/domains/messaging/presentation/useComposerDraft'

const { slashMenu: COPY } = MESSAGING_COPY.composer

const SELECT_CLASS =
  'h-8 w-full min-w-0 rounded-lg border border-input bg-transparent px-2 text-sm outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 dark:bg-input/30'

type FieldProps = {
  readonly parameter: SlashCommandParameter
  readonly value: string
  readonly disabled: boolean
  readonly onValue: (value: string) => void
  readonly onKeyDown: (event: KeyboardEvent<HTMLElement>) => void
  readonly inputRef?: (element: HTMLElement | null) => void
}

function ParameterControl({ parameter, value, disabled, onValue, onKeyDown, inputRef, id }: FieldProps & { readonly id: string }) {
  const shared = { id, disabled, onKeyDown, ref: inputRef, 'aria-required': parameter.required }

  if (parameter.inputType === 'checkbox') {
    return <input type="checkbox" {...shared} className="size-4" checked={value === 'true'} onChange={(event) => onValue(String(event.target.checked))} />
  }
  if (parameter.inputType === 'select' && parameter.options.length > 0) {
    return (
      <select {...shared} value={value} onChange={(event) => onValue(event.target.value)} className={SELECT_CLASS}>
        <option value="">{parameter.required ? COPY.choose : COPY.defaultOption}</option>
        {parameter.options.map((option) => (
          <option key={option} value={option}>
            {option}
          </option>
        ))}
      </select>
    )
  }
  return (
    <Input
      {...shared}
      type={parameter.inputType === 'number' ? 'number' : 'text'}
      {...(parameter.inputType === 'number' ? { step: 'any' } : {})}
      value={value}
      placeholder={parameter.label || parameter.name}
      onChange={(event) => onValue(event.target.value)}
      className="h-7 w-[22rem] min-w-0 max-w-full rounded-md border-0 bg-foreground/10 px-2 text-sm shadow-none focus-visible:ring-1 focus-visible:ring-ring/50 dark:bg-foreground/10"
    />
  )
}

function ParameterField(props: FieldProps) {
  const id = useId()
  const { parameter } = props

  return (
    <div className="flex min-w-0 items-center gap-2">
      <label htmlFor={id} className={parameter.inputType === 'checkbox' ? 'text-xs font-medium text-muted-foreground' : 'sr-only'}>
        {parameter.label || parameter.name}
      </label>
      <ParameterControl {...props} id={id} />
    </div>
  )
}

export type SkillParameterFormProps = {
  readonly skill: SkillDraft
  readonly disabled: boolean
  readonly onValue: (name: string, value: string) => void
  readonly onCancel: () => void
}

// The chosen skill as a chip plus one field per parameter; Enter in a field sends (the form's
// submit), Escape drops the skill.
export function SkillParameterForm({ skill, disabled, onValue, onCancel }: SkillParameterFormProps) {
  const fields = parameterFields(skill.option)
  const first = useRef<HTMLElement | null>(null)
  const onKeyDown = (event: KeyboardEvent<HTMLElement>) => {
    const emptyFirstInput =
      event.key === 'Backspace' &&
      event.currentTarget === first.current &&
      event.currentTarget instanceof HTMLInputElement &&
      event.currentTarget.value === ''
    if (event.key === 'Escape' || emptyFirstInput) {
      event.preventDefault()
      onCancel()
    }
  }

  useEffect(() => {
    first.current?.focus()
  }, [skill.option.name])

  return (
    <div role="group" aria-label={COPY.parameters(skill.option.name)} className="flex min-w-0 items-center gap-3 px-2 pt-1">
      <span className="shrink-0 font-mono text-xs font-semibold text-blue-600 dark:text-blue-400">/{skill.option.name}</span>
      {fields.length > 0 && (
        <div className="flex min-w-0 flex-1 items-center gap-3">
          {fields.map((parameter, index) => (
            <ParameterField
              key={parameter.name}
              parameter={parameter}
              value={skill.values[parameter.name] ?? ''}
              disabled={disabled}
              onValue={(value) => onValue(parameter.name, value)}
              onKeyDown={onKeyDown}
              {...(index === 0 ? { inputRef: (element: HTMLElement | null) => { first.current = element } } : {})}
            />
          ))}
        </div>
      )}
    </div>
  )
}
