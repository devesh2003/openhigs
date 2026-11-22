import { useCallback, useEffect, useState } from 'react'
import { Brain, Brush, ChevronDown, Clapperboard, Cpu, FileText, KeyRound, LibraryBig, Lock, Sparkles } from 'lucide-react'
import { chatgptApi, isMock, settingsApi, type ChatGptStatus, type Effort, type LlmPatch, type Settings, type ThinkingUse } from '../api'
import type { HealthState } from '../hooks/useBackend'
import { cn } from '../lib/utils'
import { useClickOutside } from './JobControls'
import { Segmented, Switch, Tooltip } from './ui'

const THINKING_ROWS: Array<{ use: ThinkingUse; label: string; hint: string }> = [
  { use: 'generate', label: 'Generate briefs', hint: 'The brief writer reasons before writing. Better briefs, slower start.' },
  { use: 'planner', label: 'Studio shot plans', hint: 'Plans a scene with reasoning. Can take a few minutes per plan.' },
  { use: 'analysis', label: 'Reference videos', hint: 'Watches new reference clips with reasoning. Applies to new uploads.' },
]

const EFFORT_LABEL: Record<Effort, string> = { low: 'Low', medium: 'Medium', high: 'High' }

function useLlmSettings(onChanged?: () => void) {
  const [settings, setSettings] = useState<Settings | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    if (isMock) return
    settingsApi.get().then(setSettings, () => setError('Settings unavailable'))
  }, [])
  const patch = useCallback(
    async (llm: LlmPatch) => {
      setSettings((s) => (s ? { ...s, llm: { ...s.llm, ...llm, thinking: { ...s.llm.thinking, ...llm.thinking } } } : s))
      try {
        setSettings(await settingsApi.patchLlm(llm))
        setError(null)
        onChanged?.()
      } catch (e) {
        setError(e instanceof Error ? e.message : 'Could not save; try again')
        settingsApi.get().then(setSettings, () => undefined)
      }
    },
    [onChanged],
  )
  return { settings, patch, error }
}
type LlmState = ReturnType<typeof useLlmSettings>

const sectionCls = 'flex items-center gap-1.5 px-1.5 pt-2 pb-1 text-[10.5px] font-medium tracking-wide text-white/35 uppercase'
const smallBtnCls =
  'inline-flex h-7 shrink-0 items-center rounded-md border border-white/[0.1] bg-white/[0.04] px-2 text-[11.5px] font-medium text-white/80 transition hover:border-white/20 hover:bg-white/[0.08] disabled:opacity-50 touch:h-9'

/** Sign in with ChatGPT, so Director runs can take the ChatGPT plan route instead of Azure. */
function ChatGptPlan() {
  const [s, setS] = useState<ChatGptStatus | null>(null)
  const [waiting, setWaiting] = useState(false)
  const [pasted, setPasted] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    chatgptApi.status().then(setS, () => setError('ChatGPT sign-in status unavailable'))
  }, [])
  useEffect(() => {
    if (!waiting) return
    const poll = window.setInterval(() => {
      chatgptApi.status().then((n) => {
        setS(n)
        if (n.signedIn) setWaiting(false)
      }, () => undefined)
    }, 3000)
    const giveUp = window.setTimeout(() => setWaiting(false), 15 * 60_000)
    return () => {
      window.clearInterval(poll)
      window.clearTimeout(giveUp)
    }
  }, [waiting])
  const act = async (fn: () => Promise<ChatGptStatus>) => {
    setBusy(true)
    try {
      const n = await fn()
      setS(n)
      setError(n.note ?? null)
      if (n.signedIn) {
        setWaiting(false)
        setPasted('')
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Something went wrong; try again')
    } finally {
      setBusy(false)
    }
  }
  const signIn = async () => {
    const tab = window.open('', '_blank') // opened inside the click, so popup blockers let it through
    setBusy(true)
    try {
      const { url } = await chatgptApi.login()
      if (tab) {
        tab.opener = null
        tab.location.href = url
      } else window.open(url, '_blank', 'noopener')
      setWaiting(true)
      setError(null)
    } catch (e) {
      tab?.close()
      setError(e instanceof Error ? e.message : 'Could not start the sign-in')
    } finally {
      setBusy(false)
    }
  }
  const hint = 'px-1.5 text-[11px] leading-snug text-white/40'
  return (
    <>
      <div className={sectionCls}>
        <KeyRound className="size-3" /> ChatGPT plan
      </div>
      {!s ? (
        <p className={cn(hint, 'py-1')}>{error ?? 'Loading…'}</p>
      ) : s.signedIn ? (
        <div className="space-y-1.5 px-1.5 py-1">
          <div className="flex items-center gap-2">
            <span className="min-w-0 flex-1 truncate text-[12.5px] text-white/85">{s.email ?? 'Signed in'}</span>
            <button type="button" className={smallBtnCls} disabled={busy} onClick={() => void act(chatgptApi.logout)}>
              Sign out
            </button>
          </div>
          {!s.planUsage ? (
            <p className="text-[11px] leading-snug text-amber-200/80">ChatGPT plan usage was not granted at sign-in. Sign out and in again to allow it.</p>
          ) : s.paused ? (
            <div className="flex items-start gap-2">
              <p className="min-w-0 flex-1 text-[11px] leading-snug text-amber-200/80">
                Paused: {s.paused.reason}. Director runs on the ChatGPT plan route stop until you resume; switch them to Azure meanwhile.
              </p>
              <button type="button" className={smallBtnCls} disabled={busy} onClick={() => void act(chatgptApi.resume)}>
                Resume
              </button>
            </div>
          ) : (
            <p className="flex items-start gap-1.5 text-[11px] leading-snug text-white/45">
              <span className="mt-[5px]">
                <Dot tone="ok" />
              </span>
              <span>Ready. Pick the ChatGPT plan route for GPT-6.1 Sol in the Director. There is no fallback: when the plan runs out, the run stops until you switch it to Azure.</span>
            </p>
          )}
          <a href={s.usageUrl} target="_blank" rel="noopener noreferrer" className="inline-block text-[11px] text-accent/80 hover:text-accent">
            Manage usage
          </a>
        </div>
      ) : (
        <div className="space-y-1.5 px-1.5 py-1">
          <p className="text-[11px] leading-snug text-white/40">
            Director runs can take a ChatGPT plan route (Plus or Pro) instead of Azure.
            {s.needsSignIn && <span className="block pt-0.5 text-amber-200/80">{s.needsSignIn}</span>}
          </p>
          <button type="button" className={smallBtnCls} disabled={busy} onClick={() => void signIn()}>
            Sign in with ChatGPT
          </button>
          {waiting && (
            <div className="space-y-1">
              <p className="text-[11px] leading-snug text-white/40">
                Finish in the new tab. It returns to {new URL(s.redirectUri).host}; if that page does not load (the port is not forwarded to this computer), paste its
                address here:
              </p>
              <div className="flex gap-1.5">
                <input
                  value={pasted}
                  onChange={(e) => setPasted(e.target.value)}
                  placeholder={`${s.redirectUri}?code=…`}
                  className="h-7 min-w-0 flex-1 rounded-md border border-white/[0.08] bg-white/[0.03] px-2 text-[11.5px] text-white/85 outline-none focus:border-accent/50 touch:h-9"
                />
                <button type="button" className={smallBtnCls} disabled={busy || !pasted.includes('code=')} onClick={() => void act(() => chatgptApi.callback(pasted))}>
                  Finish
                </button>
              </div>
            </div>
          )}
        </div>
      )}
      {s && error && <p className={cn(hint, 'pb-1 text-amber-200/80')}>{error}</p>}
    </>
  )
}

/** Model, reasoning effort and per-feature thinking, shown under the LLM status. */
function LlmControls({ state }: { state: LlmState }) {
  const s = state.settings
  if (!s) return <div className="px-2.5 py-2 text-[11.5px] text-white/40">{state.error ?? (isMock ? 'Not available in mock mode' : 'Loading…')}</div>
  const model = s.options.models.find((m) => m.id === s.llm.model)
  const hosted = !!model?.efforts
  const groups = [...new Set(s.options.models.map((m) => m.group))]
  return (
    <div className="px-1 pb-1">
      <div className={sectionCls}>
        <Cpu className="size-3" /> Model
      </div>
      <div role="radiogroup" aria-label="LLM model" className="px-0.5">
        {groups.map((g) => (
          <div key={g} className="pb-0.5">
            <div className="px-2 pt-1 pb-0.5 text-[10px] font-medium text-white/30">{g}</div>
            {s.options.models
              .filter((m) => m.group === g)
              .map((m) => {
                const active = m.id === s.llm.model
                return (
                  <button
                    key={m.id}
                    type="button"
                    role="radio"
                    aria-checked={active}
                    disabled={!m.available}
                    title={m.available ? undefined : 'No API key for this provider in .env'}
                    onClick={() => !active && void state.patch({ model: m.id })}
                    className={cn(
                      'flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left text-[12.5px] transition touch:min-h-10',
                      active ? 'bg-white/[0.09] text-white' : 'text-white/60 hover:bg-white/[0.04] hover:text-white/85',
                      !m.available && 'opacity-40',
                    )}
                  >
                    <span className={cn('size-3 shrink-0 rounded-full border', active ? 'border-accent bg-accent' : 'border-white/30')} />
                    <span className="min-w-0 flex-1 truncate">{m.label}</span>
                  </button>
                )
              })}
          </div>
        ))}
      </div>
      {hosted && (
        <p className="px-2 pt-1 text-[11px] leading-snug text-white/40">
          {model?.provider === 'gemini' ? 'Free tier: about 5 requests a minute. ' : ''}
          When {model?.label} is busy or fails, the local Qwen model answers instead.
          {!model?.video && ' Reference videos are always watched by Qwen (this model takes no video).'}
        </p>
      )}
      <div className={sectionCls}>
        <Lock className="size-3" /> Confidential
      </div>
      <div className="flex items-start gap-3 rounded-lg px-1.5 py-1.5">
        <div className="min-w-0 flex-1 text-[11px] leading-snug text-white/40">
          {hosted
            ? `${model?.label} plans redacted studio scenes and writes redacted Generate briefs; explicit details and reference media stay on this server, written back by local Qwen. Reference analysis runs locally.`
            : 'With local Qwen selected nothing leaves this server anyway. Pick a hosted model to plan studio scenes with it while explicit details stay here.'}
        </div>
        <span className="pt-0.5">
          <Switch label="Confidential mode" checked={s.llm.confidential} onChange={(v) => void state.patch({ confidential: v })} />
        </span>
      </div>
      <div className={sectionCls}>
        <Brain className="size-3" /> Thinking effort
      </div>
      <div className="px-1">
        <Segmented<Effort>
          ariaLabel="Thinking effort"
          size="sm"
          value={s.llm.effort}
          onChange={(effort) => void state.patch({ effort })}
          options={s.options.efforts.map((e) => ({ value: e, label: EFFORT_LABEL[e] }))}
        />
        <p className="px-1 pt-1 text-[11px] leading-snug text-white/40">
          {hosted && model?.efforts
            ? `${model.label} gets reasoning_effort “${model.efforts[s.llm.effort]}” where thinking is on below, “${model.efforts.off}” elsewhere.`
            : 'Qwen thinks or not, with no levels; the effort applies to the hosted models.'}
        </p>
      </div>
      <div className={sectionCls}>Think for</div>
      {THINKING_ROWS.map((r) => (
        <div key={r.use} className="flex items-start gap-3 rounded-lg px-1.5 py-1.5">
          <div className="min-w-0 flex-1">
            <div className="text-[12.5px] font-medium text-white/85">{r.label}</div>
            <div className="mt-0.5 text-[11px] leading-snug text-white/40">{r.hint}</div>
          </div>
          <span className="pt-0.5">
            <Switch label={`Thinking for ${r.label}`} checked={s.llm.thinking[r.use]} onChange={(v) => void state.patch({ thinking: { [r.use]: v } })} />
          </span>
        </div>
      ))}
      <ChatGptPlan />
      {state.error && <div className="px-1.5 pb-1 text-[11px] text-amber-200/80">{state.error}</div>}
    </div>
  )
}

/** Desktop LLM pill: opens model, effort and thinking settings. */
function LlmPill({ info, llm }: { info: PillInfo; llm: LlmState }) {
  const [open, setOpen] = useState(false)
  const ref = useClickOutside(open, () => setOpen(false))
  return (
    <div ref={ref} className="relative">
      <button
        type="button"
        aria-haspopup="true"
        aria-expanded={open}
        title={`${info.tip}. Click for model and thinking settings.`}
        onClick={() => setOpen((o) => !o)}
        className={cn('inline-flex h-7 items-center gap-1.5 rounded-full border px-2.5 text-[11.5px] font-medium transition-colors hover:border-white/20', toneCls(info.tone))}
      >
        <Dot tone={info.tone} />
        {info.label}
        {llm.settings?.llm.confidential && <Lock aria-label="Confidential mode on" className="size-3 text-accent" />}
        {llm.settings && (
          <span className="inline-flex items-center gap-0.5 text-white/45">
            <Brain className="size-3" />
            {EFFORT_LABEL[llm.settings.llm.effort]}
          </span>
        )}
        <ChevronDown className={cn('size-3 text-white/40 transition-transform', open && 'rotate-180')} />
      </button>
      {open && (
        <div className="toast-in scroll-thin absolute top-full right-0 z-50 mt-2 max-h-[calc(100vh-5rem)] w-[20rem] overflow-y-auto rounded-xl border border-white/10 bg-[#18181b]/98 p-1 shadow-2xl shadow-black/70 backdrop-blur">
          <div className="px-2.5 pt-1.5 pb-1 text-[11.5px] leading-snug text-white/50">{info.tip}</div>
          <LlmControls state={llm} />
        </div>
      )}
    </div>
  )
}

function llmShortName(health: { llm_model?: string }, settings: Settings | null): string {
  const id = settings?.llm.model ?? health.llm_model ?? 'qwen'
  if (id === 'qwen') return 'Qwen'
  return settings?.options.models.find((m) => m.id === id)?.label ?? id
}

type Tone = 'ok' | 'warn' | 'bad' | 'idle'
type PillInfo = { id?: string; label: string; tone: Tone; tip: string }

const TONE_RANK: Record<Tone, number> = { ok: 0, idle: 1, warn: 2, bad: 3 }

function Dot({ tone }: { tone: Tone }) {
  return (
    <span className="relative flex size-1.5 shrink-0">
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
  )
}

const toneCls = (tone: Tone) =>
  cn(
    tone === 'ok' && 'border-white/[0.08] bg-white/[0.03] text-white/70',
    tone === 'warn' && 'border-amber-400/25 bg-amber-400/[0.08] text-amber-200',
    tone === 'bad' && 'border-rose-400/25 bg-rose-400/[0.08] text-rose-200',
    tone === 'idle' && 'border-white/[0.06] bg-white/[0.02] text-white/35',
  )

function Pill({ label, tone, tip }: PillInfo) {
  return (
    <Tooltip side="bottom" align="end" content={tip}>
      <span
        tabIndex={0}
        className={cn('inline-flex h-7 items-center gap-1.5 rounded-full border px-2.5 text-[11.5px] font-medium transition-colors', toneCls(tone))}
      >
        <Dot tone={tone} />
        {label}
      </span>
    </Tooltip>
  )
}

/** Small screens: one status dot (worst tone) that opens a popover with every check. */
function StatusPopover({ pills, mock, llm }: { pills: PillInfo[]; mock: boolean; llm: LlmState }) {
  const [open, setOpen] = useState(false)
  const ref = useClickOutside(open, () => setOpen(false))
  const worst = pills.reduce<Tone>((w, p) => (TONE_RANK[p.tone] > TONE_RANK[w] ? p.tone : w), 'ok')
  const issues = pills.filter((p) => p.tone !== 'ok').length
  return (
    <div ref={ref} className="relative">
      <button
        type="button"
        data-testid="health-trigger"
        aria-haspopup="true"
        aria-expanded={open}
        aria-label={`System status: ${issues ? `${issues} issue${issues > 1 ? 's' : ''}` : 'all systems ready'}`}
        onClick={() => setOpen((o) => !o)}
        className={cn('inline-flex h-8 items-center gap-1.5 rounded-full border px-2.5 text-[11.5px] font-medium transition-colors touch:h-10 touch:px-3', toneCls(worst))}
      >
        <Dot tone={worst} />
        {issues > 0 && <span className="tabular-nums">{issues}</span>}
      </button>
      {open && (
        <div
          role="status"
          className="toast-in absolute top-full right-0 z-50 mt-2 scroll-thin max-h-[calc(100dvh-5rem)] w-[min(20rem,calc(100vw-1.5rem))] overflow-y-auto rounded-xl border border-white/10 bg-[#18181b]/98 p-1 shadow-2xl shadow-black/70 backdrop-blur"
        >
          <div className="px-2.5 pt-1.5 pb-1 text-[10.5px] font-medium tracking-wide text-white/35 uppercase">System status</div>
          {pills.map((p) => (
            <div key={p.label} className="flex items-start gap-2.5 rounded-lg px-2.5 py-2">
              <span className="mt-[5px]">
                <Dot tone={p.tone} />
              </span>
              <div className="min-w-0">
                <div className="text-[13px] font-medium text-white/85">{p.label}</div>
                <div className="mt-0.5 text-[11.5px] leading-snug text-white/45">{p.tip}</div>
              </div>
            </div>
          ))}
          {pills.some((p) => p.id === 'llm') && (
            <div className="border-t border-white/[0.06]">
              <LlmControls state={llm} />
            </div>
          )}
          {REPORT_URL && (
            <a
              href={REPORT_URL}
              target="_blank"
              rel="noopener noreferrer"
              className="flex items-center gap-2 border-t border-white/[0.06] px-2.5 py-2.5 text-[12.5px] font-medium text-white/75 hover:text-white sm:hidden"
            >
              <FileText className="size-3.5" /> QA report
            </a>
          )}
          {mock && <div className="border-t border-white/[0.06] px-2.5 py-2 text-[11.5px] text-sky-200/80">Mock mode — renders are simulated</div>}
        </div>
      )}
    </div>
  )
}

// Set in frontend/.env (not committed): the share link carries its own access token.
const REPORT_URL: string | undefined = import.meta.env.VITE_REPORT_URL

export type AppView = 'generate' | 'studio' | 'inpaint'

const VIEWS: Array<{ value: AppView; label: string; icon: typeof Sparkles }> = [
  { value: 'generate', label: 'Generate', icon: Sparkles },
  { value: 'studio', label: 'Studio', icon: Clapperboard },
  { value: 'inpaint', label: 'Inpaint', icon: Brush },
]

function ViewSwitch({ value, onChange }: { value: AppView; onChange: (v: AppView) => void }) {
  return (
    <div role="tablist" aria-label="Workspace" className="flex h-8 items-center rounded-lg border border-white/[0.08] bg-white/[0.03] p-0.5 touch:h-[46px]">
      {VIEWS.map(({ value: v, label, icon: Icon }) => {
        const active = v === value
        return (
          <button
            key={v}
            type="button"
            role="tab"
            aria-selected={active}
            aria-label={label}
            title={label}
            onClick={() => onChange(v)}
            className={cn(
              'inline-flex h-full items-center gap-1.5 rounded-md px-2 text-[12.5px] font-medium transition sm:px-2.5',
              active ? 'bg-white/[0.11] text-white shadow-sm shadow-black/40' : 'text-white/50 hover:bg-white/[0.04] hover:text-white/85',
            )}
          >
            <Icon className={cn('size-3.5 shrink-0', active && 'text-accent')} />
            <span className={cn(!active && 'max-sm:hidden')}>{label}</span>
          </button>
        )
      })}
    </div>
  )
}

export function TopBar({
  health,
  connected,
  mock,
  view,
  onViewChange,
  onOpenAssets,
}: {
  health: HealthState
  connected: boolean
  mock: boolean
  view: AppView
  onViewChange: (v: AppView) => void
  onOpenAssets: () => void
}) {
  const llm = useLlmSettings()
  let pills: PillInfo[]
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
      {
        id: 'llm',
        label: `LLM · ${llmShortName(h, llm.settings)}`,
        tone: h.llm ? 'ok' : 'warn',
        tip:
          h.llm_model && h.llm_model !== 'qwen'
            ? h.llm_remote
              ? `${llmShortName(h, llm.settings)} ready; local Qwen backs it up${h.llm_local ? '' : ' (offline now)'}`
              : h.llm_local
                ? 'Gemini unreachable; the local Qwen model answers instead'
                : 'Neither Gemini nor the local model is reachable — enhance may be skipped'
            : h.llm
              ? 'Brief compiler ready (local Qwen)'
              : 'Brief compiler (LLM) not ready — enhance may be skipped',
      },
      { label: 'ComfyUI', tone: h.comfy ? 'ok' : 'warn', tip: h.comfy ? 'Render engine ready' : 'ComfyUI not ready' },
    ]
  }
  const allPills: PillInfo[] =
    health.status === 'ok' && !connected ? [{ label: 'Live updates paused', tone: 'idle', tip: 'Reconnecting to /ws…' }, ...pills] : pills

  return (
    <header className="sticky top-0 z-[65] flex min-h-14 shrink-0 items-center justify-between border-b border-white/[0.06] bg-ink/80 px-3 pt-[max(0.5rem,env(safe-area-inset-top))] pb-2 backdrop-blur-xl sm:px-5">
      <a href={mock ? '/?mock=1' : '/'} className="flex shrink-0 items-center gap-2.5 rounded-lg" aria-label="H3 Studio home">
        <span className="flex size-7 items-center justify-center rounded-lg bg-accent text-[12px] font-black tracking-tight text-accent-ink shadow-[0_0_24px_-4px_rgb(198_255_61/0.6)]">
          H3
        </span>
        <span className="text-[15px] font-semibold tracking-tight text-white max-sm:hidden">
          H3 <span className="text-white/50">Studio</span>
        </span>
        {mock && (
          <span className="rounded-md border border-sky-400/25 bg-sky-400/10 px-1.5 py-px text-[10px] font-semibold tracking-wide text-sky-200 uppercase max-sm:hidden">
            Mock
          </span>
        )}
      </a>
      <nav className="mr-auto ml-2.5 flex min-w-0 items-center gap-2 border-l border-white/[0.07] pl-2.5 sm:ml-4 sm:pl-4" aria-label="Studio">
        <ViewSwitch value={view} onChange={onViewChange} />
        <button
          type="button"
          onClick={onOpenAssets}
          aria-haspopup="dialog"
          aria-label="Assets"
          title="Assets"
          className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-white/[0.08] bg-white/[0.03] px-2.5 text-[12.5px] font-medium text-white/75 transition hover:border-white/15 hover:bg-white/[0.07] hover:text-white max-sm:w-8 max-sm:justify-center max-sm:px-0 touch:h-10 max-sm:touch:w-10"
        >
          <LibraryBig className="size-3.5 shrink-0" />
          <span className="max-sm:hidden">Assets</span>
        </button>
        {REPORT_URL && (
          <a
            href={REPORT_URL}
            target="_blank"
            rel="noopener noreferrer"
            aria-label="QA report"
            title="Before vs after QA report"
            className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-white/[0.08] bg-white/[0.03] px-2.5 text-[12.5px] font-medium text-white/75 transition hover:border-white/15 hover:bg-white/[0.07] hover:text-white max-sm:hidden touch:h-10"
          >
            <FileText className="size-3.5 shrink-0" />
            Report
          </a>
        )}
      </nav>
      <div className="ml-2 shrink-0 lg:hidden">
        <StatusPopover pills={allPills} mock={mock} llm={llm} />
      </div>
      <div className="ml-3 flex min-w-0 flex-wrap items-center justify-end gap-1.5 max-lg:hidden">
        {allPills.map((p) => (p.id === 'llm' ? <LlmPill key={p.id} info={p} llm={llm} /> : <Pill key={p.label} {...p} />))}
      </div>
    </header>
  )
}
