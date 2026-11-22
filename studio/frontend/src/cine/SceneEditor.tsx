import { useEffect, useRef, useState } from 'react'
import { Clapperboard, ListOrdered, Loader2, Lock, Play, Quote, Wand2 } from 'lucide-react'
import { LoraPicker } from '../components/Composer'
import { cn } from '../lib/utils'
import type { CompileConflict } from './api'
import { countOf, LOOK_LABEL, minutes, optionLabel, sec, unknownHandles } from './lib'
import { SceneRawPromptsPanel } from './RawClipPrompts'
import type { ConfidentialRecord, Continuity, LookField, ProjectBundle, Quality, Scene, StudioOptions } from './types'
import type { StudioApi } from './useStudio'
import { Btn, ConfirmDelete, Notes, NumberField, Seg, TextField, useConfirm } from './ui'

const LOOK_FIELDS: LookField[] = ['director', 'genre', 'era', 'tempo', 'cameraBody', 'lens', 'aperture', 'lighting', 'palette']

/** "Auto: Fincher" for every look field left on auto that the planner resolved. */
export function autoResolutions(options: StudioOptions | null, bundle: ProjectBundle, scene: Scene | null) {
  const look = scene?.effective.look ?? bundle.effective.look
  const resolved = { ...bundle.project.resolvedLook, ...(scene?.plan?.resolvedLook ?? {}) }
  return LOOK_FIELDS.filter((f) => look[f] === 'auto' && resolved[f]).map((f) => ({
    field: f,
    label: LOOK_LABEL[f],
    value: optionLabel(options, f, resolved[f]),
  }))
}

/** Above either, Render asks first: one click can otherwise queue hours of GPU time. */
const BIG_RENDER_S = 60 * 60
const BIG_RENDER_JOBS = 20

/** "Auto: 3 clips of 10.1 s" from the compiled clips. */
export function clipSummary(scene: Scene, fps: number): string | null {
  const scenic = scene.clips.filter((c) => c.kind === 'scene')
  if (!scenic.length) return null
  const policy = scene.effective.config.clip.policy
  const word = policy === 'auto' ? 'Auto' : policy === 'fixed' ? 'Fixed' : 'Max'
  const lens = scenic.map((c) => c.renderFrames / fps)
  const lo = Math.min(...lens)
  const hi = Math.max(...lens)
  const size = Math.abs(hi - lo) < 0.05 ? `${sec(lo)} s` : `${sec(lo)}–${sec(hi)} s`
  return `${word}: ${scenic.length} clip${scenic.length === 1 ? '' : 's'} of ${size}`
}

const ATTEMPT_LABEL: Record<ConfidentialRecord['attempts'][number]['outcome'], string> = {
  ok: 'planned',
  refused: 'declined',
  error: 'failed',
  audit_failed: 'held back by the local check',
  redact_failed: 'redaction failed',
}

/** How a confidential plan was made, and exactly what the cloud received. */
function ConfidentialBadge({ record }: { record: ConfidentialRecord }) {
  const cloud = record.outcome === 'cloud'
  return (
    <details className="mt-2.5 rounded-lg border border-accent/20 bg-accent/[0.04] px-2.5 py-1.5 text-[11.5px] text-white/60 max-lg:text-[12.5px]">
      <summary className="flex cursor-pointer list-none flex-wrap items-center gap-x-2 gap-y-0.5 touch:min-h-9">
        <Lock className="size-3.5 shrink-0 text-accent/80" />
        <span className="font-medium text-white/80">Confidential</span>
        <span>
          {cloud
            ? `${record.tokens} detail${record.tokens === 1 ? '' : 's'} kept on this server · ${record.model} saw redaction level ${record.level}`
            : 'planned fully on the local model'}
        </span>
        <span className="ml-auto text-white/35">what the cloud saw</span>
      </summary>
      <div className="mt-2 space-y-2 border-t border-white/[0.06] pt-2">
        {record.attempts.length > 0 && (
          <ol className="space-y-0.5">
            {record.attempts.map((a, i) => (
              <li key={i}>
                {i + 1}. {a.model}, level {a.level}: {ATTEMPT_LABEL[a.outcome]}
                {a.detail && <span className="text-white/35"> ({a.detail})</span>}
              </li>
            ))}
          </ol>
        )}
        {record.sent.length === 0 ? (
          <p className="text-white/45">Nothing was sent to the cloud.</p>
        ) : (
          record.sent.map((x, i) => (
            <div key={i}>
              <div className="mb-1 text-[10.5px] font-medium tracking-wide text-white/35 uppercase">
                Sent to {x.model} · level {x.level} (plus the fixed planner instructions)
              </div>
              <pre className="scroll-thin max-h-64 overflow-auto rounded-md bg-black/30 p-2 font-mono text-[11px] leading-relaxed whitespace-pre-wrap text-white/65">{x.user}</pre>
            </div>
          ))
        )}
      </div>
    </details>
  )
}

/** Cuts vs one continuous take (scene-level override). */
function ContinuitySetting({ studio, scene, onReplan }: { studio: StudioApi; scene: Scene; onReplan: () => void }) {
  const value = scene.effective.config.clip.continuity ?? 'cuts'
  const plannedFor = scene.plan?.continuity ?? 'cuts'
  const mismatch = scene.shots.length > 0 && !!scene.plan && plannedFor !== value
  return (
    <div className="mt-3 flex flex-wrap items-center gap-2 max-lg:gap-2.5">
      <span className="text-[11px] font-medium tracking-wide text-white/40 uppercase max-lg:w-full max-lg:text-[11.5px]">Flow</span>
      <Seg<Continuity>
        ariaLabel="Scene continuity"
        className="w-[230px] max-lg:w-full"
        value={value}
        onChange={(c) => void studio.patchScene(scene.id, { configOverrides: { clip: { continuity: c } } })}
        options={[
          { value: 'cuts', label: 'Cuts', title: 'Shots are camera cuts; clips split at cuts and start fresh' },
          { value: 'continuous', label: 'One take', title: 'One unbroken take: the camera moves between beats and every clip continues the last frames of the previous one' },
        ]}
      />
      <span className="text-[11px] leading-snug text-white/40 max-lg:text-[12px]">
        {value === 'continuous'
          ? 'Each clip picks up from the last frames of the previous take, so motion carries across clips.'
          : 'Each clip starts fresh at a camera cut.'}
      </span>
      {mismatch && (
        <div className="flex w-full flex-wrap items-center gap-2 rounded-lg border border-amber-300/20 bg-amber-300/[0.06] px-2.5 py-1.5 text-[11.5px] text-amber-100/80 max-lg:text-[12.5px]">
          <span className="min-w-0 flex-1">
            {value === 'continuous'
              ? 'These shots were written as separate cuts. Re-plan so each beat picks up where the last one ends.'
              : 'These shots were written as one take. Re-plan for a cut-based shot list.'}
          </span>
          <Btn className="max-lg:w-full" icon={<ListOrdered className="size-3.5" />} busy={studio.isBusy(`plan:${scene.id}`)} onClick={onReplan}>
            Re-plan shots
          </Btn>
        </div>
      )}
    </div>
  )
}

/** Quality and takes for this scene's renders, beside the Render button (scene-level overrides). */
function RenderSettings({ studio, scene }: { studio: StudioApi; scene: Scene }) {
  const cfg = scene.effective.config
  const quality: Quality = cfg.sampling.steps ? cfg.sampling.quality : cfg.sampling.turbo && cfg.sampling.quality === 'standard' ? 'fast' : cfg.sampling.quality
  const qualities = studio.options?.qualities ?? [
    { id: 'fast' as Quality, label: 'Fast', steps: [8, 12] as [number, number] },
    { id: 'standard' as Quality, label: 'Standard', steps: [20, 25] as [number, number] },
    { id: 'high' as Quality, label: 'High', steps: [30, 35] as [number, number] },
  ]
  const steps = [...new Set(scene.clips.map((c) => c.steps))].sort((a, b) => a - b)
  const stepsText = cfg.sampling.steps
    ? `${cfg.sampling.steps} steps (custom, set in Settings › Render)`
    : steps.length
      ? `${steps.length > 1 ? `${steps[0]}–${steps[steps.length - 1]}` : steps[0]} steps`
      : (() => {
          const q = qualities.find((x) => x.id === quality)
          return q ? `${q.steps[0]} steps, ${q.steps[1]} with references` : ''
        })()
  const setTakes = (n: number) => void studio.patchScene(scene.id, { configOverrides: { takes: Math.max(1, Math.min(8, n)) } })
  return (
    <div className="mt-3 flex flex-wrap items-center gap-2 max-lg:gap-2.5">
      <span className="text-[11px] font-medium tracking-wide text-white/40 uppercase max-lg:w-full max-lg:text-[11.5px]">Render</span>
      <Seg<Quality>
        ariaLabel="Render quality"
        className="w-[230px] max-lg:w-full"
        value={quality}
        onChange={(q) => void studio.patchScene(scene.id, { configOverrides: { sampling: { quality: q, turbo: null, steps: null } } })}
        options={qualities.map((q) => ({
          value: q.id,
          label: q.label,
          title: `${q.steps[0]} steps text-only, ${q.steps[1]} with references${q.id === 'fast' ? ' (turbo LoRA on text-only clips)' : ''}`,
        }))}
      />
      <div className="flex h-8 items-center rounded-lg border border-white/[0.08] bg-white/[0.03] max-lg:h-10" role="group" aria-label="Takes per clip">
        <button type="button" aria-label="Fewer takes" className="h-full px-2.5 text-white/60 hover:text-white disabled:opacity-30" disabled={cfg.takes <= 1} onClick={() => setTakes(cfg.takes - 1)}>
          −
        </button>
        <span className="min-w-[64px] text-center text-[12px] text-white/80 tabular-nums max-lg:text-[13px]">
          {cfg.takes} take{cfg.takes === 1 ? '' : 's'}
        </span>
        <button type="button" aria-label="More takes" className="h-full px-2.5 text-white/60 hover:text-white disabled:opacity-30" disabled={cfg.takes >= 8} onClick={() => setTakes(cfg.takes + 1)}>
          +
        </button>
      </div>
      {stepsText && <span className="text-[11px] text-white/40 tabular-nums max-lg:text-[12px]">{stepsText}</span>}
      {!!studio.options?.loras?.length && (
        <div className="w-[260px] max-lg:w-full">
          <LoraPicker
            commitOnRelease
            loras={studio.options.loras}
            range={[0, 2]}
            value={cfg.lora?.name ?? null}
            strength={cfg.lora?.strength ?? 1}
            onChange={(name) => void studio.patchScene(scene.id, { configOverrides: { lora: { name, strength: cfg.lora?.strength ?? 1 } } })}
            onStrength={(strength) => void studio.patchScene(scene.id, { configOverrides: { lora: { name: cfg.lora?.name ?? null, strength } } })}
          />
        </div>
      )}
    </div>
  )
}

export function SceneEditor({
  studio,
  scene,
  confirmOverwrite,
  onSelectClip,
}: {
  studio: StudioApi
  scene: Scene
  confirmOverwrite: (c: CompileConflict) => Promise<boolean>
  onSelectClip?: (id: string) => void
}) {
  const { options, bundle } = studio
  const [prompt, setPrompt] = useState(scene.prompt)
  const [method, setMethod] = useState<'llm' | 'heuristic'>('llm')
  const taRef = useRef<HTMLTextAreaElement>(null)
  const pending = useRef<{ text: string; p: Promise<unknown> } | null>(null)
  const dirty = prompt !== scene.prompt

  useEffect(() => {
    if (document.activeElement !== taRef.current) setPrompt(scene.prompt)
  }, [scene.prompt])

  /** Saves the prompt once; Plan/Compile await the same request the blur already started. */
  const flush = (): Promise<unknown> => {
    if (pending.current && (prompt === scene.prompt || pending.current.text === prompt)) return pending.current.p
    if (prompt === scene.prompt) return Promise.resolve()
    const p = studio.patchScene(scene.id, { prompt }).finally(() => {
      if (pending.current?.p === p) pending.current = null
    })
    pending.current = { text: prompt, p }
    return p
  }

  const insert = (text: string, caretBack = 0) => {
    const ta = taRef.current
    const start = ta?.selectionStart ?? prompt.length
    const end = ta?.selectionEnd ?? prompt.length
    const before = prompt.slice(0, start)
    const pad = before && !/\s$/.test(before) ? ' ' : ''
    const next = `${before}${pad}${text}${prompt.slice(end)}`
    setPrompt(next)
    requestAnimationFrame(() => {
      if (!ta) return
      const pos = before.length + pad.length + text.length - caretBack
      ta.focus()
      ta.setSelectionRange(pos, pos)
    })
  }

  const planBusy = studio.isBusy(`plan:${scene.id}`)
  const compileBusy = studio.isBusy(`compile:${scene.id}`)
  const renderBusy = studio.isBusy(`render:${scene.id}`)
  const summary = clipSummary(scene, options?.fps ?? 24)
  const autos = bundle ? autoResolutions(options, bundle, scene) : []
  const subjects = bundle?.subjects ?? []
  const warnings = [...(scene.plan?.warnings ?? []), ...scene.warnings]
  const unknown = bundle ? unknownHandles(prompt, subjects.map((s) => s.handle), scene.shots) : []
  const [ask, confirmDialog] = useConfirm()

  return (
    <section className="rounded-xl border border-white/[0.07] bg-panel p-3 max-lg:p-2.5">
      {confirmDialog}
      <div className="grid grid-cols-[minmax(0,1fr)_110px_auto] items-end gap-2 max-sm:grid-cols-[minmax(0,1fr)_88px_auto]">
        <div>
          <div className="mb-1 text-[11px] font-medium text-white/45">Title</div>
          <TextField ariaLabel="Scene title" value={scene.title} onCommit={(title) => void studio.patchScene(scene.id, { title })} />
        </div>
        <div>
          <div className="mb-1 text-[11px] font-medium text-white/45">Duration (s)</div>
          <NumberField
            ariaLabel="Scene duration in seconds"
            value={scene.durationS}
            min={2}
            max={600}
            step={0.5}
            onCommit={(v) => v != null && void studio.patchScene(scene.id, { durationS: v })}
          />
        </div>
        <span className="flex max-lg:[&>button]:h-10 max-lg:[&>button]:min-w-10">
          <ConfirmDelete
            title={`Delete scene “${scene.title || 'Untitled'}”?`}
            body={`Its ${countOf(scene.clips.length, 'clip')}, ${countOf(scene.clips.reduce((n, c) => n + c.takes.length, 0), 'take')} and cuts are deleted for good. This cannot be undone.`}
            onConfirm={() => void studio.deleteScene(scene.id)}
          />
        </span>
      </div>

      <div className="mt-2.5">
        <div className="mb-1 flex items-center gap-2 text-[11px] text-white/45">
          <span className="font-medium">Prompt</span>
          {dirty && <span className="text-amber-200/70">unsaved · saves on blur</span>}
          {studio.isBusy(`scene:${scene.id}`) && <Loader2 className="size-3 animate-spin" />}
        </div>
        <textarea
          ref={taRef}
          id="studio-prompt"
          value={prompt}
          rows={4}
          onChange={(e) => setPrompt(e.target.value)}
          onBlur={() => void flush()}
          placeholder='@maya walks into the rain-soaked diner and sits across from @leo. @maya @speaks("You came back.")'
          className="scroll-thin w-full resize-y rounded-lg border border-white/[0.08] bg-white/[0.03] px-3 py-2 text-[13px] leading-relaxed text-white/85 outline-none transition placeholder:text-white/25 hover:border-white/15 focus:border-accent/50 max-lg:text-base"
        />
        <div className="mt-1 flex flex-wrap items-center gap-1 max-lg:mt-1.5 max-lg:gap-1.5">
          {subjects.map((s) => (
            <button
              key={s.id}
              type="button"
              onMouseDown={(e) => e.preventDefault()}
              onClick={() => insert(`@${s.handle} `)}
              className="rounded-md border border-white/[0.07] bg-white/[0.03] px-1.5 py-px text-[11px] text-white/60 transition hover:border-accent/40 hover:text-accent max-lg:h-9 max-lg:rounded-lg max-lg:px-2.5 max-lg:text-[13px]"
            >
              @{s.handle}
            </button>
          ))}
          <button
            type="button"
            onMouseDown={(e) => e.preventDefault()}
            onClick={() => insert('@speaks("")', 2)}
            className="inline-flex items-center gap-1 rounded-md border border-white/[0.07] bg-white/[0.03] px-1.5 py-px text-[11px] text-white/60 transition hover:border-accent/40 hover:text-accent max-lg:h-9 max-lg:rounded-lg max-lg:px-2.5 max-lg:text-[13px]"
          >
            <Quote className="size-2.5" /> @speaks
          </button>
          <button
            type="button"
            onMouseDown={(e) => e.preventDefault()}
            onClick={() => insert('@narrates("")', 2)}
            className="inline-flex items-center gap-1 rounded-md border border-white/[0.07] bg-white/[0.03] px-1.5 py-px text-[11px] text-white/60 transition hover:border-accent/40 hover:text-accent max-lg:h-9 max-lg:rounded-lg max-lg:px-2.5 max-lg:text-[13px]"
          >
            <Quote className="size-2.5" /> @narrates
          </button>
          <span className="ml-auto text-[10.5px] text-white/30 max-lg:ml-0 max-lg:w-full max-lg:text-[12px] max-lg:leading-snug">
            Use @handle for subjects; put @speaks("exact words") right after a @handle for locked dialogue, and @narrates("exact words") for locked voice-over.
          </span>
        </div>
        {unknown.length > 0 && (
          <p role="status" className="mt-1 text-[11px] leading-snug text-amber-200/80 max-lg:text-[12.5px]">
            No subject named {unknown.map((h) => `@${h}`).join(', ')}: {unknown.length === 1 ? 'it is' : 'they are'} left out of the briefs. Add{' '}
            {unknown.length === 1 ? 'it' : 'them'} in Cast or fix the spelling.
          </p>
        )}
      </div>

      <ContinuitySetting
        studio={studio}
        scene={scene}
        onReplan={async () => {
          await flush()
          void studio.planScene(scene.id, method, true)
        }}
      />
      <RenderSettings studio={studio} scene={scene} />

      <div className="mt-3 flex flex-wrap items-center gap-2">
        <Seg
          ariaLabel="Planning method"
          className="w-[150px] max-lg:w-full"
          value={method}
          onChange={setMethod}
          options={[
            { value: 'llm', label: 'LLM', title: 'Plan shots with the language model' },
            { value: 'heuristic', label: 'Heuristic', title: 'Plan shots with rules only (no LLM)' },
          ]}
        />
        <Btn
          className="max-lg:flex-1"
          icon={<ListOrdered className="size-3.5" />}
          busy={planBusy}
          onClick={async () => {
            await flush()
            void studio.planScene(scene.id, method, scene.shots.length > 0)
          }}
        >
          {scene.shots.length ? 'Re-plan shots' : 'Plan shots'}
        </Btn>
        <Btn
          className="max-lg:flex-1"
          icon={<Wand2 className="size-3.5" />}
          busy={compileBusy}
          disabled={!scene.shots.length}
          title={scene.shots.length ? 'Split into clips and compile briefs (no GPU)' : 'Plan shots first'}
          onClick={async () => {
            await flush()
            void studio.compileScene(scene.id, confirmOverwrite)
          }}
        >
          Compile
        </Btn>
        <Btn
          variant="primary"
          className="max-lg:w-full"
          icon={<Play className="size-3.5" />}
          busy={renderBusy}
          disabled={!scene.clips.length}
          title={scene.clips.length ? `≈ ${minutes(scene.estimateS)} of GPU time for un-rendered clips` : 'Compile first'}
          onClick={async () => {
            const takes = scene.effective.config.takes
            const jobs = scene.clips.filter((c) => !c.takes.length && (c.status === 'idle' || c.status === 'error')).length * takes
            if (
              (scene.estimateS > BIG_RENDER_S || jobs > BIG_RENDER_JOBS) &&
              !(await ask({
                title: `Queue ${countOf(jobs, 'render')}?`,
                body: `This uses about ${minutes(scene.estimateS)} of GPU time (${countOf(takes, 'take')} of each un-rendered clip). Other renders wait behind it.`,
                confirmLabel: 'Render',
              }))
            )
              return
            void studio.renderScene(scene.id, { takes })
          }}
        >
          Render · {scene.effective.config.takes} take{scene.effective.config.takes === 1 ? '' : 's'}
        </Btn>
        <span className="ml-auto flex items-center gap-2 text-[11.5px] text-white/45 tabular-nums max-lg:ml-0 max-lg:w-full max-lg:flex-wrap max-lg:text-[12.5px] max-lg:empty:hidden">
          {summary ? (
            <span className="inline-flex items-center gap-1 text-white/70">
              <Clapperboard className="size-3.5 text-accent/80" />
              {summary}
            </span>
          ) : scene.shots.length ? (
            <span>Not compiled yet</span>
          ) : null}
          {scene.estimateS > 0 && <span>≈ {minutes(scene.estimateS)} GPU</span>}
        </span>
      </div>

      {(scene.plan?.summary || autos.length > 0) && (
        <div className="mt-2.5 flex flex-wrap items-center gap-1">
          {scene.plan?.summary && <p className="mr-2 w-full text-[11.5px] leading-snug text-white/50 max-lg:text-[12.5px]">{scene.plan.summary}</p>}
          {autos.map((a) => (
            <span key={a.field} className="rounded-md border border-white/[0.06] bg-white/[0.02] px-1.5 py-px text-[10.5px] text-white/50 max-lg:text-[12px]">
              {a.label} <span className={cn('text-white/75')}>· Auto: {a.value}</span>
            </span>
          ))}
        </div>
      )}
      {scene.plan?.confidential && <ConfidentialBadge record={scene.plan.confidential} />}
      <SceneRawPromptsPanel scene={scene} onSelectClip={onSelectClip} />
      {warnings.length > 0 && (
        <div className="mt-2.5">
          <Notes items={warnings} />
        </div>
      )}
    </section>
  )
}
