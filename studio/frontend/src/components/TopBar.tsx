import { LibraryBig } from 'lucide-react'
import type { HealthState } from '../hooks/useBackend'
import { cn } from '../lib/utils'
import { Tooltip } from './ui'

type Tone = 'ok' | 'warn' | 'bad' | 'idle'

function Pill({ label, tone, tip }: { label: string; tone: Tone; tip: string }) {
  return (
    <Tooltip side="bottom" align="end" content={tip}>
      <span
        tabIndex={0}
        className={cn(
          'inline-flex h-7 items-center gap-1.5 rounded-full border px-2.5 text-[11.5px] font-medium transition-colors',
          tone === 'ok' && 'border-white/[0.08] bg-white/[0.03] text-white/70',
          tone === 'warn' && 'border-amber-400/25 bg-amber-400/[0.08] text-amber-200',
          tone === 'bad' && 'border-rose-400/25 bg-rose-400/[0.08] text-rose-200',
          tone === 'idle' && 'border-white/[0.06] bg-white/[0.02] text-white/35',
        )}
      >
        <span className="relative flex size-1.5">
          {tone === 'ok' && <span className="absolute inset-0 animate-ping rounded-full bg-accent opacity-40 [animation-duration:2.5s]" />}
          <span
            className={cn(
              'relative size-1.5 rounded-full',
              tone === 'ok' && 'bg-accent',
              tone === 'warn' && 'bg-amber-400',
              tone === 'bad' && 'bg-rose-400',
              tone === 'idle' && 'bg-white/30',
            )}
          />
        </span>
        {label}
      </span>
    </Tooltip>
  )
}

export function TopBar({
  health,
  connected,
  mock,
  onOpenAssets,
}: {
  health: HealthState
  connected: boolean
  mock: boolean
  onOpenAssets: () => void
}) {
  let pills: Array<{ label: string; tone: Tone; tip: string }>
  if (health.status === 'loading') {
    pills = [{ label: 'Connecting…', tone: 'idle', tip: 'Checking backend health' }]
  } else if (health.status === 'offline') {
    pills = [{ label: 'Backend offline', tone: 'bad', tip: 'Cannot reach /api/health — retrying every 10 s' }]
  } else {
    const h = health.health
    pills = [
      h.gpu
        ? { label: 'GPU', tone: 'ok', tip: 'GPU ready' }
        : { label: 'GPU unavailable', tone: 'warn', tip: 'GPU is busy or offline. Jobs will queue until it is back.' },
      { label: 'LLM', tone: h.llm ? 'ok' : 'warn', tip: h.llm ? 'Brief compiler ready' : 'Brief compiler (LLM) not ready — enhance may be skipped' },
      { label: 'ComfyUI', tone: h.comfy ? 'ok' : 'warn', tip: h.comfy ? 'Render engine ready' : 'ComfyUI not ready' },
    ]
  }

  return (
    <header className="sticky top-0 z-40 flex min-h-14 shrink-0 py-2 items-center justify-between border-b border-white/[0.06] bg-ink/80 px-4 backdrop-blur-xl sm:px-5">
      <a href={mock ? '/?mock=1' : '/'} className="flex shrink-0 items-center gap-2.5 rounded-lg" aria-label="H3 Studio home">
        <span className="flex size-7 items-center justify-center rounded-lg bg-accent text-[12px] font-black tracking-tight text-accent-ink shadow-[0_0_24px_-4px_rgb(198_255_61/0.6)]">
          H3
        </span>
        <span className="text-[15px] font-semibold tracking-tight text-white">
          H3 <span className="text-white/50">Studio</span>
        </span>
        {mock && (
          <span className="rounded-md border border-sky-400/25 bg-sky-400/10 px-1.5 py-px text-[10px] font-semibold tracking-wide text-sky-200 uppercase">
            Mock
          </span>
        )}
      </a>
      <nav className="ml-4 mr-auto flex items-center border-l border-white/[0.07] pl-4" aria-label="Studio">
        <button
          type="button"
          onClick={onOpenAssets}
          aria-haspopup="dialog"
          className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-white/[0.08] bg-white/[0.03] px-2.5 text-[12.5px] font-medium text-white/75 transition hover:border-white/15 hover:bg-white/[0.07] hover:text-white"
        >
          <LibraryBig className="size-3.5" />
          Assets
        </button>
      </nav>
      <div className="ml-3 flex min-w-0 flex-wrap items-center justify-end gap-1.5">
        {health.status === 'ok' && !connected && (
          <Pill label="Live updates paused" tone="idle" tip="Reconnecting to /ws…" />
        )}
        {pills.map((p) => (
          <Pill key={p.label} {...p} />
        ))}
      </div>
    </header>
  )
}
