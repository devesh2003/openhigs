import { useEffect, useState } from 'react'
import { AudioLines, FileText, Film, Image as ImageIcon, Layers, Pencil, RotateCcw, Save, X } from 'lucide-react'
import { Switch } from '../components/ui'
import { cn } from '../lib/utils'
import type { ConfigPatch } from './api'
import {
  getIn,
  hasOverride,
  LOOK_LABEL,
  lookOptions,
  nest,
  optionLabel,
  RETENTION_AUDIO,
  RETENTION_VISUAL,
  retentionLabel,
  sec,
  type Path,
} from './lib'
import type { Clip, GenConfig, LookField, LookSpec, Retention, Scene, StudioOptions } from './types'
import { ClipRawPromptCard, InspectorRawPromptsSwitch } from './RawClipPrompts'
import type { StudioApi } from './useStudio'
import { Badge, Btn, EmptyState, Field, Notes, NumberField, Seg, Select, TextField, Thumb, type Opt } from './ui'

type Tab = 'size' | 'film' | 'audio' | 'refs' | 'brief'
type ConfigLevel = 'project' | 'scene' | 'clip'

const TABS: Array<{ value: Tab; label: string }> = [
  { value: 'size', label: 'Clip & render' },
  { value: 'film', label: 'Film' },
  { value: 'audio', label: 'Audio' },
  { value: 'refs', label: 'Refs' },
  { value: 'brief', label: 'Brief' },
]

const POLICY_HINT: Record<string, string> = {
  auto: 'Cut at shot boundaries, balancing seams against cost near the target length.',
  fixed: 'Every clip is the target length; predictable cost.',
  max: 'Pack whole shots up to the target length.',
}

/** Smallest trained-grid frame count covering `seconds`. */
function snapFrames(seconds: number, options: StudioOptions): number | null {
  const grid = [...options.grid].sort((a, b) => a - b)
  return grid.find((f) => f / options.fps >= seconds - 1e-6) ?? grid[grid.length - 1] ?? null
}

function LevelPicker<T extends string>({ value, onChange, options }: { value: T; onChange: (v: T) => void; options: Array<{ value: T; label: string; disabled?: boolean }> }) {
  return (
    <div className="mb-3">
      <div className="mb-1 text-[10.5px] text-white/35">Apply edits to</div>
      <Seg
        ariaLabel="Edit level"
        value={value}
        onChange={(v) => !options.find((o) => o.value === v)?.disabled && onChange(v)}
        options={options.map((o) => ({ value: o.value, label: <span className={cn(o.disabled && 'opacity-35')}>{o.label}</span>, title: o.disabled ? 'Select one first' : undefined }))}
      />
    </div>
  )
}

/* -------------------------------------------------------------------------------- Clip size */

function CostHint({ options, targetS }: { options: StudioOptions; targetS: number }) {
  const rows = options.costTable
  if (!rows.length) return null
  const best = rows.reduce((b, r) => (Math.abs(r.seconds - targetS) < Math.abs(b.seconds - targetS) ? r : b), rows[0])
  return (
    <div className="rounded-lg border border-white/[0.06] bg-white/[0.015] p-2">
      <div className="mb-1 text-[10.5px] text-white/40">Cost vs seams · shorter clips are cheaper per second but add seams</div>
      <table className="w-full text-[10.5px] tabular-nums">
        <thead>
          <tr className="text-white/30">
            <th className="text-left font-normal">Clip</th>
            <th className="text-right font-normal">Cost</th>
            <th className="text-right font-normal">Per s</th>
            <th className="text-right font-normal">Seams/min</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.frames} className={cn(r === best ? 'text-accent' : 'text-white/55')}>
              <td>{sec(r.seconds, 2)} s</td>
              <td className="text-right">{r.relCost.toFixed(1)}×</td>
              <td className="text-right">{r.relCostPerSecond.toFixed(1)}×</td>
              <td className="text-right">{r.seamsPerMinute.toFixed(1)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function ClipSizeTab({ studio, scene, clip }: { studio: StudioApi; scene: Scene | null; clip: Clip | null }) {
  const { bundle, options } = studio
  const [want, setWant] = useState<ConfigLevel>('project')
  const level: ConfigLevel = want === 'clip' && !clip ? (scene ? 'scene' : 'project') : want === 'scene' && !scene ? 'project' : want
  if (!bundle || !options) return null

  const cfg: GenConfig = level === 'clip' && clip ? clip.resolvedConfig : level === 'scene' && scene ? scene.effective.config : bundle.effective.config
  const over: unknown = level === 'clip' && clip ? clip.configOverrides : level === 'scene' && scene ? scene.configOverrides : bundle.project.config
  const resetLabel = level === 'project' ? 'Reset to default' : level === 'clip' ? 'Reset to scene' : 'Reset to project'
  const key = `config:${level}`

  const apply = (path: Path, value: unknown) => {
    const patch = nest<ConfigPatch>(path, value)
    if (level === 'clip' && clip) void studio.patchClip(clip.id, { configOverrides: patch }, key)
    else if (level === 'scene' && scene) void studio.patchScene(scene.id, { configOverrides: patch }, key)
    else void studio.patchProject({ config: patch }, key)
  }
  const field = (path: Path) => ({ overridden: hasOverride(over, path), onReset: () => apply(path, null), resetLabel })
  const v = <T,>(path: Path) => getIn(cfg, path) as T

  const targetFrames = snapFrames(cfg.clip.targetS, options)
  const seamsOpts: Opt[] = options.seams.map((s) => ({ value: s, label: s === 'cut-only' ? 'Cuts only' : 'Allow in-shot' }))

  return (
    <div className="space-y-3">
      <LevelPicker
        value={level}
        onChange={setWant}
        options={[
          { value: 'project', label: 'Project' },
          { value: 'scene', label: 'Scene', disabled: !scene },
          { value: 'clip', label: clip ? `Clip c${(scene?.clips.findIndex((c) => c.id === clip.id) ?? 0) + 1}` : 'Clip', disabled: !clip },
        ]}
      />
      <Field label="Policy" {...field(['clip', 'policy'])}>
        <Seg ariaLabel="Clip policy" value={cfg.clip.policy} onChange={(p) => apply(['clip', 'policy'], p)} options={options.policies.map((p) => ({ value: p, label: p[0].toUpperCase() + p.slice(1) }))} />
        <p className="mt-1 text-[10.5px] leading-snug text-white/35">{POLICY_HINT[cfg.clip.policy]}</p>
      </Field>
      <div className="grid grid-cols-3 gap-2">
        <Field label="Target s" {...field(['clip', 'targetS'])} hint={targetFrames ? `${targetFrames} f` : undefined}>
          <NumberField ariaLabel="Target seconds" value={v<number>(['clip', 'targetS'])} min={0.2} max={60} step={0.1} onCommit={(n) => n != null && apply(['clip', 'targetS'], n)} />
        </Field>
        <Field label="Min s" {...field(['clip', 'minS'])}>
          <NumberField ariaLabel="Minimum seconds" value={v<number>(['clip', 'minS'])} min={0.2} max={60} step={0.1} onCommit={(n) => n != null && apply(['clip', 'minS'], n)} />
        </Field>
        <Field label="Max s" {...field(['clip', 'maxS'])}>
          <NumberField ariaLabel="Maximum seconds" value={v<number>(['clip', 'maxS'])} min={0.2} max={60} step={0.1} onCommit={(n) => n != null && apply(['clip', 'maxS'], n)} />
        </Field>
      </div>
      <CostHint options={options} targetS={targetFrames ? targetFrames / options.fps : cfg.clip.targetS} />
      <Field label="Flow" {...field(['clip', 'continuity'])}>
        <Seg
          ariaLabel="Continuity"
          value={cfg.clip.continuity ?? 'cuts'}
          onChange={(c) => apply(['clip', 'continuity'], c)}
          options={(options.continuity ?? ['cuts', 'continuous']).map((c) => ({ value: c, label: c === 'cuts' ? 'Cuts' : 'One take' }))}
        />
        <p className="mt-1 text-[10.5px] leading-snug text-white/35">
          {cfg.clip.continuity === 'continuous'
            ? 'One unbroken take: every clip opens on the previous take’s last frames and the camera moves between beats.'
            : 'Shots are camera cuts; clips split at cuts and start fresh.'}
        </p>
      </Field>
      {cfg.clip.continuity !== 'continuous' && (
        <Field label="Seams" {...field(['clip', 'seams'])}>
          <Seg ariaLabel="Seams" value={cfg.clip.seams} onChange={(s) => apply(['clip', 'seams'], s)} options={seamsOpts} />
        </Field>
      )}
      <div className="grid grid-cols-2 gap-2 max-sm:grid-cols-1">
        <Field label="Overlap frames" {...field(['clip', 'overlapFrames'])}>
          <Seg
            ariaLabel="Overlap frames"
            value={cfg.clip.overlapFrames}
            onChange={(n) => apply(['clip', 'overlapFrames'], n)}
            options={[22, 39].map((n) => ({ value: n, label: `${n}`, title: `${sec(n / options.fps, 2)} s` }))}
          />
        </Field>
        <Field label="Outside trained" {...field(['clip', 'allowOutsideTrained'])}>
          <div className="flex h-8 items-center gap-2 max-lg:h-10">
            <Switch label="Allow clip lengths outside the trained range" checked={cfg.clip.allowOutsideTrained} onChange={(b) => apply(['clip', 'allowOutsideTrained'], b)} />
            {cfg.clip.allowOutsideTrained && <span className="text-[10.5px] text-amber-200/80">quality may drop</span>}
          </div>
        </Field>
      </div>
      <Field
        label="Quality"
        {...field(['sampling', 'quality'])}
        hint={(() => {
          const q = options.qualities?.find((x) => x.id === cfg.sampling.quality)
          return q ? `${q.steps[0]} / ${q.steps[1]} steps` : undefined
        })()}
      >
        <Seg
          ariaLabel="Render quality"
          value={cfg.sampling.quality ?? 'standard'}
          onChange={(q) => apply(['sampling', 'quality'], q)}
          options={(options.qualities ?? []).map((q) => ({
            value: q.id,
            label: q.label,
            title: `${q.steps[0]} steps text-only, ${q.steps[1]} with references`,
          }))}
        />
      </Field>
      <div className="grid grid-cols-2 gap-2">
        <Field label="Takes" {...field(['takes'])}>
          <NumberField ariaLabel="Takes per clip" value={cfg.takes} min={1} max={8} onCommit={(n) => n != null && apply(['takes'], Math.round(n))} />
        </Field>
        <Field label="Steps (override)" {...field(['sampling', 'steps'])}>
          <NumberField ariaLabel="Sampling steps" value={cfg.sampling.steps} min={4} max={50} allowEmpty placeholder="from quality" onCommit={(n) => apply(['sampling', 'steps'], n == null ? null : Math.round(n))} />
        </Field>
      </div>
      <Field label="HyperFlow 8-step" {...field(['sampling', 'hyperflow'])} hint="refs included">
        <div className="flex h-8 items-center gap-2 max-lg:h-10">
          <Switch
            label="Use HyperFlow 8-step LoRA on clips without frame anchors"
            checked={Boolean(cfg.sampling.hyperflow)}
            onChange={(b) => apply(['sampling', 'hyperflow'], b)}
          />
          <span className="text-[10.5px] text-white/40">8-step trained sigma grid</span>
        </div>
      </Field>
      <div className="grid grid-cols-2 gap-2 max-sm:grid-cols-1">
        <Field label="Aspect" {...field(['output', 'aspect'])}>
          <Select ariaLabel="Output aspect" value={cfg.output.aspect} options={options.aspects.map((a) => ({ value: a, label: a }))} onChange={(a) => apply(['output', 'aspect'], a)} />
        </Field>
        <Field label="Tier" {...field(['output', 'tier'])}>
          <Seg ariaLabel="Tier" value={cfg.output.tier} onChange={(t) => apply(['output', 'tier'], t)} options={options.tiers.map((t) => ({ value: t, label: t === 'native' ? 'Native' : t === 'rough' ? 'Rough' : 'Draft' }))} />
        </Field>
      </div>
      <Field label="Master target" {...field(['master', 'target'])}>
        <Seg
          ariaLabel="Master target"
          value={cfg.master.target}
          onChange={(t) => apply(['master', 'target'], t)}
          options={options.masterTargets.map((t) => ({ value: t, label: t === 'none' ? 'None' : t === '2k' ? '2K' : t }))}
        />
      </Field>
      {studio.isBusy(key) && <p className="text-[10.5px] text-white/35">Saving…</p>}
      <p className="text-[10.5px] leading-snug text-white/30">
        Quality, steps, takes and aspect apply to the compiled clips right away. Clip size changes re-plan clips on the next
        Compile. Either way, takes rendered with the old settings are marked stale.
      </p>
    </div>
  )
}

/* -------------------------------------------------------------------------------- Film */

const SELECT_FIELDS: LookField[] = ['director', 'genre', 'era', 'tempo', 'cameraBody', 'lens', 'aperture', 'lighting']

function PaletteHex({ value, onCommit }: { value: string[]; onCommit: (v: string[]) => void }) {
  const [draft, setDraft] = useState(value)
  const serverKey = value.join(',')
  useEffect(() => setDraft(serverKey ? serverKey.split(',') : []), [serverKey])
  const dirty = draft.join(',') !== serverKey
  return (
    <div className="flex flex-wrap items-center gap-1.5">
      {draft.map((hex, i) => (
        <span key={i} className="group/hex relative">
          <input
            type="color"
            value={hex}
            aria-label={`Custom color ${i + 1}`}
            onChange={(e) => setDraft(draft.map((h, j) => (j === i ? e.target.value : h)))}
            className="size-7 cursor-pointer rounded-md border border-white/10 bg-transparent p-0.5 max-lg:size-10"
          />
          <button
            type="button"
            aria-label={`Remove color ${i + 1}`}
            onClick={() => setDraft(draft.filter((_, j) => j !== i))}
            className="absolute -top-1 -right-1 hidden size-3.5 items-center justify-center rounded-full bg-black text-white/80 group-hover/hex:flex max-lg:-top-1.5 max-lg:-right-1.5 max-lg:flex max-lg:size-5 max-lg:border max-lg:border-white/15"
          >
            <X className="size-2.5" />
          </button>
        </span>
      ))}
      {draft.length < 4 && (
        <button
          type="button"
          onClick={() => setDraft([...draft, '#c6ff3d'])}
          className="h-7 rounded-md border border-dashed border-white/15 px-2 text-[10.5px] text-white/45 transition hover:border-white/30 hover:text-white/80 max-lg:h-10 max-lg:px-3 max-lg:text-[12.5px]"
        >
          + color
        </button>
      )}
      {dirty && (
        <Btn size="sm" variant="primary" onClick={() => onCommit(draft)}>
          Apply
        </Btn>
      )}
    </div>
  )
}

function FilmTab({ studio, scene }: { studio: StudioApi; scene: Scene | null }) {
  const { bundle, options } = studio
  const [want, setWant] = useState<'project' | 'scene'>('project')
  const level = want === 'scene' && scene ? 'scene' : 'project'
  if (!bundle || !options) return null

  const look: LookSpec = level === 'scene' && scene ? scene.effective.look : bundle.effective.look
  const over: Partial<LookSpec> = level === 'scene' && scene ? scene.lookOverrides : bundle.project.look
  const resolved = { ...bundle.project.resolvedLook, ...(scene?.plan?.resolvedLook ?? {}) }
  const key = `look:${level}`
  const apply = (f: keyof LookSpec, value: unknown) => {
    const patch = { [f]: value }
    if (level === 'scene' && scene) void studio.patchScene(scene.id, { lookOverrides: patch }, key)
    else void studio.patchProject({ look: patch }, key)
  }
  const field = (f: keyof LookSpec) => ({
    overridden: hasOverride(over, [f]),
    onReset: () => apply(f, null),
    resetLabel: level === 'scene' ? 'Reset to project' : 'Reset to default',
  })
  const autoHint = (f: LookField) => (look[f] === 'auto' && resolved[f] ? `Auto: ${optionLabel(options, f, resolved[f])}` : undefined)
  const palettes = lookOptions(options, 'palette')

  return (
    <div className="space-y-3">
      <LevelPicker
        value={level}
        onChange={setWant}
        options={[
          { value: 'project', label: 'Project' },
          { value: 'scene', label: 'Scene', disabled: !scene },
        ]}
      />
      <div className="grid grid-cols-2 gap-x-2 gap-y-2.5 max-sm:grid-cols-1 max-sm:gap-y-3">
        {SELECT_FIELDS.map((f) => {
          const opts: Opt[] = [
            { value: 'auto', label: 'Auto' },
            ...(f === 'director' ? [{ value: 'none', label: 'None' }] : []),
            ...lookOptions(options, f).map((o) => ({ value: o.id, label: o.label })),
          ]
          const desc = lookOptions(options, f).find((o) => o.id === look[f])?.description
          return (
            <Field key={f} label={LOOK_LABEL[f]} {...field(f)}>
              <Select ariaLabel={LOOK_LABEL[f]} value={look[f]} options={opts} onChange={(val) => apply(f, val)} />
              {autoHint(f) ? (
                <p className="mt-0.5 truncate text-[10.5px] text-accent/75">{autoHint(f)}</p>
              ) : desc ? (
                <p className="mt-0.5 line-clamp-2 text-[10.5px] leading-snug text-white/30" title={desc}>
                  {desc}
                </p>
              ) : null}
            </Field>
          )
        })}
        <Field label="Focal mm" {...field('focalMm')}>
          <NumberField ariaLabel="Focal length mm" value={look.focalMm} min={8} max={400} allowEmpty placeholder="auto" onCommit={(n) => apply('focalMm', n)} />
        </Field>
      </div>
      <Field label="Palette" {...field('palette')} hint={autoHint('palette')}>
        <div className="flex flex-wrap gap-1 max-lg:gap-1.5">
          <button
            type="button"
            aria-pressed={look.palette === 'auto'}
            onClick={() => apply('palette', 'auto')}
            className={cn('h-7 rounded-md border px-2 text-[11px] transition max-lg:h-9 max-lg:px-3 max-lg:text-[12.5px]', look.palette === 'auto' ? 'border-accent/50 bg-accent/10 text-accent' : 'border-white/[0.08] text-white/55 hover:text-white')}
          >
            Auto
          </button>
          {palettes.map((p) => (
            <button
              key={p.id}
              type="button"
              title={p.description ?? p.label}
              aria-pressed={look.palette === p.id}
              onClick={() => apply('palette', p.id)}
              className={cn(
                'inline-flex h-7 items-center gap-1.5 rounded-md border px-1.5 text-[11px] transition max-lg:h-9 max-lg:px-2.5 max-lg:text-[12.5px]',
                look.palette === p.id ? 'border-accent/50 bg-accent/10 text-white' : 'border-white/[0.08] text-white/55 hover:text-white',
              )}
            >
              <span className="flex">
                {(p.swatch ?? []).slice(0, 5).map((c, i) => (
                  <span key={i} className="-ml-0.5 size-3 rounded-full border border-black/40 first:ml-0" style={{ background: c }} />
                ))}
              </span>
              {p.label}
            </button>
          ))}
        </div>
      </Field>
      <Field label="Custom colors" {...field('paletteHex')} hint="up to 4">
        <PaletteHex value={look.paletteHex ?? []} onCommit={(hex) => apply('paletteHex', hex)} />
      </Field>
      <p className="text-[10.5px] leading-snug text-white/30">Per-shot lens, aperture and focal length live in the shot list.</p>
    </div>
  )
}

/* -------------------------------------------------------------------------------- Audio */

function AudioTab({ studio, scene }: { studio: StudioApi; scene: Scene | null }) {
  const { bundle, options } = studio
  const audio = bundle?.effective.audio
  const soundscape = audio?.soundscape
  const [custom, setCustom] = useState(soundscape != null && soundscape !== 'auto')
  useEffect(() => {
    if (soundscape != null) setCustom(soundscape !== 'auto')
  }, [soundscape])
  if (!bundle || !audio) return null
  const over = bundle.project.audio
  const apply = (patch: Record<string, unknown>) => void studio.patchProject({ audio: patch }, 'audio')
  const field = (k: string) => ({ overridden: hasOverride(over, [k]), onReset: () => apply({ [k]: null }), resetLabel: 'Reset to default' })

  return (
    <div className="space-y-3">
      <p className="text-[10.5px] text-white/35">Audio direction applies to the whole project.</p>
      <Field label="Soundscape" {...field('soundscape')}>
        <Seg
          ariaLabel="Soundscape mode"
          value={custom ? 'custom' : 'auto'}
          onChange={(m) => {
            if (m === 'auto') {
              setCustom(false)
              if (audio.soundscape !== 'auto') apply({ soundscape: 'auto' })
            } else setCustom(true)
          }}
          options={[
            { value: 'auto', label: 'Auto' },
            { value: 'custom', label: 'Write my own' },
          ]}
        />
        {custom ? (
          <TextField
            multiline
            rows={3}
            className="mt-1.5"
            ariaLabel="Soundscape"
            placeholder="1-4 sentences: rain on tin roof, distant traffic, a fridge hum…"
            value={audio.soundscape === 'auto' ? '' : audio.soundscape}
            onCommit={(t) => apply({ soundscape: t.trim() || 'auto' })}
          />
        ) : (
          scene?.plan?.soundscape && <p className="mt-1 text-[10.5px] leading-snug text-accent/75">Auto: {scene.plan.soundscape}</p>
        )}
      </Field>
      <Field label="Music" {...field('music')}>
        <Seg
          ariaLabel="Music"
          value={audio.music}
          onChange={(music) => apply({ music })}
          options={[
            { value: 'h3', label: 'H3 scores it' },
            { value: 'none', label: 'No music' },
          ]}
        />
        {audio.music === 'h3' && scene?.plan?.music && <p className="mt-1 text-[10.5px] leading-snug text-accent/75">Auto: {scene.plan.music}</p>}
      </Field>
      {audio.music === 'h3' && (
        <Field label="Music note" {...field('musicNote')}>
          <TextField ariaLabel="Music note" placeholder="Optional direction, e.g. sparse piano, builds at the end" value={audio.musicNote} onCommit={(musicNote) => apply({ musicNote })} />
        </Field>
      )}
      <Field label="Dialogue language" {...field('language')}>
        <Select ariaLabel="Dialogue language" value={audio.language} options={(options?.languages ?? [audio.language]).map((l) => ({ value: l, label: l }))} onChange={(language) => apply({ language })} />
      </Field>
    </div>
  )
}

/* -------------------------------------------------------------------------------- Refs */

function RefsTab({ studio, clip }: { studio: StudioApi; clip: Clip | null }) {
  if (!clip) return <EmptyState icon={<ImageIcon className="size-4" />} title="Select a clip" body="References are routed per clip after Compile." />
  return (
    <div className="space-y-3">
      <div className="text-[11.5px] text-white/55">
        References used in this clip <span className="text-white/30 tabular-nums">({clip.refs.length})</span>
      </div>
      {clip.refs.length === 0 && <p className="text-[11px] text-white/30">No references routed into this clip.</p>}
      <div className="space-y-1.5">
        {clip.refs.map((r) => {
          const markers = r.kind === 'audio' ? RETENTION_AUDIO : RETENTION_VISUAL
          return (
            <div key={r.upload_id} className="flex items-center gap-2 rounded-lg border border-white/[0.06] bg-white/[0.015] p-1.5">
              {r.kind === 'audio' ? (
                <span className="flex size-10 shrink-0 items-center justify-center rounded-md bg-violet-500/15 text-violet-200/80">
                  <AudioLines className="size-4" />
                </span>
              ) : (
                <div className="relative shrink-0">
                  <Thumb src={r.thumb_url ?? (r.kind === 'image' ? r.url : null)} className="size-10 rounded-md" />
                  {r.kind === 'video' && <Film className="absolute right-0.5 bottom-0.5 size-3 text-white/80" />}
                </div>
              )}
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-1 text-[11.5px] max-lg:flex-wrap max-lg:text-[12.5px]">
                  <span className="font-medium text-white/80">{r.label}</span>
                  {r.subject && <span className="text-accent/80">@{r.subject}</span>}
                  {r.sheet && <Badge className="border-sky-400/25 bg-sky-400/10 text-sky-200">sheet</Badge>}
                </div>
                <div className="truncate text-[10.5px] text-white/35" title={r.name}>
                  {r.role} · {r.name}
                </div>
              </div>
              <div className="w-[132px] shrink-0 max-lg:w-[150px]">
                <Select
                  ariaLabel={`Retention for ${r.label}`}
                  className="text-[11px]"
                  value={r.retention}
                  options={markers.map((m) => ({ value: m, label: retentionLabel(m) }))}
                  onChange={(m) => void studio.patchClip(clip.id, { retention: { [r.upload_id]: m as Retention } }, `refs:${clip.id}`)}
                />
              </div>
            </div>
          )
        })}
      </div>
      {clip.guides.length > 0 && (
        <div className="text-[10.5px] text-white/40">
          {clip.guides.map((g, i) => (
            <div key={i}>
              Guide · {g.kind === 'tail' ? "previous take's tail" : "next take's head"} · {g.frames} frames
            </div>
          ))}
        </div>
      )}
      {clip.routerLog.length > 0 && (
        <div>
          <div className="mb-1 text-[10.5px] text-white/35">Router log</div>
          <ul className="space-y-0.5 rounded-lg bg-black/30 p-2 font-mono text-[10.5px] leading-snug text-white/50">
            {clip.routerLog.map((l, i) => (
              <li key={i}>{l}</li>
            ))}
          </ul>
        </div>
      )}
    </div>
  )
}

/* -------------------------------------------------------------------------------- Brief */

function BriefTab({
  studio,
  scene,
  clip,
  onSelectClip,
}: {
  studio: StudioApi
  scene: Scene | null
  clip: Clip | null
  onSelectClip?: (id: string) => void
}) {
  const [editing, setEditing] = useState(false)
  const [text, setText] = useState('')
  const [scope, setScope] = useState<'clip' | 'scene'>('clip')
  useEffect(() => setEditing(false), [clip?.id])

  const sceneClips = scene?.clips ?? []
  const clipIdx = clip ? Math.max(0, sceneClips.findIndex((c) => c.id === clip.id)) : 0

  if (scope === 'scene' && sceneClips.length > 0) {
    return (
      <div className="space-y-2.5">
        <InspectorRawPromptsSwitch mode={scope} onMode={setScope} count={sceneClips.length} />
        <p className="text-[10.5px] leading-snug text-white/40">
          Exact raw prompt text and wired reference slots passed directly to MiniMax H3 for every clip in this scene.
        </p>
        <div className="space-y-2">
          {sceneClips.map((c, i) => (
            <ClipRawPromptCard
              key={c.id}
              clip={c}
              index={i}
              compact
              onSelectClip={(id) => {
                onSelectClip?.(id)
                setScope('clip')
              }}
            />
          ))}
        </div>
      </div>
    )
  }

  if (!clip) {
    return (
      <div className="space-y-2.5">
        <InspectorRawPromptsSwitch mode={scope} onMode={setScope} count={sceneClips.length} />
        <EmptyState icon={<FileText className="size-4" />} title="Select a clip" body="Each clip has its own compiled raw H3 prompt." />
      </div>
    )
  }
  const key = `brief:${clip.id}`
  const busy = studio.isBusy(key)
  return (
    <div className="space-y-2.5">
      <InspectorRawPromptsSwitch mode={scope} onMode={setScope} count={sceneClips.length} />
      <div className="flex items-center gap-1.5 max-lg:flex-wrap">
        <span className="text-[11.5px] text-white/55">Raw model prompt</span>
        {clip.briefCustom && <Badge className="border-violet-400/30 bg-violet-400/10 text-violet-200">custom</Badge>}
        <span className="ml-auto flex items-center gap-1">
          {editing ? (
            <>
              <Btn size="sm" variant="ghost" onClick={() => setEditing(false)}>
                Cancel
              </Btn>
              <Btn
                size="sm"
                variant="primary"
                icon={<Save className="size-3" />}
                busy={busy}
                onClick={async () => {
                  if (await studio.patchClip(clip.id, { brief: text }, key)) setEditing(false)
                }}
              >
                Save
              </Btn>
            </>
          ) : (
            <>
              {clip.briefCustom && (
                <Btn size="sm" variant="ghost" icon={<RotateCcw className="size-3" />} busy={busy} onClick={() => void studio.patchClip(clip.id, { brief: null }, key)}>
                  Revert to compiled
                </Btn>
              )}
              <Btn
                size="sm"
                icon={<Pencil className="size-3" />}
                onClick={() => {
                  setText(clip.brief)
                  setEditing(true)
                }}
              >
                Edit as text
              </Btn>
            </>
          )}
        </span>
      </div>
      {editing ? (
        <textarea
          value={text}
          onChange={(e) => setText(e.target.value)}
          aria-label="Brief text"
          spellCheck={false}
          className="scroll-thin h-[420px] w-full resize-y rounded-lg border border-white/[0.08] bg-black/40 p-2 font-mono text-[11px] leading-relaxed text-white/80 outline-none focus:border-accent/50 max-lg:h-[60dvh] max-lg:text-base"
        />
      ) : (
        <ClipRawPromptCard clip={clip} index={clipIdx} />
      )}
      {clip.findings.length > 0 && (
        <div>
          <div className="mb-1 text-[10.5px] text-white/35">Validator findings</div>
          <Notes items={clip.findings} tone="info" />
        </div>
      )}
      {clip.warnings.length > 0 && <Notes items={clip.warnings} />}
    </div>
  )
}

/* -------------------------------------------------------------------------------- Inspector */

export function Inspector({
  studio,
  scene,
  clip,
  onSelectClip,
}: {
  studio: StudioApi
  scene: Scene | null
  clip: Clip | null
  onSelectClip?: (id: string) => void
}) {
  const [tab, setTab] = useState<Tab>('size')
  const refCount = clip?.refs.length ?? 0
  if (!studio.bundle) return null
  return (
    <div className="p-3">
      <div className="mb-3 flex items-center gap-1.5">
        <h2 className="text-[11px] font-semibold tracking-[0.08em] text-white/40 uppercase">Inspector</h2>
        {clip && (
          <span className="ml-auto inline-flex items-center gap-1 text-[10.5px] text-white/40 tabular-nums">
            <Layers className="size-3" />c{(scene?.clips.findIndex((c) => c.id === clip.id) ?? 0) + 1} · {sec(clip.endS - clip.startS)} s
          </span>
        )}
      </div>
      <div role="tablist" aria-label="Inspector" className="scroll-thin mb-3 flex gap-0.5 rounded-lg border border-white/[0.07] bg-white/[0.02] p-0.5 max-lg:overflow-x-auto">
        {TABS.map((t) => (
          <button
            key={t.value}
            type="button"
            role="tab"
            aria-selected={tab === t.value}
            onClick={() => setTab(t.value)}
            className={cn(
              'flex-1 rounded-md px-1 py-1 text-[11px] font-medium whitespace-nowrap transition max-lg:h-10 max-lg:px-3 max-lg:py-0 max-lg:text-[13px]',
              tab === t.value ? 'bg-white/[0.1] text-white' : 'text-white/45 hover:text-white/80',
            )}
          >
            {t.label}
            {t.value === 'refs' && refCount > 0 && <span className="ml-0.5 text-white/35 tabular-nums">{refCount}</span>}
          </button>
        ))}
      </div>
      {tab === 'size' && <ClipSizeTab studio={studio} scene={scene} clip={clip} />}
      {tab === 'film' && <FilmTab studio={studio} scene={scene} />}
      {tab === 'audio' && <AudioTab studio={studio} scene={scene} />}
      {tab === 'refs' && <RefsTab studio={studio} clip={clip} />}
      {tab === 'brief' && <BriefTab studio={studio} scene={scene} clip={clip} onSelectClip={onSelectClip} />}
    </div>
  )
}
