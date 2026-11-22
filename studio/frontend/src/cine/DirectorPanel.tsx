import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import {
  AlertTriangle,
  Bot,
  Check,
  ChevronDown,
  CircleStop,
  Eye,
  Film,
  ImageIcon,
  Loader2,
  Play,
  Send,
  Terminal,
  Upload,
  Wrench,
  X,
} from 'lucide-react'
import { api } from '../api'
import { cn } from '../lib/utils'
import {
  confirmLabel,
  parseFinal,
  STATUS_LABEL,
  type DirectorModel,
  type DirectorRoute,
  type EventImage,
  type NextTurn,
  type Review,
  type RouteId,
  type RunEvent,
  type RunQuestion,
} from './director'
import { Badge, Btn, textareaCls, useConfirm } from './ui'
import type { DirectorState } from './useDirector'

const LOOK_TOOLS = new Set(['contact_sheet', 'frames_at', 'boundary_pair', 'reference_vs_render', 'zoom', 'grab_still'])

const STATUS_TONE: Record<string, string> = {
  running: 'border-accent/40 text-accent',
  starting: 'border-accent/40 text-accent',
  needs_user: 'border-amber-300/50 text-amber-200',
  resolved: 'border-emerald-400/40 text-emerald-300',
  error: 'border-rose-400/40 text-rose-300',
  blocked: 'border-rose-400/40 text-rose-300',
  budget_exhausted: 'border-amber-300/50 text-amber-200',
  stopped: 'border-white/15 text-white/50',
}

export function DirectorPanel({ director, onClose, className }: { director: DirectorState; onClose?: () => void; className?: string }) {
  const { run, events, active } = director
  const [lightbox, setLightbox] = useState<EventImage | null>(null)
  const [ask, confirmDialog] = useConfirm()
  const listRef = useRef<HTMLDivElement>(null)
  const stick = useRef(true)

  useEffect(() => {
    const el = listRef.current
    if (el && stick.current) el.scrollTop = el.scrollHeight
  }, [events.length])

  return (
    <section className={cn('flex min-h-0 flex-col bg-panel', className)} aria-label="Director">
      <header className="flex shrink-0 items-center gap-2 border-b border-white/[0.06] px-3 py-2">
        <Bot className="size-4 text-accent" />
        <h2 className="text-[13px] font-semibold text-white/90">Director</h2>
        {run && <Badge className={cn('border', STATUS_TONE[run.status])}>{STATUS_LABEL[run.status]}</Badge>}
        {run && (
          <span className="truncate text-[10.5px] text-white/35" title="Model and route for this run">
            {runLabel(director.models, run)}
          </span>
        )}
        <div className="ml-auto flex items-center gap-1">
          {active && (
            <Btn size="sm" variant="danger" icon={<CircleStop className="size-3.5" />} busy={director.busy === 'stop'} onClick={() => void director.stop()}>
              Stop
            </Btn>
          )}
          {run && !active && (
            <Btn
              size="sm"
              variant="ghost"
              title="Start a new goal"
              onClick={async () => {
                if (
                  run.status === 'needs_user' &&
                  !(await ask({
                    title: 'Drop the Director’s question?',
                    body: 'This run is waiting for your answer. A new goal ends it, and its question goes unanswered.',
                    confirmLabel: 'New goal',
                  }))
                )
                  return
                director.newRun()
              }}
            >
              New goal
            </Btn>
          )}
          {onClose && (
            <button type="button" onClick={onClose} className="rounded-md p-1 text-white/45 hover:bg-white/[0.06] hover:text-white" aria-label="Close Director">
              <X className="size-4" />
            </button>
          )}
        </div>
      </header>

      {run && <BudgetMeter run={run} onRaise={(b) => void director.setBudgets(b)} />}

      {!run ? (
        <StartForm director={director} />
      ) : (
        <>
          <div
            ref={listRef}
            onScroll={(e) => {
              const el = e.currentTarget
              stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80
            }}
            className="scroll-thin min-h-0 flex-1 space-y-2 overflow-y-auto px-3 py-3"
          >
            <p className="rounded-lg border border-white/[0.06] bg-white/[0.02] px-2.5 py-2 text-[12px] text-white/70">
              <span className="text-white/40">Goal: </span>
              {run.goal}
            </p>
            {events.map((ev, i) => (
              <EventRow key={ev.i ?? `l${i}`} ev={ev} onImage={setLightbox} />
            ))}
            {active && (
              <p className="flex items-center gap-2 text-[11.5px] text-white/40">
                <Loader2 className="size-3.5 animate-spin" /> Working...
              </p>
            )}
          </div>
          <Footer director={director} />
        </>
      )}
      {lightbox && <Lightbox image={lightbox} onClose={() => setLightbox(null)} />}
      {confirmDialog}
    </section>
  )
}

function BudgetMeter({ run, onRaise }: { run: NonNullable<DirectorState['run']>; onRaise: (b: Partial<typeof run.budgets>) => void }) {
  const gpu = run.used.gpuS / 60
  const b = run.budgets
  const rows: Array<[string, number, number, number, () => void]> = [
    ['GPU min', gpu, b.gpuMinutes, BUDGET_CAP.gpuMinutes, () => onRaise({ gpuMinutes: Math.min(BUDGET_CAP.gpuMinutes, Math.ceil(b.gpuMinutes * 1.5)) })],
    ['Renders', run.used.renders, b.renders, BUDGET_CAP.renders, () => onRaise({ renders: Math.min(BUDGET_CAP.renders, Math.ceil(b.renders * 1.5)) })],
    ['Reviews', run.used.iterations, b.iterations, BUDGET_CAP.iterations, () => onRaise({ iterations: Math.min(BUDGET_CAP.iterations, b.iterations + 3) })],
  ]
  return (
    <div className="grid shrink-0 grid-cols-3 gap-2 border-b border-white/[0.06] px-3 py-2">
      {rows.map(([label, used, total, cap, raise]) => {
        const frac = total ? Math.min(1, used / total) : 0
        const atCap = total >= cap
        return (
          <button
            key={label}
            type="button"
            onClick={raise}
            disabled={atCap}
            title={atCap ? `Already at the most a run allows (${cap})` : 'Raise this budget by half'}
            className="group rounded-md text-left disabled:cursor-default"
          >
            <div className="flex justify-between text-[10.5px] text-white/45 group-hover:text-white/70">
              <span>{label}</span>
              <span className="tabular-nums">
                {label === 'GPU min' ? used.toFixed(1) : used} / {total}
              </span>
            </div>
            <div className="mt-1 h-1 overflow-hidden rounded-full bg-white/[0.06]">
              <div className={cn('h-full rounded-full', frac >= 1 ? 'bg-amber-300' : 'bg-accent/80')} style={{ width: `${frac * 100}%` }} />
            </div>
          </button>
        )
      })}
    </div>
  )
}

/** The most a run may have (agent_runner.BudgetBody). */
const BUDGET_CAP = { gpuMinutes: 600, renders: 200, iterations: 50 }
const clampGpu = (n: number) => Math.min(BUDGET_CAP.gpuMinutes, Math.max(5, Math.round(n)))

function StartForm({ director }: { director: DirectorState }) {
  const [goal, setGoal] = useState('')
  const [gpu, setGpu] = useState(45)
  const [gpuTyped, setGpuTyped] = useState<string | null>(null) // clamped on blur or start
  const gpuMinutes = () => clampGpu(gpuTyped == null ? gpu : Number(gpuTyped) || gpu)
  const [watch, setWatch] = useState(false)
  const [fullQuality, setFullQuality] = useState(false)
  const [model, setModel] = useState<string>('')
  const [route, setRoute] = useState<RouteId>('azure')
  const routes = routesOf(director.models, model)
  const start = () =>
    void director.start({
      goal,
      budgets: { gpuMinutes: gpuMinutes() },
      watch,
      approvals: fullQuality ? ['full_quality'] : [],
      model: model || undefined,
      route: routes.some((r) => r.id === route) ? route : undefined,
    })
  return (
    <div className="scroll-thin flex-1 space-y-3 overflow-y-auto p-3">
      <p className="text-[12px] leading-relaxed text-white/55">
        Tell the Director what you want. It reads the project, asks when something is unclear, edits shots, references and settings, renders
        drafts, looks at the frames itself and keeps iterating until it is right.
      </p>
      <textarea
        value={goal}
        onChange={(e) => setGoal(e.target.value)}
        rows={5}
        placeholder="e.g. Clip 1 and 2 don't match at the cut; fix it."
        className={cn(textareaCls, 'py-2')}
        onKeyDown={(e) => {
          if (e.key === 'Enter' && (e.metaKey || e.ctrlKey) && goal.trim().length > 2) start()
        }}
      />
      <div className="space-y-2 text-[12px] text-white/70">
        <label className="flex items-center justify-between gap-2">
          Model
          <ModelSelect models={director.models} value={model} onChange={setModel} />
        </label>
        {routes.length > 1 && (
          <label className="flex items-center justify-between gap-2">
            Route
            <RouteSelect routes={routes} value={routes.some((r) => r.id === route) ? route : 'azure'} onChange={setRoute} />
          </label>
        )}
        {routes.length > 1 && route === 'chatgpt' && (
          <p className="text-[11px] leading-snug text-white/40">Uses your ChatGPT plan. If the plan runs out, the run stops and you can switch it to Azure.</p>
        )}
        <label className="flex items-center justify-between gap-2">
          GPU budget (minutes)
          <input
            type="number"
            min={5}
            max={BUDGET_CAP.gpuMinutes}
            value={gpuTyped ?? gpu}
            onChange={(e) => setGpuTyped(e.target.value)}
            onBlur={() => {
              setGpu(gpuMinutes())
              setGpuTyped(null)
            }}
            className="h-7 w-20 rounded-md border border-white/[0.08] bg-white/[0.03] px-2 text-right tabular-nums text-white/85 outline-none focus:border-accent/50"
          />
        </label>
        <label className="flex items-center gap-2">
          <input type="checkbox" checked={watch} onChange={(e) => setWatch(e.target.checked)} className="accent-[#c6ff3d]" />
          Review again whenever this project's renders finish
        </label>
        <label className="flex items-center gap-2">
          <input type="checkbox" checked={fullQuality} onChange={(e) => setFullQuality(e.target.checked)} className="accent-[#c6ff3d]" />
          Allow native-tier, standard-quality renders (default: drafts only)
        </label>
      </div>
      {director.error && <ErrorNote text={director.error} onClose={director.clearError} />}
      <Btn
        variant="primary"
        className="w-full"
        icon={<Play className="size-3.5" />}
        busy={director.busy === 'start'}
        disabled={goal.trim().length < 3}
        title={goal.trim().length < 3 ? 'Describe the goal in a few words first' : 'Start (Ctrl/⌘+Enter)'}
        onClick={start}
      >
        Start
      </Btn>
    </div>
  )
}

function ModelSelect({ models, value, onChange }: { models: DirectorModel[]; value: string; onChange: (v: string) => void }) {
  const current = models.find((m) => m.id === value) ?? models.find((m) => m.default)
  return (
    <select
      value={value || current?.id || ''}
      onChange={(e) => onChange(e.target.value)}
      title={current?.note}
      className="h-7 max-w-[220px] rounded-md border border-white/[0.08] bg-white/[0.03] px-1.5 text-[11.5px] text-white/85 outline-none focus:border-accent/50"
    >
      {models.map((m) => (
        <option key={m.id} value={m.id} disabled={!m.available} title={m.reason ?? m.note} className="bg-ink">
          {m.label}
          {m.vision ? '' : ' (text only)'}
          {m.available ? '' : ' (unavailable)'}
        </option>
      ))}
    </select>
  )
}

function routesOf(models: DirectorModel[], id: string | null | undefined): DirectorRoute[] {
  return (models.find((m) => m.id === id) ?? models.find((m) => m.default))?.routes ?? []
}

function runLabel(models: DirectorModel[], run: { model?: string | null; route?: RouteId | null }): string {
  const m = models.find((x) => x.id === run.model)
  const route = m?.routes.find((r) => r.id === (run.route ?? 'azure'))
  const label = m?.label ?? run.model ?? ''
  return route && m && m.routes.length > 1 ? `${label} · ${route.label}` : label
}

function RouteSelect({ routes, value, onChange }: { routes: DirectorRoute[]; value: RouteId; onChange: (v: RouteId) => void }) {
  return (
    <select
      value={value}
      onChange={(e) => onChange(e.target.value as RouteId)}
      aria-label="Route"
      title={routes.find((r) => r.id === value)?.reason ?? undefined}
      className="h-7 max-w-[220px] rounded-md border border-white/[0.08] bg-white/[0.03] px-1.5 text-[11.5px] text-white/85 outline-none focus:border-accent/50"
    >
      {routes.map((r) => (
        <option key={r.id} value={r.id} disabled={!r.available && r.id !== value} title={r.reason ?? undefined} className="bg-ink">
          {r.label}
          {r.available ? '' : ' (unavailable)'}
        </option>
      ))}
    </select>
  )
}

function Footer({ director }: { director: DirectorState }) {
  const { run, active } = director
  const [text, setText] = useState('')
  const [model, setModel] = useState('')
  const [route, setRoute] = useState<RouteId | ''>('')
  useEffect(() => {
    setModel('')
    setRoute('')
  }, [run?.id])
  if (!run || active) return null
  const q = run.status === 'needs_user' ? run.question : null
  if (!run.threadId) {
    return (
      <div className="shrink-0 border-t border-white/[0.06] p-2.5 text-[12px] text-white/55">
        This run stopped before it started a session, so it cannot be continued.{' '}
        <Btn size="sm" variant="primary" onClick={director.newRun} className="ml-1">
          Start a new goal
        </Btn>
      </div>
    )
  }
  const runRoute = run.route ?? 'azure'
  const routes = routesOf(director.models, model || run.model)
  const nextRoute = route || runRoute
  const next: NextTurn = {
    model: model && model !== run.model ? model : undefined,
    route: routes.some((r) => r.id === nextRoute) && nextRoute !== runRoute ? nextRoute : undefined,
  }
  const send = async () => {
    const t = text.trim()
    if (!t) return
    const r = q ? await director.answer(t, undefined, next) : await director.message(t, next)
    if (r) setText('')
  }
  return (
    <div className="shrink-0 space-y-2 border-t border-white/[0.06] p-2.5">
      {q && <QuestionCard q={q} director={director} next={next} />}
      {director.error && <ErrorNote text={director.error} onClose={director.clearError} />}
      {run.status === 'stopped' && <p className="text-[11px] text-white/40">Stopped. Send a message to continue this run, or start a new goal.</p>}
      <div className="flex items-end gap-2">
        <textarea
          value={text}
          onChange={(e) => setText(e.target.value)}
          rows={2}
          placeholder={q ? 'Answer the Director...' : 'Tell the Director what to do next...'}
          className={cn(textareaCls, 'py-1.5')}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.shiftKey) {
              e.preventDefault()
              void send()
            }
          }}
        />
        <Btn variant="primary" icon={<Send className="size-3.5" />} busy={director.busy === 'answer' || director.busy === 'message'} onClick={() => void send()} aria-label="Send" />
      </div>
      <div className="flex items-center justify-between gap-2 text-[11px] text-white/40">
        <span>Model for the next turn</span>
        <ModelSelect models={director.models} value={model || run.model || ''} onChange={setModel} />
      </div>
      {routes.length > 1 && (
        <div className="flex items-center justify-between gap-2 text-[11px] text-white/40">
          <span>Route for the next turn</span>
          <RouteSelect routes={routes} value={routes.some((r) => r.id === nextRoute) ? nextRoute : 'azure'} onChange={setRoute} />
        </div>
      )}
    </div>
  )
}

function QuestionCard({ q, director, next }: { q: RunQuestion; director: DirectorState; next?: NextTurn }) {
  const fileRef = useRef<HTMLInputElement>(null)
  const [uploading, setUploading] = useState(false)
  const upload = async (files: FileList | null) => {
    if (!files?.length) return
    setUploading(true)
    try {
      const names: string[] = []
      for (const f of Array.from(files)) {
        const a = await api.uploadAsset(f)
        names.push(`${a.name} (asset ${a.id})`)
      }
      await director.answer(`I uploaded ${names.join(', ')} to the library for this.`, undefined, next)
    } finally {
      setUploading(false)
    }
  }
  return (
    <div className="rounded-lg border border-amber-300/25 bg-amber-300/[0.05] p-2.5 text-[12px] text-white/85">
      <p className="whitespace-pre-wrap">{q.question}</p>
      {q.confirm && <p className="mt-1 text-[11px] text-amber-100/70">Approving allows {confirmLabel(q.confirm)} for this run.</p>}
      <div className="mt-2 flex flex-wrap gap-1.5">
        {q.confirm ? (
          <>
            <Btn size="sm" variant="primary" icon={<Check className="size-3.5" />} busy={director.busy === 'answer'} onClick={() => void director.answer('Approved.', true, next)}>
              Approve
            </Btn>
            <Btn size="sm" busy={director.busy === 'answer'} onClick={() => void director.answer('Declined.', false, next)}>
              Decline
            </Btn>
          </>
        ) : (
          q.options.map((o) => (
            <Btn key={o} size="sm" busy={director.busy === 'answer'} onClick={() => void director.answer(o, undefined, next)}>
              {o}
            </Btn>
          ))
        )}
        {q.wantsUpload && (
          <>
            <Btn size="sm" icon={<Upload className="size-3.5" />} busy={uploading} onClick={() => fileRef.current?.click()}>
              Upload reference
            </Btn>
            <input ref={fileRef} type="file" accept="image/*,video/*,audio/*" multiple hidden onChange={(e) => void upload(e.target.files)} />
          </>
        )}
      </div>
    </div>
  )
}

function ErrorNote({ text, onClose }: { text: string; onClose: () => void }) {
  return (
    <p role="alert" className="flex gap-1.5 rounded-lg border border-rose-400/25 bg-rose-500/[0.06] px-2.5 py-2 text-[11.5px] text-rose-200">
      <AlertTriangle className="mt-0.5 size-3.5 shrink-0" />
      <span className="min-w-0 flex-1">{text}</span>
      <button type="button" onClick={onClose} aria-label="Dismiss" className="shrink-0 text-rose-200/60 hover:text-rose-100">
        <X className="size-3.5" />
      </button>
    </p>
  )
}

function EventRow({ ev, onImage }: { ev: RunEvent; onImage: (img: EventImage) => void }) {
  switch (ev.kind) {
    case 'turn':
      if (!ev.resume) return null
      return ev.said != null ? (
        <Bubble who="you">{ev.said}</Bubble>
      ) : (
        <p className="px-1 text-[11px] text-white/35">Continued on its own: {ev.text.split('\n')[0].slice(0, 160)}</p>
      )
    case 'message': {
      const final = parseFinal(ev.text)
      return final ? null : <Bubble who="director">{ev.text}</Bubble>
    }
    case 'thinking':
      return ev.text ? <Collapsible icon={<Bot className="size-3" />} label="Thinking" body={ev.text} /> : null
    case 'shell':
      return ev.status === 'completed' || ev.status === 'failed' ? (
        <Collapsible icon={<Terminal className="size-3" />} label={ev.command.replace(/^\/bin\/bash -lc /, '')} body={ev.output} mono />
      ) : null
    case 'tool':
      return ev.status === 'in_progress' ? null : <ToolRow ev={ev} onImage={onImage} />
    case 'review':
      return <ReviewCard review={ev.review} onImage={onImage} />
    case 'result':
      return <ResultCard ev={ev} />
    case 'error':
      return (
        <p className="flex gap-1.5 rounded-lg border border-rose-400/25 bg-rose-500/[0.06] px-2.5 py-2 text-[11.5px] text-rose-200">
          <AlertTriangle className="mt-0.5 size-3.5 shrink-0" /> {ev.text}
        </p>
      )
    case 'note':
      return <Bubble who="director">{ev.text}</Bubble>
    case 'notice':
      return (
        <p className="flex gap-1.5 rounded-lg border border-amber-300/25 bg-amber-300/[0.05] px-2.5 py-2 text-[11.5px] text-amber-100/85">
          <AlertTriangle className="mt-0.5 size-3.5 shrink-0" /> {ev.text}
        </p>
      )
    default:
      return null
  }
}

function Bubble({ who, children }: { who: 'you' | 'director'; children: ReactNode }) {
  return (
    <div className={cn('max-w-[92%] rounded-lg px-2.5 py-2 text-[12px] whitespace-pre-wrap', who === 'you' ? 'ml-auto bg-accent/15 text-white/90' : 'bg-white/[0.04] text-white/80')}>
      {children}
    </div>
  )
}

function Collapsible({ icon, label, body, mono }: { icon: ReactNode; label: string; body: string; mono?: boolean }) {
  const [open, setOpen] = useState(false)
  return (
    <div className="text-[11px] text-white/45">
      <button type="button" onClick={() => setOpen(!open)} className="flex max-w-full items-center gap-1.5 hover:text-white/70">
        {icon}
        <span className={cn('truncate', mono && 'font-mono')}>{label}</span>
        <ChevronDown className={cn('size-3 shrink-0 transition', open && 'rotate-180')} />
      </button>
      {open && body && (
        <pre className={cn('scroll-thin mt-1 max-h-48 overflow-auto rounded-md bg-black/30 p-2 whitespace-pre-wrap text-white/60', !mono && 'font-sans')}>{body}</pre>
      )}
    </div>
  )
}

function argSummary(args: Record<string, unknown>): string {
  const parts = Object.entries(args ?? {})
    .filter(([, v]) => v !== null && v !== undefined && v !== '')
    .map(([k, v]) => `${k}=${typeof v === 'string' ? v : JSON.stringify(v)}`)
  const s = parts.join(' ')
  return s.length > 90 ? `${s.slice(0, 90)}...` : s
}

function ToolRow({ ev, onImage }: { ev: Extract<RunEvent, { kind: 'tool' }>; onImage: (img: EventImage) => void }) {
  const [open, setOpen] = useState(false)
  const look = LOOK_TOOLS.has(ev.tool)
  const failed = ev.status === 'failed' || (ev.result ?? '').startsWith('Error:')
  const confirm = (ev.result ?? '').includes('needs_confirmation')
  const images = (ev.images ?? []).filter((i) => i.url)
  return (
    <div className="text-[11.5px]">
      <button type="button" onClick={() => setOpen(!open)} className="flex max-w-full items-center gap-1.5 text-left text-white/55 hover:text-white/80">
        {look ? <Eye className="size-3 text-sky-300/80" /> : ev.tool.startsWith('render') || ev.tool === 'extend' || ev.tool === 'master' ? <Film className="size-3 text-accent/80" /> : <Wrench className="size-3" />}
        <span className={cn('font-mono', failed && !confirm && 'text-rose-300', confirm && 'text-amber-200')}>{ev.tool}</span>
        <span className="truncate text-white/35">{argSummary(ev.args)}</span>
        <ChevronDown className={cn('size-3 shrink-0 transition', open && 'rotate-180')} />
      </button>
      {images.length > 0 && (
        <div className="mt-1.5 flex flex-wrap gap-1.5">
          {images.map((img) => (
            <button key={img.url} type="button" onClick={() => onImage(img)} className="overflow-hidden rounded-md border border-white/10 hover:border-accent/50">
              <img src={img.url} alt="" loading="lazy" className="h-24 max-w-[260px] object-cover" />
            </button>
          ))}
        </div>
      )}
      {open && (ev.result || ev.error) && (
        <pre className="scroll-thin mt-1 max-h-60 overflow-auto rounded-md bg-black/30 p-2 font-mono text-[10.5px] whitespace-pre-wrap text-white/55">{ev.error ?? ev.result}</pre>
      )}
    </div>
  )
}

function ReviewCard({ review, onImage }: { review: Review; onImage: (img: EventImage) => void }) {
  return (
    <div className={cn('rounded-lg border p-2.5', review.passed ? 'border-emerald-400/25 bg-emerald-400/[0.04]' : 'border-amber-300/25 bg-amber-300/[0.04]')}>
      <p className="text-[11px] font-semibold tracking-wide text-white/50 uppercase">Review {review.iteration}</p>
      <p className="mt-1 text-[12px] text-white/80">{review.summary}</p>
      <ul className="mt-2 space-y-1.5">
        {review.checks.map((c, i) => (
          <li key={i} className="text-[11.5px]">
            <span className={cn('mr-1.5 font-semibold', c.passed ? 'text-emerald-300' : 'text-rose-300')}>{c.passed ? 'Pass' : 'Fail'}</span>
            <span className="text-white/80">{c.name}</span>
            <p className="text-white/45">{c.evidence}</p>
            {c.frames.some((f) => f.url) && (
              <div className="mt-1 flex flex-wrap gap-1">
                {c.frames
                  .filter((f) => f.url)
                  .map((f) => (
                    <button key={f.url} type="button" onClick={() => onImage(f)} className="overflow-hidden rounded border border-white/10 hover:border-accent/50">
                      <img src={f.url} alt="" loading="lazy" className="h-12 object-cover" />
                    </button>
                  ))}
              </div>
            )}
          </li>
        ))}
      </ul>
      {review.nextActions.length > 0 && <p className="mt-2 text-[11px] text-white/45">Next: {review.nextActions.join('; ')}</p>}
    </div>
  )
}

function ResultCard({ ev }: { ev: Extract<RunEvent, { kind: 'result' }> }) {
  const r = ev.result ?? { summary: '' }
  return (
    <div className={cn('rounded-lg border p-2.5 text-[12px]', STATUS_TONE[ev.status] ?? 'border-white/10', 'bg-white/[0.02]')}>
      <p className="text-[11px] font-semibold tracking-wide uppercase">{STATUS_LABEL[ev.status] ?? ev.status}</p>
      {r.summary && <p className="mt-1 whitespace-pre-wrap text-white/80">{r.summary}</p>}
      {!!r.changes?.length && (
        <ul className="mt-1.5 list-disc space-y-0.5 pl-4 text-white/60">
          {r.changes.map((c, i) => (
            <li key={i}>{c}</li>
          ))}
        </ul>
      )}
      {!!r.open_issues?.length && (
        <div className="mt-1.5 text-amber-100/75">
          <p className="text-[11px] font-semibold">Still open</p>
          <ul className="list-disc space-y-0.5 pl-4">
            {r.open_issues.map((c, i) => (
              <li key={i}>{c}</li>
            ))}
          </ul>
        </div>
      )}
    </div>
  )
}

function Lightbox({ image, onClose }: { image: EventImage; onClose: () => void }) {
  useEffect(() => {
    const on = (e: KeyboardEvent) => e.key === 'Escape' && onClose()
    window.addEventListener('keydown', on)
    return () => window.removeEventListener('keydown', on)
  }, [onClose])
  const name = useMemo(() => image.path.split('/').pop(), [image.path])
  return (
    <div className="fixed inset-0 z-[90] flex flex-col items-center justify-center bg-black/85 p-4" onClick={onClose} role="dialog" aria-label="Frame">
      <img src={image.url} alt="" className="max-h-[85vh] max-w-full rounded-lg object-contain" />
      <p className="mt-2 flex items-center gap-1.5 text-[11px] text-white/50">
        <ImageIcon className="size-3" /> {name}
      </p>
    </div>
  )
}
