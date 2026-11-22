import { useEffect, useRef, useState } from 'react'
import {
  ArrowLeftToLine,
  ArrowRightToLine,
  Ban,
  Check,
  ExternalLink,
  Gauge,
  Layers,
  Loader2,
  Minus,
  MoreHorizontal,
  Play,
  Plus,
  Scissors,
  Sparkles,
  Trash2,
  X,
} from 'lucide-react'
import { useClickOutside, DeleteButton } from '../components/JobControls'
import { cn, resLabel } from '../lib/utils'
import { clipSeconds, isLive, isTypingTarget, minutes, sec, STATUS_TONE } from './lib'
import { latestCut } from './Preview'
import type { Clip, CutResolution, Scene, Take } from './types'
import type { StudioApi } from './useStudio'
import { Badge, BottomSheet, Btn, inputCls, ProgressBar, Seg, SheetItem, textareaCls, Thumb, useIsMobile } from './ui'

type ExtendKind = 'sequel' | 'prequel'

function MasterMenu({ take, onMaster }: { take: Take; onMaster: (r: '1080p' | '2k') => void }) {
  const [open, setOpen] = useState(false)
  const ref = useClickOutside(open, () => setOpen(false))
  return (
    <div ref={ref} className="relative">
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        aria-expanded={open}
        title="Master (upscale)"
        className="inline-flex h-6 items-center gap-1 rounded-md px-1.5 text-[10.5px] font-medium text-white/55 transition hover:bg-white/[0.07] hover:text-white"
      >
        <Sparkles className="size-3" /> Master
      </button>
      {open && (
        <div className="animate-pop-in absolute bottom-full left-0 z-30 mb-1 w-28 rounded-lg border border-white/10 bg-[#17171a] p-1 shadow-xl shadow-black/60">
          {(['1080p', '2k'] as const).map((r) => {
            const up = take.upscales?.find((u) => u.resolution === r)
            const busy = up && isLive(up.status)
            return (
              <button
                key={r}
                type="button"
                disabled={!!busy}
                onClick={() => {
                  setOpen(false)
                  onMaster(r)
                }}
                className="flex w-full items-center justify-between rounded-md px-2 py-1 text-left text-[11.5px] text-white/80 transition hover:bg-white/[0.07] disabled:opacity-40"
              >
                {resLabel(r)}
                {up?.status === 'done' && <span className="text-[10px] text-emerald-300/80">done</span>}
                {busy && <Loader2 className="size-3 animate-spin" />}
              </button>
            )
          })}
        </div>
      )}
    </div>
  )
}

function TakeCard({
  take,
  n,
  selected,
  busy,
  onSelect,
  onExtend,
  onMaster,
  onCancel,
  onDelete,
  onMenu,
}: {
  take: Take
  n: number
  selected: boolean
  busy: boolean
  onSelect: () => void
  onExtend: (k: ExtendKind) => void
  onMaster: (r: '1080p' | '2k') => void
  onCancel: () => void
  onDelete: () => void
  onMenu: () => void
}) {
  const live = isLive(take.status)
  return (
    <div
      className={cn(
        'w-[176px] shrink-0 overflow-hidden rounded-lg border bg-white/[0.02] transition max-lg:w-auto max-lg:min-w-0 max-lg:rounded-xl',
        selected ? 'border-accent/60 shadow-[0_0_0_1px_rgb(198_255_61/0.25)]' : 'border-white/[0.07] hover:border-white/20',
      )}
    >
      <button type="button" onClick={onSelect} aria-pressed={selected} className="relative block aspect-video w-full" title={`Use take ${take.take}${n <= 9 ? ` (key ${n})` : ''}`}>
        <Thumb src={take.thumb_url} className="size-full" />
        <span className={cn('absolute top-1 left-1 rounded px-1 text-[10.5px] font-semibold tabular-nums backdrop-blur', selected ? 'bg-accent text-accent-ink' : 'bg-black/65 text-white/90')}>
          {n <= 9 ? n : `#${take.take}`}
        </span>
        {live && (
          <span className="absolute inset-0 flex flex-col items-center justify-center gap-1 bg-black/45 text-[11px] text-white/80">
            <Loader2 className="size-4 animate-spin text-accent" />
            {take.status === 'queued' ? (take.queue_position != null ? `Queued · ${take.queue_position} ahead` : 'Queued') : (take.stage ?? 'Rendering')}
          </span>
        )}
        {take.status === 'error' && (
          <span className="absolute inset-0 flex items-center justify-center bg-rose-950/70 p-2 text-center text-[10.5px] leading-snug text-rose-100/90" title={take.error ?? ''}>
            <span className="line-clamp-3">{take.error ?? 'Render failed'}</span>
          </span>
        )}
        {(take.upscales ?? []).length > 0 && (
          <span className="absolute right-1 bottom-1 flex gap-0.5">
            {take.upscales.map((u) => (
              <span
                key={u.job_id}
                className={cn('rounded px-1 text-[9.5px] font-semibold backdrop-blur', u.status === 'done' ? 'bg-emerald-400/80 text-black' : isLive(u.status) ? 'bg-black/70 text-accent' : 'bg-black/70 text-rose-200')}
                title={`${resLabel(u.resolution)} master · ${u.status}${isLive(u.status) ? ` ${Math.round(u.progress * 100)}%` : ''}`}
              >
                {resLabel(u.resolution)}
                {isLive(u.status) ? ` ${Math.round(u.progress * 100)}%` : ''}
              </span>
            ))}
          </span>
        )}
      </button>
      {live && <ProgressBar value={take.progress} className="rounded-none" />}
      <div className="px-1.5 pt-1 pb-1.5 max-lg:py-1 max-lg:pr-1">
        <div className="flex items-center gap-1 text-[10.5px] text-white/45 tabular-nums max-lg:text-[11.5px]">
          <Badge className={STATUS_TONE[take.status]}>{take.status === 'running' ? `${Math.round(take.progress * 100)}%` : take.status}</Badge>
          <span className="truncate">seed {take.seed ?? '—'}</span>
          {busy && <Loader2 className="ml-auto size-3 shrink-0 animate-spin" />}
          <button
            type="button"
            onClick={onMenu}
            aria-label={`Take ${take.take} actions`}
            className={cn('flex size-10 shrink-0 items-center justify-center rounded-lg text-white/60 transition active:bg-white/[0.08] lg:hidden', !busy && 'ml-auto')}
          >
            <MoreHorizontal className="size-4" />
          </button>
        </div>
        <div className="mt-1 flex flex-wrap items-center gap-0.5 max-lg:hidden">
          {take.status === 'done' && (
            <>
              <button
                type="button"
                onClick={() => onExtend('prequel')}
                title="Add prequel"
                className="inline-flex h-6 items-center gap-1 rounded-md px-1.5 text-[10.5px] font-medium text-white/55 transition hover:bg-white/[0.07] hover:text-white"
              >
                <ArrowLeftToLine className="size-3" /> Pre
              </button>
              <button
                type="button"
                onClick={() => onExtend('sequel')}
                title="Add sequel"
                className="inline-flex h-6 items-center gap-1 rounded-md px-1.5 text-[10.5px] font-medium text-white/55 transition hover:bg-white/[0.07] hover:text-white"
              >
                Seq <ArrowRightToLine className="size-3" />
              </button>
              <MasterMenu take={take} onMaster={onMaster} />
            </>
          )}
          {live && (
            <button
              type="button"
              onClick={onCancel}
              className="inline-flex h-6 items-center gap-1 rounded-md px-1.5 text-[10.5px] font-medium text-white/55 transition hover:bg-rose-500/15 hover:text-rose-200"
            >
              <Ban className="size-3" /> Cancel
            </button>
          )}
          <span className="ml-auto scale-90">
            <DeleteButton onConfirm={onDelete} />
          </span>
        </div>
      </div>
    </div>
  )
}

const EXTEND_MIN_S = 5
const EXTEND_MAX_S = 15

function ExtendForm({
  kind,
  onSubmit,
  onClose,
  busy,
  sheet,
}: {
  kind: ExtendKind
  onSubmit: (prompt: string, seconds: number) => void
  onClose: () => void
  busy: boolean
  sheet?: boolean
}) {
  const [prompt, setPrompt] = useState('')
  const [seconds, setSeconds] = useState(8)
  const [typed, setTyped] = useState<string | null>(null) // the Seconds box while typing; clamped on blur or submit
  const clampS = (s: number) => Math.min(EXTEND_MAX_S, Math.max(EXTEND_MIN_S, s))
  const commitSeconds = () => {
    const n = typed == null ? seconds : clampS(Number(typed) || seconds)
    setTyped(null)
    setSeconds(n)
    return n
  }
  if (sheet) {
    return (
      <form
        className="space-y-3"
        onSubmit={(e) => {
          e.preventDefault()
          onSubmit(prompt.trim(), seconds)
        }}
      >
        <textarea
          value={prompt}
          rows={3}
          onChange={(e) => setPrompt(e.target.value)}
          placeholder={kind === 'sequel' ? 'What happens next…' : 'What happens before…'}
          aria-label={`${kind} direction`}
          className={cn(textareaCls, 'resize-none py-2 leading-snug')}
        />
        <div className="flex items-center gap-2">
          <span className="text-[13px] text-white/55">Length</span>
          <div className="ml-auto flex items-center rounded-lg border border-white/[0.08] bg-white/[0.03]">
            <button type="button" aria-label="Shorter" disabled={seconds <= EXTEND_MIN_S} onClick={() => setSeconds((s) => clampS(s - 0.5))} className="flex size-10 items-center justify-center text-white/60 disabled:opacity-30">
              <Minus className="size-4" />
            </button>
            <span className="w-14 text-center text-[15px] font-medium text-white/85 tabular-nums" aria-live="polite">
              {sec(seconds)} s
            </span>
            <button type="button" aria-label="Longer" disabled={seconds >= EXTEND_MAX_S} onClick={() => setSeconds((s) => clampS(s + 0.5))} className="flex size-10 items-center justify-center text-white/60 disabled:opacity-30">
              <Plus className="size-4" />
            </button>
          </div>
        </div>
        <Btn type="submit" variant="primary" busy={busy} className="w-full">
          Add {kind}
        </Btn>
      </form>
    )
  }
  return (
    <form
      className="animate-fade-in flex flex-wrap items-center gap-1.5 rounded-lg border border-violet-400/20 bg-violet-400/[0.05] p-1.5"
      onSubmit={(e) => {
        e.preventDefault()
        onSubmit(prompt.trim(), commitSeconds())
      }}
    >
      <span className="px-1 text-[11.5px] font-medium text-violet-200/90">{kind === 'sequel' ? 'Sequel' : 'Prequel'}</span>
      <input
        autoFocus
        value={prompt}
        onChange={(e) => setPrompt(e.target.value)}
        placeholder={kind === 'sequel' ? 'What happens next…' : 'What happens before…'}
        aria-label={`${kind} direction`}
        className={cn(inputCls, 'min-w-[200px] flex-1')}
      />
      <label className="flex items-center gap-1 text-[11px] text-white/45">
        <input
          type="number"
          min={5}
          max={15}
          step={0.5}
          value={typed ?? seconds}
          onChange={(e) => setTyped(e.target.value)}
          onBlur={commitSeconds}
          aria-label="Seconds"
          className={cn(inputCls, 'no-spin w-14 tabular-nums')}
        />
        s
      </label>
      <Btn type="submit" variant="primary" busy={busy}>
        Add {kind}
      </Btn>
      <Btn variant="ghost" onClick={onClose} aria-label="Close">
        <X className="size-3.5" />
      </Btn>
    </form>
  )
}

/** Phone replacement for the take card's hover-sized action row. */
function TakeSheet({
  take,
  title,
  selected,
  onClose,
  onSelect,
  onExtend,
  onMaster,
  onCancel,
  onDelete,
}: {
  take: Take
  title: string
  selected: boolean
  onClose: () => void
  onSelect: () => void
  onExtend: (k: ExtendKind) => void
  onMaster: (r: '1080p' | '2k') => void
  onCancel: () => void
  onDelete: () => void
}) {
  const [armed, setArmed] = useState(false)
  const done = take.status === 'done'
  const act = (fn: () => void) => () => {
    onClose()
    fn()
  }
  return (
    <BottomSheet title={title} onClose={onClose}>
      <div className="space-y-0.5">
        {done && (
          <SheetItem icon={<Check className="size-4" />} disabled={selected} hint={selected ? 'in use' : undefined} onClick={act(onSelect)}>
            Use this take
          </SheetItem>
        )}
        {done && (
          <>
            <SheetItem icon={<ArrowLeftToLine className="size-4" />} onClick={act(() => onExtend('prequel'))}>
              Add prequel
            </SheetItem>
            <SheetItem icon={<ArrowRightToLine className="size-4" />} onClick={act(() => onExtend('sequel'))}>
              Add sequel
            </SheetItem>
            {(['1080p', '2k'] as const).map((r) => {
              const up = take.upscales?.find((u) => u.resolution === r)
              const busy = !!up && isLive(up.status)
              return (
                <SheetItem
                  key={r}
                  icon={busy ? <Loader2 className="size-4 animate-spin" /> : <Sparkles className="size-4" />}
                  disabled={busy}
                  hint={up?.status === 'done' ? 'done' : busy ? `${Math.round(up.progress * 100)}%` : up?.status === 'error' ? 'failed' : undefined}
                  onClick={act(() => onMaster(r))}
                >
                  Master {resLabel(r)}
                </SheetItem>
              )
            })}
          </>
        )}
        {isLive(take.status) && (
          <SheetItem icon={<Ban className="size-4" />} tone="danger" onClick={act(onCancel)}>
            Cancel render
          </SheetItem>
        )}
        <SheetItem
          icon={<Trash2 className="size-4" />}
          tone={armed ? 'armed' : 'danger'}
          onClick={() => (armed ? act(onDelete)() : setArmed(true))}
        >
          {armed ? 'Tap again to delete' : 'Delete take'}
        </SheetItem>
      </div>
    </BottomSheet>
  )
}

function ClipLane({ scene, clipId, onSelect }: { scene: Scene; clipId: string | null; onSelect: (id: string) => void }) {
  const total = scene.clips.reduce((n, c) => n + clipSeconds(c), 0) || 1
  return (
    <div className="flex h-9 min-w-0 flex-1 gap-0.5 overflow-hidden rounded-md max-lg:hidden">
      {scene.clips.map((c, i) => {
        const take = c.takes.find((t) => t.id === c.selectedTake)
        const live = c.takes.find((t) => t.status === 'running')
        return (
          <button
            key={c.id}
            type="button"
            onClick={() => onSelect(c.id)}
            title={`c${i + 1} · ${sec(clipSeconds(c))} s · ${c.status}`}
            style={{ flexGrow: Math.max(0.5, clipSeconds(c) / total) * 100, flexBasis: 0 }}
            className={cn('relative min-w-[28px] overflow-hidden border transition', c.id === clipId ? 'border-accent/70' : 'border-white/[0.06] hover:border-white/25', c.kind !== 'scene' && 'bg-violet-500/10')}
          >
            {take?.thumb_url && <img src={take.thumb_url} alt="" className="absolute inset-0 size-full object-cover opacity-70" />}
            <span className="relative z-10 px-1 text-[10px] font-semibold text-white/90 tabular-nums [text-shadow:0_1px_2px_black]">c{i + 1}</span>
            {live && <span className="absolute inset-x-0 bottom-0 h-0.5 bg-accent" style={{ width: `${Math.round(live.progress * 100)}%` }} />}
            {c.stale && <span className="absolute top-0.5 right-0.5 size-1.5 rounded-full bg-amber-300" />}
          </button>
        )
      })}
    </div>
  )
}

export function Timeline({
  studio,
  scene,
  clip,
  active,
  onSelectClip,
}: {
  studio: StudioApi
  scene: Scene
  clip: Clip | null
  active: boolean
  onSelectClip: (id: string) => void
}) {
  const isMobile = useIsMobile()
  const [extend, setExtend] = useState<{ takeId: string; kind: ExtendKind } | null>(null)
  const [menuTakeId, setMenuTakeId] = useState<string | null>(null)
  const [stitchRes, setStitchRes] = useState<CutResolution>('draft')
  const estimate = studio.estimates[scene.id]
  const cut = latestCut(scene)
  const clipRef = useRef(clip)
  clipRef.current = clip
  const { selectTake } = studio
  const clipLabel = clip ? `c${scene.clips.findIndex((c) => c.id === clip.id) + 1}` : ''
  const menuIdx = clip && menuTakeId ? clip.takes.findIndex((t) => t.id === menuTakeId) : -1
  const menuTake = clip && menuIdx >= 0 ? clip.takes[menuIdx] : null
  const extendIdx = clip && extend ? clip.takes.findIndex((t) => t.id === extend.takeId) : -1

  useEffect(() => {
    setExtend(null)
    setMenuTakeId(null)
  }, [clip?.id])

  const submitExtend = async (prompt: string, seconds: number) => {
    if (!extend) return
    const body = { prompt: prompt || undefined, seconds }
    const ok = extend.kind === 'sequel' ? await studio.addSequel(extend.takeId, body) : await studio.addPrequel(extend.takeId, body)
    if (ok) setExtend(null)
  }

  useEffect(() => {
    if (!active) return
    const onKey = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.metaKey || e.ctrlKey || e.altKey || isTypingTarget(e.target)) return
      if (document.querySelector('[aria-modal="true"]')) return
      const n = Number(e.key)
      const c = clipRef.current
      if (!c || !Number.isInteger(n) || n < 1 || n > 9) return
      const take = c.takes[n - 1]
      if (!take) return
      e.preventDefault()
      if (take.id !== c.selectedTake) void selectTake(c.id, take.id)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [active, selectTake])

  return (
    <div className="space-y-2 max-lg:flex max-lg:flex-col max-lg:gap-4 max-lg:space-y-0">
      {/* On phones this row dissolves: the clip strip above replaces the lane and the cut controls move to the end. */}
      <div className="flex flex-wrap items-center gap-2 max-lg:contents">
        <span className="text-[11px] font-semibold tracking-[0.08em] text-white/40 uppercase max-lg:hidden">Timeline</span>
        {scene.clips.length > 0 ? (
          <ClipLane scene={scene} clipId={clip?.id ?? null} onSelect={onSelectClip} />
        ) : (
          <span className="flex-1 text-[11.5px] text-white/30 max-lg:hidden">Compile the scene to see its clips here.</span>
        )}
        <div className="flex flex-wrap items-center gap-1.5 max-lg:order-last max-lg:gap-2 max-lg:rounded-xl max-lg:border max-lg:border-white/[0.07] max-lg:bg-white/[0.02] max-lg:p-2.5">
          <span className="w-full text-[11px] font-semibold tracking-[0.08em] text-white/40 uppercase lg:hidden">Scene cut</span>
          <Btn
            size={isMobile ? 'md' : 'sm'}
            className="max-lg:order-2 max-lg:flex-1"
            icon={<Gauge className="size-3.5" />}
            busy={studio.isBusy(`estimate:${scene.id}`)}
            onClick={() => void studio.estimateScene(scene.id)}
            disabled={!scene.clips.length}
          >
            Estimate
          </Btn>
          {estimate && (
            <span className="text-[11px] text-white/55 tabular-nums max-lg:order-3 max-lg:text-[12px]" title="Remaining GPU time for un-rendered clips, and jobs queued ahead of this scene">
              ≈ {minutes(estimate.totalS)} · {estimate.queueAhead} ahead
            </span>
          )}
          <Seg
            ariaLabel="Stitch resolution"
            className="w-[150px] max-lg:order-1 max-lg:w-full"
            value={stitchRes}
            onChange={setStitchRes}
            options={[
              { value: 'draft', label: 'Draft' },
              { value: '1080p', label: '1080p' },
              { value: '2k', label: '2K' },
            ]}
          />
          <Btn
            size={isMobile ? 'md' : 'sm'}
            className="max-lg:order-2 max-lg:flex-1"
            icon={<Scissors className="size-3.5" />}
            busy={studio.isBusy(`stitch:${scene.id}`)}
            disabled={!scene.clips.some((c) => c.selectedTake)}
            title="Join the selected takes into one scene cut"
            onClick={() => void studio.stitchScene(scene.id, stitchRes)}
          >
            Stitch
          </Btn>
          {cut?.status === 'done' && cut.url ? (
            <a
              href={cut.url}
              target="_blank"
              rel="noreferrer"
              className="inline-flex h-7 items-center gap-1 rounded-lg px-2 text-[11.5px] font-medium text-accent/90 transition hover:bg-accent/10 max-lg:order-3 max-lg:h-10 max-lg:text-[13px]"
            >
              <ExternalLink className="size-3" /> {cut.resolution} cut
            </a>
          ) : cut?.status === 'running' ? (
            <span className="inline-flex items-center gap-1 text-[11px] text-white/50 max-lg:order-3 max-lg:text-[12px]">
              <Loader2 className="size-3 animate-spin" /> stitching {cut.resolution}
            </span>
          ) : cut?.status === 'error' ? (
            <span className="text-[11px] text-rose-300/80 max-lg:order-3 max-lg:text-[12px]" title={cut.error ?? ''}>
              cut failed
            </span>
          ) : null}
        </div>
      </div>

      {clip && (
        <div className="space-y-1.5 max-lg:space-y-2">
          <div className="flex flex-wrap items-center gap-2 text-[11.5px] text-white/50 max-lg:gap-x-2 max-lg:gap-y-1.5 max-lg:text-[12.5px]">
            <span className="inline-flex items-center gap-1 font-medium text-white/75">
              <Layers className="size-3.5" />
              Takes · {clipLabel}
            </span>
            <span className="tabular-nums">
              {sec(clipSeconds(clip))} s · {clip.takes.length} take{clip.takes.length === 1 ? '' : 's'}
              {clip.pendingTakes > 0 && ` · ${clip.pendingTakes} pending`}
            </span>
            {clip.waitingFor && <span className="text-sky-200/70">waits for {`c${scene.clips.findIndex((c) => c.id === clip.waitingFor) + 1}`}</span>}
            {clip.takes.length > 1 && <span className="text-white/30 max-lg:hidden">Keys 1-9 pick a take</span>}
            <span className="ml-auto flex items-center gap-1.5 max-lg:ml-0 max-lg:w-full max-lg:gap-2">
              {clip.kind !== 'scene' && (
                <Btn
                  size={isMobile ? 'md' : 'sm'}
                  variant="danger"
                  className="max-lg:flex-1"
                  busy={studio.isBusy(`clip:${clip.id}`)}
                  onClick={() => void studio.deleteClip(clip.id)}
                >
                  Remove {clip.kind}
                </Btn>
              )}
              <Btn
                size={isMobile ? 'md' : 'sm'}
                className="max-lg:flex-1"
                icon={<Play className="size-3" />}
                busy={studio.isBusy(`clip:${clip.id}`)}
                onClick={() => void studio.renderClip(clip.id, clip.resolvedConfig.takes)}
              >
                {clip.takes.length ? 'More takes' : 'Render clip'}
              </Btn>
            </span>
          </div>
          {extend && !isMobile && (
            <ExtendForm kind={extend.kind} busy={studio.isBusy(`take:${extend.takeId}`)} onClose={() => setExtend(null)} onSubmit={submitExtend} />
          )}
          {clip.takes.length === 0 ? (
            <p className="rounded-lg border border-dashed border-white/[0.08] px-3 py-4 text-center text-[11.5px] text-white/35 max-lg:text-[12.5px]">
              No takes for this clip yet. Render the scene or just this clip.
            </p>
          ) : (
            <div className="scroll-thin flex gap-2 overflow-x-auto pb-1 max-lg:grid max-lg:grid-cols-2 max-lg:overflow-visible max-lg:pb-0 sm:max-lg:grid-cols-3">
              {clip.takes.map((t, i) => (
                <TakeCard
                  key={t.id}
                  take={t}
                  n={i + 1}
                  selected={t.id === clip.selectedTake}
                  busy={studio.isBusy(`take:${t.id}`)}
                  onSelect={() => t.id !== clip.selectedTake && void studio.selectTake(clip.id, t.id)}
                  onExtend={(kind) => setExtend({ takeId: t.id, kind })}
                  onMaster={(r) => void studio.masterTake(t.id, r)}
                  onCancel={() => void studio.cancelTake(t.id)}
                  onDelete={() => void studio.deleteTake(t.id)}
                  onMenu={() => setMenuTakeId(t.id)}
                />
              ))}
            </div>
          )}
          {isMobile && clip.takes.length > 0 && <p className="text-[12px] text-white/30">Tap a take to use it in the cut; ⋯ for prequel, sequel and mastering.</p>}
        </div>
      )}
      {clip && menuTake && (
        <TakeSheet
          take={menuTake}
          title={`Take ${menuIdx + 1} · ${clipLabel}`}
          selected={menuTake.id === clip.selectedTake}
          onClose={() => setMenuTakeId(null)}
          onSelect={() => void studio.selectTake(clip.id, menuTake.id)}
          onExtend={(kind) => setExtend({ takeId: menuTake.id, kind })}
          onMaster={(r) => void studio.masterTake(menuTake.id, r)}
          onCancel={() => void studio.cancelTake(menuTake.id)}
          onDelete={() => void studio.deleteTake(menuTake.id)}
        />
      )}
      {extend && isMobile && (
        <BottomSheet title={`${extend.kind === 'sequel' ? 'Sequel' : 'Prequel'} from take ${extendIdx + 1} · ${clipLabel}`} onClose={() => setExtend(null)}>
          <ExtendForm sheet kind={extend.kind} busy={studio.isBusy(`take:${extend.takeId}`)} onClose={() => setExtend(null)} onSubmit={submitExtend} />
        </BottomSheet>
      )}
    </div>
  )
}
