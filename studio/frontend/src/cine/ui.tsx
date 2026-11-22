import { useCallback, useEffect, useState, type ButtonHTMLAttributes, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { Loader2, RotateCcw, X } from 'lucide-react'
import { DeleteButton } from '../components/JobControls'
import { useModal } from '../components/ui'
import { cn } from '../lib/utils'

/** Below this width the studio switches to the one-section-at-a-time phone layout (Tailwind `lg`). */
const MOBILE_QUERY = '(max-width: 1023.98px)'

export function useIsMobile(): boolean {
  const [mobile, setMobile] = useState(() => typeof window !== 'undefined' && window.matchMedia(MOBILE_QUERY).matches)
  useEffect(() => {
    const mq = window.matchMedia(MOBILE_QUERY)
    const on = () => setMobile(mq.matches)
    on()
    mq.addEventListener('change', on)
    return () => mq.removeEventListener('change', on)
  }, [])
  return mobile
}

/** Phone inputs stay at 16px so iOS Safari does not zoom on focus. */
export const textareaCls =
  'w-full min-w-0 rounded-lg border border-white/[0.08] bg-white/[0.03] px-2.5 text-[12.5px] text-white/85 outline-none transition placeholder:text-white/25 hover:border-white/15 focus:border-accent/50 disabled:opacity-40 max-lg:text-base'

export const inputCls = `h-8 max-lg:h-10 ${textareaCls}`

type BtnVariant = 'primary' | 'subtle' | 'ghost' | 'danger'

export function Btn({
  variant = 'subtle',
  size = 'md',
  icon,
  busy,
  className,
  children,
  disabled,
  ...rest
}: ButtonHTMLAttributes<HTMLButtonElement> & { variant?: BtnVariant; size?: 'sm' | 'md'; icon?: ReactNode; busy?: boolean }) {
  return (
    <button
      type="button"
      disabled={disabled || busy}
      className={cn(
        'inline-flex shrink-0 items-center justify-center gap-1.5 rounded-lg border font-medium whitespace-nowrap transition disabled:cursor-not-allowed disabled:opacity-40',
        size === 'sm' ? 'h-7 px-2 text-[11.5px] max-lg:h-9 max-lg:px-2.5 max-lg:text-[12.5px]' : 'h-8 px-2.5 text-[12.5px] max-lg:h-10 max-lg:px-3 max-lg:text-[13px]',
        variant === 'primary' && 'border-accent/60 bg-accent font-semibold text-accent-ink hover:bg-accent-hover',
        variant === 'subtle' && 'border-white/[0.08] bg-white/[0.04] text-white/80 hover:border-white/15 hover:bg-white/[0.08] hover:text-white',
        variant === 'ghost' && 'border-transparent text-white/55 hover:bg-white/[0.06] hover:text-white',
        variant === 'danger' && 'border-white/[0.08] bg-white/[0.04] text-white/70 hover:border-rose-400/40 hover:bg-rose-500/15 hover:text-rose-200',
        className,
      )}
      {...rest}
    >
      {busy ? <Loader2 className="size-3.5 animate-spin" /> : icon}
      {children}
    </button>
  )
}

export function Badge({ className, children, title }: { className?: string; children: ReactNode; title?: string }) {
  return (
    <span
      title={title}
      className={cn('inline-flex h-[18px] shrink-0 items-center gap-1 rounded-md border px-1.5 text-[10.5px] font-medium whitespace-nowrap tabular-nums', className)}
    >
      {children}
    </span>
  )
}

/** Labelled control row with an optional override marker and reset action. */
export function Field({
  label,
  hint,
  overridden,
  resetLabel = 'Reset to project',
  onReset,
  children,
  className,
}: {
  label: ReactNode
  hint?: ReactNode
  overridden?: boolean
  resetLabel?: string
  onReset?: () => void
  children: ReactNode
  className?: string
}) {
  return (
    <div className={cn('min-w-0', className)}>
      <div className="mb-1 flex min-h-[18px] items-center gap-1.5">
        <span className="text-[11.5px] font-medium tracking-wide text-white/50 max-lg:text-[12.5px]">{label}</span>
        {overridden && <span className="size-1.5 rounded-full bg-accent" title="Overridden at this level" aria-label="overridden" />}
        <span className="ml-auto flex items-center gap-1.5">
          {hint && <span className="text-[10.5px] text-white/35 tabular-nums">{hint}</span>}
          {overridden && onReset && (
            <button
              type="button"
              onClick={onReset}
              title={resetLabel}
              className="inline-flex items-center gap-0.5 rounded px-1 text-[10.5px] text-white/40 transition hover:bg-white/[0.06] hover:text-white/80 max-lg:-my-2 max-lg:h-8 max-lg:px-2 max-lg:text-[12px]"
            >
              <RotateCcw className="size-2.5" /> Reset
            </button>
          )}
        </span>
      </div>
      {children}
    </div>
  )
}

export interface Opt {
  value: string
  label: string
}

export function Select({
  value,
  options,
  onChange,
  ariaLabel,
  className,
  disabled,
}: {
  value: string
  options: Opt[]
  onChange: (v: string) => void
  ariaLabel: string
  className?: string
  disabled?: boolean
}) {
  const known = options.some((o) => o.value === value)
  return (
    <select
      aria-label={ariaLabel}
      value={value}
      disabled={disabled}
      onChange={(e) => onChange(e.target.value)}
      className={cn(inputCls, 'cursor-pointer appearance-none bg-[length:10px] pr-6', className)}
      style={{
        backgroundImage:
          "url(\"data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 10 6'%3E%3Cpath d='M1 1l4 4 4-4' fill='none' stroke='%23ffffff70' stroke-width='1.4'/%3E%3C/svg%3E\")",
        backgroundRepeat: 'no-repeat',
        backgroundPosition: 'right 8px center',
      }}
    >
      {!known && <option value={value}>{value || '—'}</option>}
      {options.map((o) => (
        <option key={o.value} value={o.value} className="bg-[#17171a]">
          {o.label}
        </option>
      ))}
    </select>
  )
}

/** Number input that commits on blur / Enter. Empty commits `null` when `allowEmpty`. */
export function NumberField({
  value,
  onCommit,
  min,
  max,
  step = 1,
  allowEmpty,
  placeholder,
  ariaLabel,
  className,
  disabled,
}: {
  value: number | null | undefined
  onCommit: (v: number | null) => void
  min?: number
  max?: number
  step?: number
  allowEmpty?: boolean
  placeholder?: string
  ariaLabel: string
  className?: string
  disabled?: boolean
}) {
  const [draft, setDraft] = useState(value == null ? '' : String(value))
  useEffect(() => setDraft(value == null ? '' : String(value)), [value])
  const commit = () => {
    const raw = draft.trim()
    if (!raw) {
      if (allowEmpty) {
        if (value != null) onCommit(null)
      } else setDraft(value == null ? '' : String(value))
      return
    }
    let n = Number(raw)
    if (!Number.isFinite(n)) {
      setDraft(value == null ? '' : String(value))
      return
    }
    if (min != null) n = Math.max(min, n)
    if (max != null) n = Math.min(max, n)
    setDraft(String(n))
    if (n !== value) onCommit(n)
  }
  return (
    <input
      type="number"
      inputMode="decimal"
      aria-label={ariaLabel}
      value={draft}
      min={min}
      max={max}
      step={step}
      disabled={disabled}
      placeholder={placeholder}
      onChange={(e) => setDraft(e.target.value)}
      onBlur={commit}
      onKeyDown={(e) => {
        if (e.key === 'Enter') e.currentTarget.blur()
      }}
      className={cn(inputCls, 'no-spin tabular-nums', className)}
    />
  )
}

/** Text input / textarea that commits on blur (and Enter for single-line). */
export function TextField({
  value,
  onCommit,
  placeholder,
  ariaLabel,
  multiline,
  rows = 3,
  className,
  disabled,
}: {
  value: string
  /** A promise resolving to null/undefined means the save failed: the field goes back to `value`. */
  onCommit: (v: string) => void | Promise<unknown>
  placeholder?: string
  ariaLabel: string
  multiline?: boolean
  rows?: number
  className?: string
  disabled?: boolean
}) {
  const [draft, setDraft] = useState(value)
  useEffect(() => setDraft(value), [value])
  const commit = () => {
    if (draft === value) return
    const saved = onCommit(draft)
    if (saved instanceof Promise) void saved.then((r) => r == null && setDraft(value))
  }
  if (multiline) {
    return (
      <textarea
        aria-label={ariaLabel}
        value={draft}
        rows={rows}
        disabled={disabled}
        placeholder={placeholder}
        onChange={(e) => setDraft(e.target.value)}
        onBlur={commit}
        className={cn(textareaCls, 'h-auto resize-y py-1.5 leading-relaxed', className)}
      />
    )
  }
  return (
    <input
      aria-label={ariaLabel}
      value={draft}
      disabled={disabled}
      placeholder={placeholder}
      onChange={(e) => setDraft(e.target.value)}
      onBlur={commit}
      onKeyDown={(e) => {
        if (e.key === 'Enter') e.currentTarget.blur()
        else if (e.key === 'Escape') {
          setDraft(value)
          e.currentTarget.blur()
        }
      }}
      className={cn(inputCls, className)}
    />
  )
}

/** Compact segmented control (the app's Segmented is sized for the composer). */
export function Seg<T extends string | number>({
  value,
  options,
  onChange,
  ariaLabel,
  className,
}: {
  value: T
  options: Array<{ value: T; label: ReactNode; title?: string }>
  onChange: (v: T) => void
  ariaLabel: string
  className?: string
}) {
  return (
    <div role="radiogroup" aria-label={ariaLabel} className={cn('flex h-8 rounded-lg border border-white/[0.08] bg-white/[0.03] p-0.5 max-lg:h-10', className)}>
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
              'flex-1 rounded-md px-2 text-[11.5px] font-medium whitespace-nowrap transition max-lg:text-[13px]',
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

export function SectionTitle({ children, actions, className }: { children: ReactNode; actions?: ReactNode; className?: string }) {
  return (
    <div className={cn('mb-2 flex min-h-7 items-center gap-2', className)}>
      <h3 className="text-[11px] font-semibold tracking-[0.08em] text-white/40 uppercase">{children}</h3>
      {actions && <div className="ml-auto flex items-center gap-1">{actions}</div>}
    </div>
  )
}

export function EmptyState({ icon, title, body, action, className }: { icon?: ReactNode; title: string; body?: ReactNode; action?: ReactNode; className?: string }) {
  return (
    <div className={cn('flex flex-col items-center justify-center gap-2 rounded-xl border border-dashed border-white/[0.1] bg-white/[0.015] px-4 py-8 text-center', className)}>
      {icon && <span className="flex size-9 items-center justify-center rounded-xl bg-white/[0.05] text-white/50">{icon}</span>}
      <p className="text-[13px] font-medium text-white/75">{title}</p>
      {body && <p className="max-w-xs text-[11.5px] leading-relaxed text-white/40">{body}</p>}
      {action && <div className="mt-1">{action}</div>}
    </div>
  )
}

export function ProgressBar({ value, className }: { value: number; className?: string }) {
  const pct = Math.round(Math.max(0, Math.min(1, value)) * 100)
  return (
    <div className={cn('h-1 overflow-hidden rounded-full bg-white/10', className)} role="progressbar" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100}>
      <div className="h-full rounded-full bg-accent transition-[width] duration-500" style={{ width: `${pct}%` }} />
    </div>
  )
}

export function Notes({ items, tone = 'warn' }: { items: string[]; tone?: 'warn' | 'info' }) {
  if (!items.length) return null
  return (
    <ul className={cn('space-y-1 rounded-lg border px-2.5 py-2 text-[11.5px] leading-snug', tone === 'warn' ? 'border-amber-400/20 bg-amber-400/[0.06] text-amber-100/85' : 'border-white/[0.07] bg-white/[0.02] text-white/60')}>
      {items.map((w, i) => (
        <li key={i} className="flex gap-1.5">
          <span className={cn('mt-[5px] size-1 shrink-0 rounded-full', tone === 'warn' ? 'bg-amber-300/80' : 'bg-white/40')} />
          <span className="min-w-0 break-words">{w}</span>
        </li>
      ))}
    </ul>
  )
}

export interface ConfirmRequest {
  title: string
  body: ReactNode
  confirmLabel: string
  resolve: (ok: boolean) => void
}

export function ConfirmDialog({ request }: { request: ConfirmRequest }) {
  const ref = useModal<HTMLDivElement>(() => request.resolve(false))
  return (
    <div className="fixed inset-0 z-[80] flex items-center justify-center p-4" role="presentation">
      <div className="animate-fade-in absolute inset-0 bg-black/70 backdrop-blur-sm" onClick={() => request.resolve(false)} />
      <div
        ref={ref}
        role="alertdialog"
        aria-modal="true"
        aria-labelledby="studio-confirm-title"
        tabIndex={-1}
        className="animate-pop-in relative w-full max-w-sm rounded-2xl border border-white/10 bg-[#141416] p-5 shadow-2xl shadow-black outline-none"
      >
        <h2 id="studio-confirm-title" className="text-[14px] font-semibold text-white/90">
          {request.title}
        </h2>
        <div className="mt-2 text-[12.5px] leading-relaxed text-white/60">{request.body}</div>
        <div className="mt-5 flex justify-end gap-2">
          <Btn variant="ghost" onClick={() => request.resolve(false)}>
            Cancel
          </Btn>
          <Btn variant="primary" data-autofocus onClick={() => request.resolve(true)}>
            {request.confirmLabel}
          </Btn>
        </div>
      </div>
    </div>
  )
}

/** A confirm dialog on demand: `ask` resolves true when the user confirms; render `dialog` somewhere. */
export function useConfirm(): [(req: Omit<ConfirmRequest, 'resolve'>) => Promise<boolean>, ReactNode] {
  const [req, setReq] = useState<ConfirmRequest | null>(null)
  const ask = useCallback(
    (r: Omit<ConfirmRequest, 'resolve'>) =>
      new Promise<boolean>((resolve) =>
        setReq({
          ...r,
          resolve: (ok) => {
            setReq(null)
            resolve(ok)
          },
        }),
      ),
    [],
  )
  return [ask, req ? createPortal(<ConfirmDialog request={req} />, document.body) : null]
}

/** Two-step delete that then asks once more, saying what goes with it (projects and scenes). */
export function ConfirmDelete({ title, body, onConfirm }: { title: string; body: ReactNode; onConfirm: () => void }) {
  const [ask, dialog] = useConfirm()
  return (
    <>
      <DeleteButton onConfirm={() => void ask({ title, body, confirmLabel: 'Delete' }).then((ok) => ok && onConfirm())} />
      {dialog}
    </>
  )
}

/** Phone action sheet that slides up from the bottom edge. */
export function BottomSheet({ title, onClose, children }: { title: ReactNode; onClose: () => void; children: ReactNode }) {
  const ref = useModal<HTMLDivElement>(onClose)
  return createPortal(
    <div className="fixed inset-0 z-[80] flex items-end justify-center" role="presentation">
      <div className="animate-fade-in absolute inset-0 bg-black/70 backdrop-blur-sm" onClick={onClose} />
      <div
        ref={ref}
        role="dialog"
        aria-modal="true"
        aria-label={typeof title === 'string' ? title : undefined}
        tabIndex={-1}
        className="relative max-h-[85dvh] transition-[translate] duration-200 ease-out starting:translate-y-full w-full max-w-lg overflow-y-auto rounded-t-2xl border border-b-0 border-white/10 bg-[#141416] px-3 pt-2 pb-[max(0.75rem,env(safe-area-inset-bottom))] shadow-2xl shadow-black outline-none"
      >
        <div className="mx-auto mb-1.5 h-1 w-9 rounded-full bg-white/15" aria-hidden />
        <div className="mb-2 flex min-h-10 items-center gap-2">
          <h2 className="min-w-0 flex-1 truncate text-[14px] font-semibold text-white/90">{title}</h2>
          <button type="button" onClick={onClose} aria-label="Close" className="flex size-10 items-center justify-center rounded-lg text-white/50 transition hover:bg-white/[0.06] hover:text-white">
            <X className="size-4" />
          </button>
        </div>
        {children}
      </div>
    </div>,
    document.body,
  )
}

export function SheetItem({
  icon,
  children,
  hint,
  tone,
  className,
  ...rest
}: ButtonHTMLAttributes<HTMLButtonElement> & { icon?: ReactNode; hint?: ReactNode; tone?: 'danger' | 'armed' }) {
  return (
    <button
      type="button"
      className={cn(
        'flex h-12 w-full items-center gap-3 rounded-xl px-3 text-left text-[14px] font-medium transition disabled:opacity-40',
        tone === 'armed' ? 'bg-rose-500/90 text-white' : tone === 'danger' ? 'text-rose-200/90 active:bg-rose-500/15' : 'text-white/85 active:bg-white/[0.07]',
        className,
      )}
      {...rest}
    >
      <span className="flex size-5 shrink-0 items-center justify-center text-current opacity-80">{icon}</span>
      <span className="min-w-0 flex-1 truncate">{children}</span>
      {hint && <span className="shrink-0 text-[12px] font-normal text-white/40">{hint}</span>}
    </button>
  )
}

export function Thumb({ src, className, alt = '' }: { src: string | null | undefined; className?: string; alt?: string }) {
  const [failed, setFailed] = useState(false)
  useEffect(() => setFailed(false), [src])
  return (
    <div className={cn('overflow-hidden bg-white/[0.04]', className)}>
      {src && !failed && <img src={src} alt={alt} loading="lazy" draggable={false} onError={() => setFailed(true)} className="size-full object-cover" />}
    </div>
  )
}
