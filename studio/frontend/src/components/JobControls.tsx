import { useEffect, useRef, useState } from 'react'
import { Check, ChevronDown, Loader2, Trash2, ArrowUpFromLine, RotateCcw } from 'lucide-react'
import type { Job, Resolution, UpscaleResolution } from '../api'
import { upscaleState, type Version } from '../lib/jobs'
import { cn, resLabel } from '../lib/utils'

export function VersionToggle({
  versions,
  value,
  onChange,
  size = 'sm',
}: {
  versions: Version[]
  value: Resolution
  onChange: (r: Resolution) => void
  size?: 'sm' | 'md'
}) {
  return (
    <div
      role="radiogroup"
      aria-label="Video version"
      className={cn(
        'inline-flex rounded-lg border border-white/10 bg-black/60 p-0.5 backdrop-blur-md',
        size === 'md' && 'rounded-xl p-1',
      )}
      onClick={(e) => e.stopPropagation()}
    >
      {versions.map((v) => {
        const active = v.resolution === value
        return (
          <button
            key={v.resolution}
            type="button"
            role="radio"
            aria-checked={active}
            onClick={() => onChange(v.resolution)}
            className={cn(
              'rounded-md font-semibold tabular-nums transition',
              size === 'sm' ? 'px-1.5 py-0.5 text-[10.5px] touch:px-2.5 touch:py-1.5 touch:text-[11.5px]' : 'rounded-lg px-2.5 py-1 text-[12px] touch:py-2',
              active ? 'bg-accent text-accent-ink' : 'text-white/60 hover:text-white',
            )}
          >
            {resLabel(v.resolution)}
          </button>
        )
      })}
    </div>
  )
}

export function useClickOutside(open: boolean, onClose: () => void) {
  const ref = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (!open) return
    const onDown = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) onClose()
    }
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.stopPropagation()
        onClose()
      }
    }
    document.addEventListener('mousedown', onDown)
    document.addEventListener('keydown', onKey, true)
    return () => {
      document.removeEventListener('mousedown', onDown)
      document.removeEventListener('keydown', onKey, true)
    }
  }, [open, onClose])
  return ref
}

export function UpscaleMenu({
  job,
  resolutions,
  onUpscale,
  onOpenChange,
  variant = 'icon',
  align = 'right',
  className,
}: {
  job: Job
  resolutions: UpscaleResolution[]
  onUpscale: (job: Job, r: UpscaleResolution) => void
  onOpenChange?: (open: boolean) => void
  variant?: 'icon' | 'button'
  align?: 'left' | 'right'
  /** Extra classes for the trigger button. */
  className?: string
}) {
  const [open, setOpenState] = useState(false)
  const setOpen = (v: boolean) => {
    setOpenState(v)
    onOpenChange?.(v)
  }
  const ref = useClickOutside(open, () => setOpen(false))

  return (
    <div ref={ref} className="relative" onClick={(e) => e.stopPropagation()}>
      <button
        type="button"
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
        title="Upscale"
        className={cn(
          'inline-flex items-center justify-center gap-1 border transition',
          variant === 'icon'
            ? 'h-8 rounded-lg border-white/[0.08] bg-black/40 px-2 text-[12px] font-medium text-white/80 backdrop-blur hover:border-white/20 hover:bg-white/10 hover:text-white'
            : 'h-9 rounded-xl border-white/10 bg-white/[0.05] px-3 text-[13px] font-medium text-white/85 hover:bg-white/10',
          open && 'border-white/25 bg-white/10 text-white',
          className,
        )}
      >
        <ArrowUpFromLine className="size-3.5" />
        <span>Upscale</span>
        <ChevronDown className={cn('size-3 opacity-60 transition-transform', open && 'rotate-180')} />
      </button>
      {open && (
        <div
          role="menu"
          className={cn(
            'toast-in absolute top-full z-50 mt-1.5 w-44 overflow-hidden rounded-xl border border-white/10 bg-[#18181b]/98 p-1 shadow-2xl shadow-black/70 backdrop-blur',
            align === 'right' ? 'right-0' : 'left-0',
          )}
        >
          {resolutions.map((r) => {
            const st = upscaleState(job, r)
            const busy = st && (st.status === 'queued' || st.status === 'running')
            const done = st?.status === 'done'
            const failed = st && (st.status === 'error' || st.status === 'cancelled')
            return (
              <button
                key={r}
                type="button"
                role="menuitem"
                disabled={!!busy || done}
                onClick={() => {
                  onUpscale(job, r)
                  setOpen(false)
                }}
                className="flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-[13px] text-white/80 transition hover:bg-white/[0.07] hover:text-white disabled:cursor-default disabled:hover:bg-transparent touch:py-3"
              >
                <span className="w-12 font-semibold">{resLabel(r)}</span>
                <span className="flex-1 text-right text-[11.5px] text-white/40">
                  {busy ? (
                    <span className="inline-flex items-center gap-1 text-accent/80">
                      <Loader2 className="size-3 animate-spin" />
                      {Math.round((st.progress ?? 0) * 100)}%
                    </span>
                  ) : done ? (
                    <span className="inline-flex items-center gap-1 text-accent/80">
                      <Check className="size-3" /> Ready
                    </span>
                  ) : failed ? (
                    <span className="inline-flex items-center gap-1 text-rose-300/80">
                      <RotateCcw className="size-3" /> Retry
                    </span>
                  ) : r === '2k' ? (
                    '2560 px'
                  ) : (
                    '1920 px'
                  )}
                </span>
              </button>
            )
          })}
        </div>
      )}
    </div>
  )
}

/** Two-step delete: first click arms, second click (within 3 s) confirms. */
export function DeleteButton({
  onConfirm,
  variant = 'icon',
  className,
}: {
  onConfirm: () => void
  variant?: 'icon' | 'button'
  className?: string
}) {
  const [armed, setArmed] = useState(false)
  const armedAt = useRef(0)
  useEffect(() => {
    if (!armed) return
    const t = setTimeout(() => setArmed(false), 3000)
    return () => clearTimeout(t)
  }, [armed])
  return (
    <button
      type="button"
      onClick={(e) => {
        e.stopPropagation()
        if (!armed) {
          armedAt.current = e.timeStamp
          setArmed(true)
        } else if (e.timeStamp - armedAt.current > 400) {
          // a double-click must not arm and confirm in one go
          setArmed(false)
          onConfirm()
        }
      }}
      onBlur={() => setArmed(false)}
      aria-label={armed ? 'Confirm delete' : 'Delete'}
      title={armed ? 'Click again to delete' : 'Delete'}
      className={cn(
        'inline-flex items-center justify-center gap-1.5 border font-medium transition-all duration-150',
        variant === 'icon' ? 'h-8 rounded-lg px-2 text-[12px] backdrop-blur' : 'h-9 rounded-xl px-3 text-[13px]',
        armed
          ? 'border-rose-400/50 bg-rose-500/90 text-white'
          : variant === 'icon'
            ? 'border-white/[0.08] bg-black/40 text-white/75 hover:border-rose-400/40 hover:bg-rose-500/20 hover:text-rose-200'
            : 'border-white/10 bg-white/[0.05] text-white/70 hover:border-rose-400/40 hover:bg-rose-500/15 hover:text-rose-200',
        className,
      )}
    >
      <Trash2 className="size-3.5" />
      {(armed || variant === 'button') && <span>{armed ? 'Confirm' : 'Delete'}</span>}
    </button>
  )
}
