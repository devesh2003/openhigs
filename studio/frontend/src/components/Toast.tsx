import { createContext, useCallback, useContext, useMemo, useRef, useState, type ReactNode } from 'react'
import { AlertCircle, CheckCircle2, Info, X } from 'lucide-react'
import { cn } from '../lib/utils'

type ToastTone = 'info' | 'success' | 'error'
export interface ToastAction {
  label: string
  onClick: () => void
}
interface ToastItem {
  id: number
  tone: ToastTone
  message: string
  action?: ToastAction
}

export type Notify = (message: string, tone?: ToastTone, action?: ToastAction) => void

const ToastContext = createContext<Notify>(() => {})

export function useToast(): Notify {
  return useContext(ToastContext)
}

export function ToastProvider({ children }: { children: ReactNode }) {
  const [items, setItems] = useState<ToastItem[]>([])
  const nextId = useRef(1)

  const dismiss = useCallback((id: number) => setItems((prev) => prev.filter((t) => t.id !== id)), [])

  const notify = useCallback<Notify>(
    (message, tone = 'info', action) => {
      const id = nextId.current++
      setItems((prev) => {
        // Collapse duplicates so repeated limit warnings don't stack up.
        const filtered = prev.filter((t) => t.message !== message)
        return [...filtered.slice(-3), { id, tone, message, action }]
      })
      setTimeout(() => dismiss(id), action ? 9000 : tone === 'error' ? 6000 : 3800)
    },
    [dismiss],
  )

  const value = useMemo(() => notify, [notify])

  return (
    <ToastContext.Provider value={value}>
      {children}
      <div
        className="pointer-events-none fixed bottom-[calc(var(--footer-h)+1.25rem)] left-1/2 z-[100] flex w-full max-w-md -translate-x-1/2 flex-col items-center gap-2 px-4 max-lg:top-[calc(env(safe-area-inset-top)+4rem)] max-lg:bottom-auto"
        role="status"
        aria-live="polite"
      >
        {items.map((t) => {
          const Icon = t.tone === 'error' ? AlertCircle : t.tone === 'success' ? CheckCircle2 : Info
          return (
            <div
              key={t.id}
              className="toast-in pointer-events-auto flex w-full items-start gap-2.5 rounded-xl border border-white/10 bg-[#141416]/95 px-3.5 py-2.5 text-[13px] text-white/85 shadow-2xl shadow-black/60 backdrop-blur"
            >
              <Icon
                className={cn(
                  'mt-0.5 size-4 shrink-0',
                  t.tone === 'error' ? 'text-rose-400' : t.tone === 'success' ? 'text-accent' : 'text-white/50',
                )}
              />
              <span className="flex-1 leading-snug">{t.message}</span>
              {t.action && (
                <button
                  type="button"
                  onClick={() => {
                    dismiss(t.id)
                    t.action?.onClick()
                  }}
                  className="-my-0.5 rounded-md px-2 py-0.5 text-[12.5px] font-semibold text-accent transition hover:bg-accent/10 touch:-my-1.5 touch:px-3 touch:py-2"
                >
                  {t.action.label}
                </button>
              )}
              <button
                type="button"
                onClick={() => dismiss(t.id)}
                className="-mr-1 rounded-md p-0.5 text-white/40 transition hover:bg-white/10 hover:text-white touch:-my-1.5 touch:-mr-2 touch:p-2"
                aria-label="Dismiss"
              >
                <X className="size-3.5" />
              </button>
            </div>
          )
        })}
      </div>
    </ToastContext.Provider>
  )
}
