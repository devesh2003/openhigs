import { useEffect, useId, useRef, useState, type ReactNode } from 'react'
import { Check, ChevronDown } from 'lucide-react'
import { cn } from '../lib/utils'

/** React 18 has no typed `inert` prop; an empty-string attribute works at runtime. */
export function inertProps(inert: boolean): Record<string, string> {
  return inert ? { inert: '' } : {}
}

const FOCUSABLE =
  'button:not([disabled]), a[href], input:not([disabled]), textarea:not([disabled]), select:not([disabled]), video[controls], [tabindex]:not([tabindex="-1"])'
const modalStack: object[] = []

/**
 * Dialog behaviour shared by stacked modals: scroll lock, initial focus (`[data-autofocus]`),
 * Tab trap, Escape for the top-most dialog only, and focus restore on close.
 */
export function useModal<T extends HTMLElement>(onClose: () => void) {
  const ref = useRef<T>(null)
  const closeRef = useRef(onClose)
  closeRef.current = onClose

  useEffect(() => {
    const token = {}
    modalStack.push(token)
    const prevFocus = document.activeElement as HTMLElement | null
    const prevOverflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    const raf = requestAnimationFrame(() => {
      const el = ref.current
      if (!el || el.contains(document.activeElement)) return
      ;(el.querySelector<HTMLElement>('[data-autofocus]') ?? el).focus({ preventScroll: true })
    })
    const onKey = (e: KeyboardEvent) => {
      if (modalStack[modalStack.length - 1] !== token || e.defaultPrevented) return
      const el = ref.current
      if (e.key === 'Escape') {
        e.preventDefault()
        closeRef.current()
      } else if (e.key === 'Tab' && el) {
        const focusables = Array.from(el.querySelectorAll<HTMLElement>(FOCUSABLE)).filter((n) => n.getClientRects().length > 0)
        if (!focusables.length) return
        const first = focusables[0]
        const last = focusables[focusables.length - 1]
        const inside = el.contains(document.activeElement)
        if (e.shiftKey && (!inside || document.activeElement === first)) {
          e.preventDefault()
          last.focus()
        } else if (!e.shiftKey && (!inside || document.activeElement === last)) {
          e.preventDefault()
          first.focus()
        }
      }
    }
    window.addEventListener('keydown', onKey)
    return () => {
      cancelAnimationFrame(raf)
      window.removeEventListener('keydown', onKey)
      const i = modalStack.indexOf(token)
      if (i >= 0) modalStack.splice(i, 1)
      document.body.style.overflow = prevOverflow
      prevFocus?.focus?.({ preventScroll: true })
    }
  }, [])

  return ref
}

/** Visual checkbox; pair it with a control that carries the checked state for assistive tech. */
export function CheckMark({ checked, className }: { checked: boolean; className?: string }) {
  return (
    <span
      aria-hidden
      className={cn(
        'flex size-[18px] shrink-0 items-center justify-center rounded-[5px] border transition-colors',
        checked ? 'border-accent bg-accent text-accent-ink' : 'border-white/30 bg-black/40 text-transparent',
        className,
      )}
    >
      <Check className="size-3" strokeWidth={3} />
    </span>
  )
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

export function Tooltip({
  content,
  children,
  side = 'top',
  align = 'center',
}: {
  content: ReactNode
  children: ReactNode
  side?: 'top' | 'bottom'
  /** `end` anchors the bubble to the trigger's right edge (for triggers near a container edge). */
  align?: 'center' | 'end'
}) {
  return (
    <span className="group/tt relative inline-flex">
      {children}
      <span
        role="tooltip"
        className={cn(
          'pointer-events-none absolute z-50 w-max max-w-[240px] rounded-lg border border-white/10 bg-[#1b1b1f] px-2.5 py-1.5 text-[11.5px] leading-snug font-normal text-white/80 opacity-0 shadow-xl shadow-black/50 transition duration-150 group-focus-within/tt:opacity-100 group-hover/tt:opacity-100',
          align === 'center' ? 'left-1/2 -translate-x-1/2' : 'right-0',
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
        'relative inline-flex h-[22px] w-[38px] shrink-0 items-center rounded-full border transition-colors duration-200 touch:before:absolute touch:before:-inset-x-1 touch:before:-inset-y-2.5',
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
              'flex-1 rounded-lg font-medium transition-all duration-150 touch:h-auto touch:min-h-10 touch:py-1 touch:leading-tight',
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
        'inline-flex size-8 items-center justify-center rounded-lg border transition duration-150 disabled:cursor-not-allowed disabled:opacity-40 touch:size-10',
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
