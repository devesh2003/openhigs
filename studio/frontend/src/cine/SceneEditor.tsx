import { useEffect, useRef, useState } from 'react'
import { Clapperboard, ListOrdered, Loader2, Play, Quote, Wand2 } from 'lucide-react'
import { DeleteButton } from '../components/JobControls'
import { cn } from '../lib/utils'
import type { CompileConflict } from './api'
import { LOOK_LABEL, minutes, optionLabel, sec } from './lib'
import type { LookField, ProjectBundle, Scene, StudioOptions } from './types'
import type { StudioApi } from './useStudio'
import { Btn, Notes, NumberField, Seg, TextField } from './ui'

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

export function SceneEditor({
  studio,
  scene,
  confirmOverwrite,
}: {
  studio: StudioApi
  scene: Scene
  confirmOverwrite: (c: CompileConflict) => Promise<boolean>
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

  return (
    <section className="rounded-xl border border-white/[0.07] bg-panel p-3 max-lg:p-2.5">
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
          <DeleteButton onConfirm={() => void studio.deleteScene(scene.id)} />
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
          <span className="ml-auto text-[10.5px] text-white/30 max-lg:ml-0 max-lg:w-full max-lg:text-[12px] max-lg:leading-snug">
            Use @handle for subjects; put @speaks("exact words") right after a @handle for locked dialogue.
          </span>
        </div>
      </div>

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
          onClick={() => void studio.renderScene(scene.id, { takes: scene.effective.config.takes })}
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
      {warnings.length > 0 && (
        <div className="mt-2.5">
          <Notes items={warnings} />
        </div>
      )}
    </section>
  )
}
