import { useId, useState, type ReactNode } from 'react'
import { ChevronDown } from 'lucide-react'
import { cn } from '../lib/utils'

/** React 18 has no typed `inert` prop; an empty-string attribute works at runtime. */
export function inertProps(inert: boolean): Record<string, string> {
  return inert ? { inert: '' } : {}
}

export function Label({ children, hint, htmlFor }: { children: ReactNode; hint?: ReactNode; htmlFor?: string }) {
  return (
    <div className="mb-2 flex items-center justify-between gap-2">
      <label htmlFor={htmlFor} className="text-[12px] font-medium tracking-wide text-white/55">
        {children}
      </label>
      {hint && <span className="text-[11px] text-white/35 tabular-nums">{hint}</span>}
    </div>
  )
}

export function Tooltip({ content, children, side = 'top' }: { content: ReactNode; children: ReactNode; side?: 'top' | 'bottom' }) {
  return (
    <span className="group/tt relative inline-flex">
      {children}
      <span
        role="tooltip"
        className={cn(
          'pointer-events-none absolute left-1/2 z-50 w-max max-w-[240px] -translate-x-1/2 rounded-lg border border-white/10 bg-[#1b1b1f] px-2.5 py-1.5 text-[11.5px] leading-snug font-normal text-white/80 opacity-0 shadow-xl shadow-black/50 transition duration-150 group-focus-within/tt:opacity-100 group-hover/tt:opacity-100',
          side === 'top' ? 'bottom-full mb-2 translate-y-1 group-hover/tt:translate-y-0' : 'top-full mt-2 -translate-y-1 group-hover/tt:translate-y-0',
        )}
      >
        {content}
      </span>
    </span>
  )
}

export function Switch({
  checked,
  onChange,
  label,
  id,
}: {
  checked: boolean
  onChange: (v: boolean) => void
  label: string
  id?: string
}) {
  return (
    <button
      id={id}
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      onClick={() => onChange(!checked)}
      className={cn(
        'relative inline-flex h-[22px] w-[38px] shrink-0 items-center rounded-full border transition-colors duration-200',
        checked ? 'border-accent/60 bg-accent' : 'border-white/10 bg-white/[0.08] hover:bg-white/[0.12]',
      )}
    >
      <span
        className={cn(
          'inline-block size-4 rounded-full shadow transition-transform duration-200',
          checked ? 'translate-x-[18px] bg-accent-ink' : 'translate-x-[2px] bg-white/80',
        )}
      />
    </button>
  )
}

export interface SegmentOption<T extends string | number> {
  value: T
  label: ReactNode
  title?: string
}

export function Segmented<T extends string | number>({
  value,
  options,
  onChange,
  ariaLabel,
  size = 'md',
}: {
  value: T
  options: SegmentOption<T>[]
  onChange: (v: T) => void
  ariaLabel: string
  size?: 'sm' | 'md'
}) {
  return (
    <div role="radiogroup" aria-label={ariaLabel} className="flex rounded-xl border border-white/[0.07] bg-white/[0.03] p-1">
      {options.map((o) => {
        const active = o.value === value
        return (
          <button
            key={String(o.value)}
            type="button"
            role="radio"
            aria-checked={active}
            title={o.title}
            onClick={() => onChange(o.value)}
            className={cn(
              'flex-1 rounded-lg font-medium transition-all duration-150',
              size === 'sm' ? 'h-7 px-2 text-[12px]' : 'h-8 px-2.5 text-[13px]',
              active ? 'bg-white/[0.11] text-white shadow-sm shadow-black/40' : 'text-white/45 hover:bg-white/[0.04] hover:text-white/80',
            )}
          >
            {o.label}
          </button>
        )
      })}
    </div>
  )
}

export function Collapsible({
  title,
  icon,
  defaultOpen = false,
  badge,
  children,
}: {
  title: string
  icon?: ReactNode
  defaultOpen?: boolean
  badge?: ReactNode
  children: ReactNode
}) {
  const [open, setOpen] = useState(defaultOpen)
  const id = useId()
  return (
    <div className="rounded-2xl border border-white/[0.07] bg-white/[0.02]">
      <button
        type="button"
        aria-expanded={open}
        aria-controls={id}
        onClick={() => setOpen((o) => !o)}
        className="flex w-full items-center gap-2.5 rounded-2xl px-4 py-3 text-left text-[13px] font-medium text-white/75 transition hover:text-white"
      >
        {icon && <span className="text-white/40">{icon}</span>}
        <span className="flex-1">{title}</span>
        {badge}
        <ChevronDown className={cn('size-4 text-white/35 transition-transform duration-200', open && 'rotate-180')} />
      </button>
      <div
        id={id}
        className={cn('grid transition-[grid-template-rows] duration-250 ease-out', open ? 'grid-rows-[1fr]' : 'grid-rows-[0fr]')}
      >
        <div className="overflow-hidden" {...inertProps(!open)}>
          <div className="space-y-5 px-4 pt-1 pb-4">{children}</div>
        </div>
      </div>
    </div>
  )
}

export function IconButton({
  label,
  children,
  onClick,
  className,
  disabled,
  active,
}: {
  label: string
  children: ReactNode
  onClick?: (e: React.MouseEvent<HTMLButtonElement>) => void
  className?: string
  disabled?: boolean
  active?: boolean
}) {
  return (
    <button
      type="button"
      aria-label={label}
      title={label}
      disabled={disabled}
      onClick={onClick}
      className={cn(
        'inline-flex size-8 items-center justify-center rounded-lg border transition duration-150 disabled:cursor-not-allowed disabled:opacity-40',
        active
          ? 'border-accent/40 bg-accent/15 text-accent'
          : 'border-white/[0.08] bg-black/40 text-white/75 backdrop-blur hover:border-white/20 hover:bg-white/10 hover:text-white',
        className,
      )}
    >
      {children}
    </button>
  )
}
