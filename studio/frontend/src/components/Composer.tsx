import { useEffect, useState } from 'react'
import { Film, Info, Loader2, Settings2, Sparkles, Wand2 } from 'lucide-react'
import { resolveStyle, styleOptions, type Config, type Creativity, type LoraOption } from '../api'
import type { HealthState } from '../hooks/useBackend'
import { DEFAULT_COMPOSER, type KeyframeSlot, type RefItem, type useComposer } from '../hooks/useComposer'
import { cn } from '../lib/utils'
import { AspectPicker, DurationSlider, SeedInput, ShotsControl } from './Controls'
import { KeyframeSlots } from './KeyframeSlots'
import { PromptInput } from './PromptInput'
import { ReferencesTray } from './ReferencesTray'
import { StylePicker } from './StylePicker'
import { Collapsible, Label, Segmented, Switch, Tooltip } from './ui'

type ComposerApi = ReturnType<typeof useComposer>

interface Props {
  config: Config
  composer: ComposerApi
  health: HealthState
  submitting: boolean
  onGenerate: () => void
  onChooseAssets: (target: 'references' | KeyframeSlot) => void
  onClipRef: (item: RefItem) => void
}

const cap = (s: string) => s.charAt(0).toUpperCase() + s.slice(1)

export function Composer({ config, composer, health, submitting, onGenerate, onChooseAssets, onClipRef }: Props) {
  const { state, patch, addFiles, removeRef, renameRef, setRefRole, setKeyframe, rollSeed } = composer
  const styles = styleOptions(config)
  const style = resolveStyle(state.style, config)
  const uploading =
    state.references.some((r) => r.status === 'uploading') ||
    state.startFrame?.status === 'uploading' ||
    state.endFrame?.status === 'uploading'
  const emptyPrompt = state.prompt.trim().length === 0
  const disabled = emptyPrompt || uploading || submitting
  const keyframeCount = Number(!!state.startFrame) + Number(!!state.endFrame)
  const gpuDown = health.status === 'ok' && !health.health.gpu
  const offline = health.status === 'offline'

  const advancedSummary = [
    state.takes > 1 ? `${state.takes} takes` : null,
    state.seedLocked && state.seed != null ? `seed ${state.seed}` : null,
    state.creativity !== DEFAULT_COMPOSER.creativity ? state.creativity : null,
    state.shots === 'writer' ? 'writer shots' : typeof state.shots === 'number' ? `${state.shots} shot${state.shots > 1 ? 's' : ''}` : null,
  ]
    .filter(Boolean)
    .join(' · ')

  return (
    <form
      className="flex min-h-full flex-col"
      onSubmit={(e) => {
        e.preventDefault()
        if (!disabled) onGenerate()
      }}
    >
      <div className="flex-1 space-y-6 px-5 pt-5 pb-6 max-sm:px-4">
        <section>
          <div className="relative mb-2 flex flex-wrap items-center gap-x-1.5 gap-y-1.5">
            <label htmlFor="prompt" className="mr-auto text-[12px] font-medium tracking-wide text-white/55">
              Prompt
            </label>
            <StylePicker value={style} options={styles} disabled={!state.enhance} onChange={(id) => patch({ style: id })} />
            <div className="flex items-center gap-2">
              <Tooltip
                side="bottom"
                align="end"
                content={
                  <>
                    <span className="font-medium text-white">Context-IR brief compiler.</span> Rewrites your prompt into a
                    structured shot brief (camera, light, motion, audio) before generation, directed in the chosen style.
                  </>
                }
              >
                <span className="flex items-center gap-1.5 text-[12px] text-white/55">
                  <Wand2 className={cn('size-3.5 transition-colors', state.enhance ? 'text-accent' : 'text-white/40')} />
                  Enhance
                </span>
              </Tooltip>
              <Switch checked={state.enhance} onChange={(v) => patch({ enhance: v })} label="Enhance prompt (Context-IR brief compiler)" />
            </div>
          </div>
          <PromptInput
            value={state.prompt}
            onChange={(prompt) => patch({ prompt })}
            maxChars={config.limits.prompt_chars}
            references={state.references}
            onSubmit={() => !disabled && onGenerate()}
          />
        </section>

        <section>
          <Label
            hint={
              state.references.length ? (
                <>
                  <span className="touch:hidden">Click</span>
                  <span className="hidden touch:inline">Tap</span> a name to rename
                </>
              ) : undefined
            }
          >
            References
          </Label>
          <ReferencesTray
            items={state.references}
            config={config}
            onAdd={addFiles}
            onChoose={() => onChooseAssets('references')}
            onRemove={removeRef}
            onRename={renameRef}
            onRole={setRefRole}
            onClip={onClipRef}
          />
        </section>

        <Collapsible
          title="Keyframes"
          icon={<Film className="size-4" />}
          badge={
            keyframeCount > 0 ? (
              <span className="rounded-full bg-accent/15 px-1.5 py-px text-[10.5px] font-semibold text-accent">{keyframeCount}</span>
            ) : (
              <span className="text-[11px] text-white/30">Optional</span>
            )
          }
        >
          <KeyframeSlots start={state.startFrame} end={state.endFrame} onSet={setKeyframe} onChoose={onChooseAssets} />
        </Collapsible>

        <DurationSlider value={state.duration} onChange={(duration) => patch({ duration })} config={config} />

        <AspectPicker value={state.aspect} onChange={(aspect) => patch({ aspect })} options={config.aspect_ratios} />

        <div>
          <Label>Quality</Label>
          <Segmented
            ariaLabel="Quality"
            value={state.quality}
            onChange={(quality) => patch({ quality })}
            options={config.qualities.map((q) => ({ value: q.id, label: q.label, title: `${q.steps} sampling steps` }))}
          />
        </div>

        {!!config.loras?.length && (
          <LoraPicker
            loras={config.loras}
            range={config.lora_strength_range ?? [0, 2]}
            value={state.lora}
            strength={state.loraStrength}
            onChange={(lora) => patch({ lora })}
            onStrength={(loraStrength) => patch({ loraStrength })}
          />
        )}

        <Collapsible
          title="Advanced"
          icon={<Settings2 className="size-4" />}
          badge={advancedSummary ? <span className="max-w-[150px] truncate text-[11px] text-white/35">{advancedSummary}</span> : null}
        >
          <div>
            <Label>Takes</Label>
            <Segmented
              ariaLabel="Takes"
              value={state.takes}
              onChange={(takes) => patch({ takes })}
              options={Array.from({ length: config.limits.takes }, (_, i) => ({ value: i + 1, label: String(i + 1) }))}
            />
          </div>
          <SeedInput
            seed={state.seed}
            locked={state.seedLocked}
            onSeed={(seed) => patch({ seed })}
            onLock={(seedLocked) => patch({ seedLocked })}
            onRoll={rollSeed}
          />
          <div>
            <Label>Music</Label>
            <Segmented
              ariaLabel="Music"
              value={state.music}
              onChange={(music) => patch({ music })}
              options={[
                { value: 'auto', label: 'Auto' },
                { value: 'none', label: 'None' },
              ]}
            />
          </div>
          <div>
            <Label>Creativity</Label>
            <Segmented<Creativity>
              ariaLabel="Creativity"
              size="sm"
              value={state.creativity}
              onChange={(creativity) => patch({ creativity })}
              options={config.creativity.map((c) => ({ value: c, label: cap(c) }))}
            />
          </div>
          <ShotsControl value={state.shots} onChange={(shots) => patch({ shots })} showWriter={config.shot_modes?.includes('writer') ?? true} />
        </Collapsible>
      </div>

      <div className="sticky bottom-(--footer-h) z-10 border-t border-white/[0.06] bg-panel/90 px-5 pt-3 pb-4 backdrop-blur-xl max-sm:px-4 max-sm:pt-2.5 max-sm:pb-3 lg:bottom-0">
        {(gpuDown || offline) && (
          <div
            className={cn(
              'mb-3 flex items-start gap-2 rounded-xl border px-3 py-2 text-[11.5px] leading-snug max-sm:mb-2 max-sm:py-1.5',
              offline ? 'border-rose-400/20 bg-rose-400/[0.06] text-rose-200/90' : 'border-amber-400/20 bg-amber-400/[0.06] text-amber-200/90',
            )}
          >
            <Info className="mt-px size-3.5 shrink-0" />
            <span className="sm:hidden">{offline ? 'Backend unreachable — generations will fail.' : 'GPU unavailable — new jobs will queue.'}</span>
            <span className="max-sm:hidden">
              {offline
                ? 'Backend unreachable. Generations will fail until it is back online.'
                : 'GPU unavailable right now — new jobs will wait in the queue until it is back.'}
            </span>
          </div>
        )}
        <button
          type="submit"
          disabled={disabled}
          className={cn(
            'group relative flex h-12 w-full items-center justify-center gap-2 overflow-hidden rounded-2xl text-[14.5px] font-semibold transition-all duration-200',
            disabled
              ? 'cursor-not-allowed bg-white/[0.06] text-white/30'
              : 'bg-accent text-accent-ink shadow-[0_8px_30px_-8px_rgb(198_255_61/0.55)] hover:bg-accent-hover hover:shadow-[0_10px_40px_-8px_rgb(198_255_61/0.7)] active:scale-[0.99]',
          )}
        >
          {submitting ? (
            <Loader2 className="size-4 animate-spin" />
          ) : uploading ? (
            <Loader2 className="size-4 animate-spin" />
          ) : (
            <Sparkles className="size-4 transition-transform duration-300 group-hover:rotate-12" />
          )}
          <span>{submitting ? 'Submitting…' : uploading ? 'Waiting for uploads…' : 'Generate'}</span>
          {!submitting && !uploading && (
            <span
              className={cn(
                'ml-1 rounded-full px-2 py-0.5 text-[11.5px] font-semibold tabular-nums',
                disabled ? 'bg-white/[0.06]' : 'bg-black/15',
              )}
            >
              {state.takes} {state.takes === 1 ? 'take' : 'takes'}
            </span>
          )}
        </button>
        <div className="mt-2 flex items-center justify-center gap-1 text-[10.5px] text-white/25 touch:hidden">
          {emptyPrompt ? (
            'Write a prompt to start'
          ) : (
            <>
              <kbd className="font-sans">Ctrl</kbd>/<kbd className="font-sans">⌘</kbd>
              <span>+ Enter to generate</span>
            </>
          )}
        </div>
      </div>
    </form>
  )
}


/** A style LoRA from ComfyUI's models/loras, applied on top of any quality, and its strength. */
export function LoraPicker({
  loras,
  range,
  value,
  strength,
  onChange,
  onStrength,
  commitOnRelease = false,
}: {
  loras: LoraOption[]
  range: [number, number]
  value: string | null
  strength: number
  onChange: (id: string | null) => void
  onStrength: (s: number) => void
  /** Report the strength only when the slider is let go (each report saves and recompiles in the studio). */
  commitOnRelease?: boolean
}) {
  const [live, setLive] = useState(strength)
  useEffect(() => setLive(strength), [strength])
  const commit = () => live !== strength && onStrength(live)
  return (
    <div>
      <Label hint={value ? `strength ${live.toFixed(2)}` : undefined}>LoRA</Label>
      <select
        aria-label="LoRA"
        value={value ?? ''}
        onChange={(e) => onChange(e.target.value || null)}
        className="h-9 w-full rounded-xl border border-white/[0.08] bg-white/[0.03] px-3 text-[13px] text-white/85 outline-none transition hover:border-white/15 focus:border-accent/50 touch:h-11 touch:text-base"
      >
        <option value="">None</option>
        {loras.map((l) => (
          <option key={l.id} value={l.id}>
            {l.label}
          </option>
        ))}
      </select>
      {value && (
        <input
          type="range"
          aria-label="LoRA strength"
          min={range[0]}
          max={Math.min(range[1], 1.5)}
          step={0.05}
          value={live}
          onChange={(e) => {
            setLive(Number(e.target.value))
            if (!commitOnRelease) onStrength(Number(e.target.value))
          }}
          onPointerUp={commitOnRelease ? commit : undefined}
          onKeyUp={commitOnRelease ? commit : undefined}
          onBlur={commitOnRelease ? commit : undefined}
          className="mt-2.5 w-full accent-[var(--color-accent)] touch:h-8"
        />
      )}
      {value && loras.find((l) => l.id === value)?.note && (
        <p className="mt-1.5 text-[11px] leading-snug text-white/40">{loras.find((l) => l.id === value)!.note}</p>
      )}
    </div>
  )
}
