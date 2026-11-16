import { useEffect, useMemo, useState } from 'react'
import { ChevronDown, ChevronRight, ListOrdered, MessageSquareQuote, Plus, Save, Trash2, Undo2, X } from 'lucide-react'
import { cn } from '../lib/utils'
import { lookOptions, sec } from './lib'
import type { Scene, Shot, StudioOptions, Subject } from './types'
import type { StudioApi } from './useStudio'
import { Btn, EmptyState, inputCls, SectionTitle, Select, textareaCls, useIsMobile, type Opt } from './ui'

const toOpts = (list: { id: string; label: string }[]): Opt[] => list.map((o) => ({ value: o.id, label: o.label }))

function NumInput({ value, onChange, ariaLabel, step = 0.1, min = 0, placeholder, className }: {
  value: number | null | undefined
  onChange: (v: number | null) => void
  ariaLabel: string
  step?: number
  min?: number
  placeholder?: string
  className?: string
}) {
  return (
    <input
      type="number"
      inputMode="decimal"
      aria-label={ariaLabel}
      step={step}
      min={min}
      placeholder={placeholder}
      value={value ?? ''}
      onChange={(e) => onChange(e.target.value === '' ? null : Number(e.target.value))}
      className={cn(inputCls, 'no-spin tabular-nums', className)}
    />
  )
}

interface ShotProps {
  shot: Shot
  n: number
  options: StudioOptions | null
  subjects: Subject[]
  onChange: (s: Shot) => void
  onRemove: () => void
}

function useShotEdit(shot: Shot, onChange: (s: Shot) => void) {
  const set = (patch: Partial<Shot>) => onChange({ ...shot, ...patch })
  const setCamera = (patch: NonNullable<Shot['camera']>) => {
    const next = { ...(shot.camera ?? {}), ...patch }
    const empty = !next.lens && !next.aperture && next.focalMm == null
    set({ camera: empty ? null : next })
  }
  return { set, setCamera }
}

/** Subject toggles plus read-only locked dialogue. */
function ShotChips({ shot, subjects, onChange, className }: { shot: Shot; subjects: Subject[]; onChange: (s: Shot) => void; className?: string }) {
  const { set } = useShotEdit(shot, onChange)
  const handles = subjects.map((s) => s.handle)
  return (
    <div className={cn('flex flex-wrap items-center gap-1 max-lg:gap-1.5', className)}>
      {handles.map((h) => {
        const on = shot.subjects.includes(h)
        return (
          <button
            key={h}
            type="button"
            aria-pressed={on}
            onClick={() => set({ subjects: on ? shot.subjects.filter((x) => x !== h) : [...shot.subjects, h] })}
            className={cn(
              'rounded-md border px-1.5 py-px text-[10.5px] transition max-lg:h-9 max-lg:rounded-lg max-lg:px-2.5 max-lg:text-[13px]',
              on ? 'border-accent/40 bg-accent/10 text-accent' : 'border-white/[0.06] text-white/35 hover:text-white/70 max-lg:border-white/[0.1] max-lg:text-white/50',
            )}
          >
            @{h}
          </button>
        )
      })}
      {shot.subjects.filter((h) => !handles.includes(h)).map((h) => (
        <span key={h} className="rounded-md border border-amber-400/25 px-1.5 py-px text-[10.5px] text-amber-200/80 max-lg:text-[12px]" title="Not in the library">
          @{h}
        </span>
      ))}
      {shot.dialogue.map((d, i) => (
        <span
          key={i}
          className="inline-flex max-w-full items-center gap-1 rounded-md bg-white/[0.04] px-1.5 py-px text-[10.5px] text-white/65 max-lg:py-1 max-lg:text-[12px]"
          title="Locked dialogue (edit in the scene prompt)"
        >
          <MessageSquareQuote className="size-3 shrink-0 text-violet-300/70" />
          <span className="font-medium text-white/80">{d.speaker ? `@${d.speaker}` : d.voiceover ? 'V.O.' : '—'}</span>
          <span className="truncate">“{d.line}”</span>
        </span>
      ))}
    </div>
  )
}

/** Performance direction and per-shot camera override. */
function ShotDetails({ shot, options, subjects, onChange, className }: { shot: Shot; options: StudioOptions | null; subjects: Subject[]; onChange: (s: Shot) => void; className?: string }) {
  const { set, setCamera } = useShotEdit(shot, onChange)
  const emotions = toOpts(lookOptions(options, 'emotion'))
  const lenses = [{ value: '', label: 'Scene lens' }, ...toOpts(lookOptions(options, 'lens'))]
  const apertures = [{ value: '', label: 'Scene aperture' }, ...toOpts(lookOptions(options, 'aperture'))]
  const handles = subjects.map((s) => s.handle)
  return (
    <div className={cn('animate-fade-in space-y-2', className)}>
      <div>
        <div className="mb-1 flex items-center text-[10.5px] text-white/40 max-lg:text-[12px]">
          Performance
          <button
            type="button"
            onClick={() =>
              set({
                performance: [...shot.performance, { subject: shot.subjects[0] ?? handles[0] ?? '', emotion: emotions[0]?.value ?? '', intensity: 2 }],
              })
            }
            className="ml-auto inline-flex items-center gap-0.5 rounded px-1 text-white/55 hover:bg-white/[0.06] hover:text-white max-lg:h-9 max-lg:rounded-lg max-lg:px-2.5 max-lg:text-[13px]"
          >
            <Plus className="size-3" /> Add
          </button>
        </div>
        {shot.performance.length === 0 && <p className="text-[11px] text-white/30 max-lg:text-[12px]">No performance direction.</p>}
        <div className="space-y-1 max-lg:space-y-2">
          {shot.performance.map((p, i) => {
            const update = (patch: Partial<typeof p>) => set({ performance: shot.performance.map((x, j) => (j === i ? { ...x, ...patch } : x)) })
            return (
              <div key={i} className="grid grid-cols-[minmax(0,1fr)_minmax(0,1fr)_92px_24px] items-center gap-1 max-lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_40px] max-lg:gap-1.5">
                <Select
                  ariaLabel="Performance subject"
                  value={p.subject}
                  options={handles.map((h) => ({ value: h, label: `@${h}` }))}
                  onChange={(subject) => update({ subject })}
                />
                <Select ariaLabel="Emotion" value={p.emotion} options={emotions} onChange={(emotion) => update({ emotion })} />
                <Select
                  ariaLabel="Intensity"
                  className="max-lg:col-span-2 max-lg:row-start-2"
                  value={String(p.intensity)}
                  options={[
                    { value: '1', label: 'Subtle' },
                    { value: '2', label: 'Clear' },
                    { value: '3', label: 'Intense' },
                  ]}
                  onChange={(v) => update({ intensity: Number(v) as 1 | 2 | 3 })}
                />
                <button
                  type="button"
                  aria-label="Remove performance"
                  onClick={() => set({ performance: shot.performance.filter((_, j) => j !== i) })}
                  className="flex size-6 items-center justify-center rounded text-white/35 hover:bg-white/[0.06] hover:text-white max-lg:col-start-3 max-lg:row-start-1 max-lg:size-10 max-lg:rounded-lg"
                >
                  <X className="size-3 max-lg:size-4" />
                </button>
              </div>
            )
          })}
        </div>
      </div>
      <div>
        <div className="mb-1 text-[10.5px] text-white/40 max-lg:text-[12px]">Camera override (this shot)</div>
        <div className="grid grid-cols-[minmax(0,1fr)_minmax(0,1fr)_80px] gap-1 max-lg:grid-cols-2 max-lg:gap-1.5">
          <Select ariaLabel="Lens" value={shot.camera?.lens ?? ''} options={lenses} onChange={(lens) => setCamera({ lens: lens || undefined })} />
          <Select ariaLabel="Aperture" value={shot.camera?.aperture ?? ''} options={apertures} onChange={(aperture) => setCamera({ aperture: aperture || undefined })} />
          <NumInput ariaLabel="Focal length (mm)" step={1} min={8} placeholder="mm" value={shot.camera?.focalMm ?? null} onChange={(focalMm) => setCamera({ focalMm })} />
        </div>
      </div>
      {shot.sound && <p className="text-[11px] text-white/40 max-lg:text-[12px]">Sound: {shot.sound}</p>}
    </div>
  )
}

function ShotRow({ shot, n, options, subjects, onChange, onRemove }: ShotProps) {
  const [open, setOpen] = useState(false)
  const { set } = useShotEdit(shot, onChange)
  const framing = toOpts(lookOptions(options, 'framing'))
  const movement = toOpts(lookOptions(options, 'movement'))
  const hasExtra = shot.performance.length > 0 || !!shot.camera || shot.dialogue.length > 0

  return (
    <div className="rounded-lg border border-white/[0.06] bg-white/[0.015]">
      <div className="grid grid-cols-[22px_60px_minmax(0,0.8fr)_minmax(0,0.9fr)_minmax(0,1.6fr)_auto] items-center gap-1.5 px-1.5 py-1.5">
        <span className="text-center text-[11.5px] font-semibold text-white/45 tabular-nums">{n}</span>
        <NumInput ariaLabel={`Shot ${n} start (s)`} value={shot.startS} onChange={(v) => set({ startS: v ?? 0 })} />
        <Select ariaLabel={`Shot ${n} framing`} value={shot.framing} options={framing} onChange={(framing) => set({ framing })} />
        <Select ariaLabel={`Shot ${n} movement`} value={shot.movement} options={movement} onChange={(movement) => set({ movement })} />
        <input
          aria-label={`Shot ${n} action`}
          value={shot.action}
          placeholder="Visible action"
          onChange={(e) => set({ action: e.target.value })}
          className={inputCls}
        />
        <div className="flex items-center">
          <button
            type="button"
            onClick={() => setOpen((o) => !o)}
            aria-expanded={open}
            aria-label={`Shot ${n} details`}
            title="Subjects, performance, camera"
            className={cn('flex size-7 items-center justify-center rounded-md text-white/40 transition hover:bg-white/[0.06] hover:text-white', hasExtra && 'text-accent/70')}
          >
            <ChevronDown className={cn('size-3.5 transition-transform', open && 'rotate-180')} />
          </button>
          <button
            type="button"
            onClick={onRemove}
            aria-label={`Remove shot ${n}`}
            className="flex size-7 items-center justify-center rounded-md text-white/35 transition hover:bg-rose-500/15 hover:text-rose-200"
          >
            <Trash2 className="size-3.5" />
          </button>
        </div>
      </div>

      <ShotChips shot={shot} subjects={subjects} onChange={onChange} className="px-2 pb-1.5 pl-[34px]" />

      {open && <ShotDetails shot={shot} options={options} subjects={subjects} onChange={onChange} className="border-t border-white/[0.05] px-2 py-2 pl-[34px]" />}
    </div>
  )
}

/** Phone layout: one card per shot. */
function ShotCard({ shot, n, options, subjects, onChange, onRemove, clipLabel, onOpenClip }: ShotProps & { clipLabel?: string; onOpenClip?: () => void }) {
  const [open, setOpen] = useState(false)
  const { set } = useShotEdit(shot, onChange)
  const framing = toOpts(lookOptions(options, 'framing'))
  const movement = toOpts(lookOptions(options, 'movement'))
  const extras = shot.performance.length + (shot.camera ? 1 : 0)

  return (
    <div className="space-y-2 rounded-xl border border-white/[0.07] bg-white/[0.02] p-2.5">
      <div className="flex items-center gap-2">
        <span className="text-[13px] font-semibold text-white/70 tabular-nums">Shot {n}</span>
        {clipLabel && onOpenClip && (
          <button
            type="button"
            onClick={onOpenClip}
            title="Open this clip's takes"
            className="inline-flex h-9 items-center gap-0.5 rounded-lg border border-white/[0.08] bg-white/[0.03] pr-1.5 pl-2 text-[12px] font-medium text-white/60 tabular-nums active:bg-white/[0.08]"
          >
            {clipLabel}
            <ChevronRight className="size-3.5" />
          </button>
        )}
        <span className="ml-auto flex items-center gap-1">
          <button
            type="button"
            onClick={() => setOpen((o) => !o)}
            aria-expanded={open}
            aria-label={`Shot ${n} details`}
            className={cn(
              'inline-flex h-10 items-center gap-1 rounded-lg px-2.5 text-[13px] text-white/55 transition active:bg-white/[0.08]',
              extras > 0 && 'text-accent/80',
            )}
          >
            Details{extras > 0 && <span className="tabular-nums">· {extras}</span>}
            <ChevronDown className={cn('size-4 transition-transform', open && 'rotate-180')} />
          </button>
          <button
            type="button"
            onClick={onRemove}
            aria-label={`Remove shot ${n}`}
            className="flex size-10 items-center justify-center rounded-lg text-white/40 transition active:bg-rose-500/15 active:text-rose-200"
          >
            <Trash2 className="size-4" />
          </button>
        </span>
      </div>
      <div className="grid grid-cols-[80px_minmax(0,1fr)_minmax(0,1fr)] gap-1.5">
        <div className="relative">
          <NumInput ariaLabel={`Shot ${n} start (s)`} className="pr-6" value={shot.startS} onChange={(v) => set({ startS: v ?? 0 })} />
          <span className="pointer-events-none absolute top-1/2 right-2.5 -translate-y-1/2 text-[13px] text-white/35">s</span>
        </div>
        <Select ariaLabel={`Shot ${n} framing`} value={shot.framing} options={framing} onChange={(framing) => set({ framing })} />
        <Select ariaLabel={`Shot ${n} movement`} value={shot.movement} options={movement} onChange={(movement) => set({ movement })} />
      </div>
      <textarea
        aria-label={`Shot ${n} action`}
        value={shot.action}
        rows={2}
        placeholder="Visible action"
        onChange={(e) => set({ action: e.target.value })}
        className={cn(textareaCls, 'resize-y py-2 leading-snug')}
      />
      {(subjects.length > 0 || shot.subjects.length > 0 || shot.dialogue.length > 0) && <ShotChips shot={shot} subjects={subjects} onChange={onChange} />}
      {open && <ShotDetails shot={shot} options={options} subjects={subjects} onChange={onChange} className="border-t border-white/[0.06] pt-2.5" />}
    </div>
  )
}

export function ShotList({
  studio,
  scene,
  onDirtyChange,
  onOpenClip,
}: {
  studio: StudioApi
  scene: Scene
  onDirtyChange?: (dirty: boolean) => void
  onOpenClip?: (clipId: string) => void
}) {
  const { options, bundle } = studio
  const isMobile = useIsMobile()
  const [draft, setDraft] = useState<Shot[]>(scene.shots)
  const serverKey = useMemo(() => JSON.stringify(scene.shots), [scene.shots])
  const dirty = useMemo(() => JSON.stringify(draft) !== serverKey, [draft, serverKey])

  useEffect(() => setDraft(JSON.parse(serverKey) as Shot[]), [scene.id, serverKey])

  useEffect(() => {
    onDirtyChange?.(dirty)
    return () => onDirtyChange?.(false)
  }, [dirty, onDirtyChange])

  const base = scene.shots[0]?.idx === 1 ? 1 : 0
  const saveKey = `shots:${scene.id}`
  const save = () => {
    const shots = [...draft].sort((a, b) => a.startS - b.startS).map((s, i) => ({ ...s, idx: i + base }))
    void studio.patchScene(scene.id, { shots }, saveKey)
  }
  const discard = () => setDraft(scene.shots)

  const add = () => {
    const last = draft[draft.length - 1]
    const startS = last ? Math.min(scene.durationS, Math.round((last.startS + 2) * 10) / 10) : 0
    setDraft([
      ...draft,
      {
        idx: draft.length + base,
        startS,
        framing: lookOptions(options, 'framing')[0]?.id ?? 'wide',
        movement: lookOptions(options, 'movement')[0]?.id ?? 'static',
        camera: null,
        subjects: [],
        action: '',
        performance: [],
        dialogue: [],
        sound: '',
      },
    ])
  }

  /** The compiled scene clip whose time span contains this shot's start. */
  const clipFor = (shot: Shot) => {
    const i = scene.clips.findIndex((c) => c.kind === 'scene' && shot.startS >= c.startS - 1e-6 && shot.startS < c.endS - 1e-6)
    return i >= 0 ? { id: scene.clips[i].id, label: `c${i + 1}` } : null
  }

  return (
    <section>
      <SectionTitle
        actions={
          <>
            {dirty && (
              <Btn size="sm" variant="ghost" className="max-lg:hidden" icon={<Undo2 className="size-3" />} onClick={discard}>
                Discard
              </Btn>
            )}
            <Btn size="sm" variant="ghost" icon={<Plus className="size-3.5" />} onClick={add}>
              Shot
            </Btn>
            <Btn
              size="sm"
              variant={dirty ? 'primary' : 'subtle'}
              className="max-lg:hidden"
              icon={<Save className="size-3" />}
              disabled={!dirty}
              busy={studio.isBusy(saveKey)}
              onClick={save}
            >
              Save
            </Btn>
          </>
        }
      >
        Shots {draft.length > 0 && <span className="ml-1 text-white/25 tabular-nums">{draft.length}</span>}
      </SectionTitle>
      {draft.length === 0 ? (
        <EmptyState
          icon={<ListOrdered className="size-4" />}
          title="No shots yet"
          body="Use “Plan shots” above to break the prompt into shots, or add them by hand."
          action={
            <Btn size="sm" icon={<Plus className="size-3.5" />} onClick={add}>
              Add shot
            </Btn>
          }
        />
      ) : (
        <div className="space-y-1.5 max-lg:space-y-2">
          {draft.map((shot, i) => {
            const props: ShotProps = {
              shot,
              n: i + 1,
              options,
              subjects: bundle?.subjects ?? [],
              onChange: (s) => setDraft(draft.map((x, j) => (j === i ? s : x))),
              onRemove: () => setDraft(draft.filter((_, j) => j !== i)),
            }
            if (!isMobile) return <ShotRow key={i} {...props} />
            const c = onOpenClip ? clipFor(shot) : null
            return <ShotCard key={i} {...props} clipLabel={c?.label} onOpenClip={c ? () => onOpenClip?.(c.id) : undefined} />
          })}
          {isMobile && (
            <button
              type="button"
              onClick={add}
              className="flex h-11 w-full items-center justify-center gap-1.5 rounded-xl border border-dashed border-white/[0.12] text-[13px] font-medium text-white/55 transition active:bg-white/[0.04]"
            >
              <Plus className="size-4" /> Add shot
            </button>
          )}
          <p className="px-1 text-[10.5px] text-white/30 tabular-nums max-lg:pt-1 max-lg:text-[12px] max-lg:leading-snug">
            Start times are scene seconds (0–{sec(scene.durationS)} s). Saving re-plans clips on the next compile.
          </p>
        </div>
      )}
      {isMobile && dirty && (
        <div className="sticky bottom-[calc(5.75rem+env(safe-area-inset-bottom))] z-20 mt-3 flex items-center gap-2 rounded-xl border border-white/10 bg-[#141416]/95 p-2 shadow-xl shadow-black/60 backdrop-blur">
          <span className="pl-1 text-[12px] text-amber-200/80">Unsaved</span>
          <Btn variant="ghost" className="ml-auto" icon={<Undo2 className="size-3.5" />} onClick={discard}>
            Discard
          </Btn>
          <Btn variant="primary" icon={<Save className="size-3.5" />} busy={studio.isBusy(saveKey)} onClick={save}>
            Save shots
          </Btn>
        </div>
      )}
    </section>
  )
}
