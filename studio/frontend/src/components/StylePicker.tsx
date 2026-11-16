import { useEffect, useId, useRef, useState } from 'react'
import { Check, ChevronDown, Clapperboard } from 'lucide-react'
import type { StyleOption } from '../api'
import { cn } from '../lib/utils'
import { useClickOutside } from './JobControls'
import { Tooltip } from './ui'

interface Props {
  value: string
  options: StyleOption[]
  disabled: boolean
  onChange: (id: string) => void
}

/**
 * Director style for the prompt enhancer: a compact trigger with a listbox of styles and descriptions.
 * The listbox spans the nearest positioned ancestor, so render it inside a `relative` row.
 */
export function StylePicker({ value, options, disabled, onChange }: Props) {
  const [open, setOpen] = useState(false)
  const [active, setActive] = useState(0)
  const listRef = useRef<HTMLDivElement>(null)
  const triggerRef = useRef<HTMLButtonElement>(null)
  const listId = useId()
  const close = () => setOpen(false)
  const wrapRef = useClickOutside(open, close)
  const current = options.find((o) => o.id === value) ?? options[0]

  useEffect(() => {
    if (disabled) setOpen(false)
  }, [disabled])

  useEffect(() => {
    if (!open) return
    setActive(Math.max(0, options.findIndex((o) => o.id === value)))
    requestAnimationFrame(() => listRef.current?.focus())
  }, [open, options, value])

  const choose = (i: number) => {
    const o = options[i]
    if (o) onChange(o.id)
    setOpen(false)
    triggerRef.current?.focus()
  }

  const onListKey = (e: React.KeyboardEvent<HTMLDivElement>) => {
    if (e.key === 'ArrowDown') setActive((a) => (a + 1) % options.length)
    else if (e.key === 'ArrowUp') setActive((a) => (a - 1 + options.length) % options.length)
    else if (e.key === 'Home') setActive(0)
    else if (e.key === 'End') setActive(options.length - 1)
    else if (e.key === 'Enter' || e.key === ' ') choose(active)
    else if (e.key === 'Tab') {
      setOpen(false)
      return
    } else return
    e.preventDefault()
  }

  const trigger = (
    <button
      ref={triggerRef}
      type="button"
      disabled={disabled}
      aria-haspopup="listbox"
      aria-expanded={open}
      aria-controls={open ? listId : undefined}
      aria-label={`Director style: ${current?.label ?? 'default'}${disabled ? ' (turn on Enhance to use)' : ''}`}
      onClick={() => setOpen((o) => !o)}
      onKeyDown={(e) => {
        if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
          e.preventDefault()
          setOpen(true)
        }
      }}
      className={cn(
        'inline-flex h-7 max-w-[188px] items-center gap-1 rounded-lg border px-2 text-[12px] font-medium transition touch:h-10 touch:px-2.5',
        disabled
          ? 'cursor-not-allowed border-white/[0.05] bg-transparent text-white/25'
          : open
            ? 'border-white/20 bg-white/[0.08] text-white'
            : 'border-white/[0.08] bg-white/[0.03] text-white/75 hover:border-white/15 hover:bg-white/[0.06] hover:text-white',
      )}
    >
      <Clapperboard className={cn('size-3.5 shrink-0', disabled ? 'text-white/25' : value === 'none' ? 'text-white/45' : 'text-accent')} />
      <span className="truncate">{current?.label ?? 'Style'}</span>
      <ChevronDown className={cn('size-3 shrink-0 opacity-60 transition-transform', open && 'rotate-180')} />
    </button>
  )

  return (
    <div ref={wrapRef}>
      {disabled ? (
        <Tooltip side="bottom" align="end" content="Turn on Enhance to apply a director style">
          {trigger}
        </Tooltip>
      ) : (
        trigger
      )}
      {open && (
        <div
          ref={listRef}
          id={listId}
          role="listbox"
          tabIndex={-1}
          aria-label="Director style"
          aria-activedescendant={`${listId}-${active}`}
          onKeyDown={onListKey}
          className="toast-in absolute inset-x-0 top-full z-50 mt-1.5 overflow-hidden rounded-xl border border-white/10 bg-[#18181b]/98 p-1 shadow-2xl shadow-black/70 backdrop-blur outline-none"
        >
          <div className="px-2.5 pt-1.5 pb-1 text-[10.5px] font-medium tracking-wide text-white/35 uppercase">Director style</div>
          {options.map((o, i) => {
            const selected = o.id === value
            return (
              <div
                key={o.id}
                id={`${listId}-${i}`}
                role="option"
                aria-selected={selected}
                onMouseEnter={() => setActive(i)}
                onMouseDown={(e) => e.preventDefault()}
                onClick={() => choose(i)}
                className={cn(
                  'flex cursor-pointer items-start gap-2 rounded-lg px-2.5 py-2 transition-colors touch:py-3',
                  i === active ? 'bg-white/[0.08]' : 'bg-transparent',
                )}
              >
                <div className="min-w-0 flex-1">
                  <div className={cn('text-[13px] font-medium', selected ? 'text-white' : 'text-white/80')}>{o.label}</div>
                  {o.description && <div className="mt-0.5 text-[11.5px] leading-snug text-white/40">{o.description}</div>}
                </div>
                {selected && <Check className="mt-0.5 size-3.5 shrink-0 text-accent" />}
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}
