import { useRef } from 'react'
import { Dices, Lock, LockOpen, Minus, Plus } from 'lucide-react'
import type { Aspect, Config, Shots } from '../api'
import { cn, formatSeconds, snapFrames } from '../lib/utils'
import { Label, Segmented, Tooltip } from './ui'

export function DurationSlider({ value, onChange, config }: { value: number; onChange: (v: number) => void; config: Config }) {
  const [min, max] = config.duration_range
  const frames = snapFrames(value, config)
  const real = frames / config.fps
  const fill = ((value - min) / (max - min)) * 100
  return (
    <div>
      <Label
        htmlFor="duration"
        hint={
          <span>
            <span className="text-white/70">{value} s</span>
            <span className="mx-1 text-white/25">→</span>
            <span className="text-accent/90">{formatSeconds(real)} s</span>
            <span className="text-white/30"> · {frames} frames</span>
          </span>
        }
      >
        Duration
      </Label>
      <input
        id="duration"
        type="range"
        min={min}
        max={max}
        step={1}
        value={value}
        onChange={(e) => onChange(Number(e.target.value))}
        aria-valuetext={`${value} seconds, snaps to ${formatSeconds(real)} seconds (${frames} frames)`}
        className="range-accent w-full"
        style={{ ['--fill' as string]: `${fill}%` }}
      />
      <div className="mt-0.5 flex justify-between px-0.5 text-[10.5px] text-white/25 tabular-nums">
        <span>{min}s</span>
        <span>{max}s</span>
      </div>
    </div>
  )
}

function RatioIcon({ aspect, active }: { aspect: Aspect; active: boolean }) {
  if (aspect === 'auto') {
    return (
      <span
        className={cn(
          'flex h-[14px] w-[18px] items-center justify-center rounded-[3px] border border-dashed text-[8px] font-bold',
          active ? 'border-accent text-accent' : 'border-current',
        )}
      >
        A
      </span>
    )
  }
  const [w, h] = aspect.split(':').map(Number)
  const box = 18
  const scale = box / Math.max(w, h)
  return (
    <span className="flex size-[18px] items-center justify-center">
      <span
        className={cn('rounded-[3px] border-[1.5px]', active ? 'border-accent bg-accent/15' : 'border-current')}
        style={{ width: Math.max(6, w * scale), height: Math.max(6, h * scale) }}
      />
    </span>
  )
}

export function AspectPicker({ value, onChange, options }: { value: Aspect; onChange: (a: Aspect) => void; options: Aspect[] }) {
  return (
    <div>
      <Label>Aspect ratio</Label>
      <div role="radiogroup" aria-label="Aspect ratio" className="grid grid-cols-4 gap-1.5 sm:grid-cols-7">
        {options.map((a) => {
          const active = a === value
          return (
            <button
              key={a}
              type="button"
              role="radio"
              aria-checked={active}
              onClick={() => onChange(a)}
              className={cn(
                'flex h-[52px] flex-col items-center justify-center gap-1.5 rounded-xl border text-[11px] font-medium transition duration-150',
                active
                  ? 'border-accent/40 bg-accent/[0.08] text-white'
                  : 'border-white/[0.07] bg-white/[0.02] text-white/45 hover:border-white/15 hover:bg-white/[0.05] hover:text-white/80',
              )}
            >
              <RatioIcon aspect={a} active={active} />
              <span>{a === 'auto' ? 'Auto' : a}</span>
            </button>
          )
        })}
      </div>
    </div>
  )
}

export function SeedInput({
  seed,
  locked,
  onSeed,
  onLock,
  onRoll,
}: {
  seed: number | null
  locked: boolean
  onSeed: (v: number | null) => void
  onLock: (v: boolean) => void
  onRoll: () => void
}) {
  return (
    <div>
      <Label htmlFor="seed" hint={locked ? 'Fixed' : 'Random each run'}>
        Seed
      </Label>
      <div className="flex gap-1.5">
        <div
          className={cn(
            'flex h-9 min-w-0 flex-1 items-center rounded-xl border bg-white/[0.03] px-3 transition focus-within:border-white/20 touch:h-10',
            locked ? 'border-white/[0.1]' : 'border-white/[0.07]',
          )}
        >
          <input
            id="seed"
            type="number"
            inputMode="numeric"
            min={0}
            placeholder="Random"
            value={seed ?? ''}
            onChange={(e) => {
              const raw = e.target.value
              if (raw === '') {
                onSeed(null)
                onLock(false)
                return
              }
              const n = Math.max(0, Math.min(2 ** 32 - 1, Math.floor(Number(raw))))
              if (Number.isFinite(n)) {
                onSeed(n)
                onLock(true)
              }
            }}
            className={cn(
              'no-spin w-full bg-transparent text-[13px] tabular-nums outline-none placeholder:text-white/30 focus-visible:outline-none',
              locked ? 'text-white' : 'text-white/40',
            )}
          />
        </div>
        <Tooltip align="end" content={locked ? 'Seed locked — click to randomize each run' : 'Lock this seed'}>
          <button
            type="button"
            aria-pressed={locked}
            aria-label={locked ? 'Unlock seed' : 'Lock seed'}
            onClick={() => {
              if (!locked && seed == null) onRoll()
              else onLock(!locked)
            }}
            className={cn(
              'flex size-9 items-center justify-center rounded-xl border transition touch:size-10',
              locked ? 'border-accent/40 bg-accent/10 text-accent' : 'border-white/[0.07] bg-white/[0.03] text-white/50 hover:text-white',
            )}
          >
            {locked ? <Lock className="size-4" /> : <LockOpen className="size-4" />}
          </button>
        </Tooltip>
        <Tooltip align="end" content="Roll a new seed">
          <button
            type="button"
            aria-label="Roll random seed"
            onClick={onRoll}
            className="flex size-9 items-center justify-center rounded-xl border border-white/[0.07] bg-white/[0.03] text-white/50 transition hover:rotate-12 hover:text-white active:scale-95 touch:size-10"
          >
            <Dices className="size-4" />
          </button>
        </Tooltip>
      </div>
    </div>
  )
}

type ShotsMode = 'auto' | 'writer' | 'fixed'

export function ShotsControl({ value, onChange, showWriter = true }: { value: Shots; onChange: (v: Shots) => void; showWriter?: boolean }) {
  const mode: ShotsMode = value === 'auto' || value === 'writer' ? value : 'fixed'
  const lastFixed = useRef(typeof value === 'number' ? value : 3)
  if (typeof value === 'number') lastFixed.current = value
  const count = typeof value === 'number' ? value : lastFixed.current
  const hint =
    mode === 'auto' ? 'Pro pacing from the duration' : mode === 'writer' ? 'The brief writer decides freely' : `Exactly ${count} shot${count > 1 ? 's' : ''}`
  const options: Array<{ value: ShotsMode; label: string; title: string }> = [
    { value: 'auto', label: 'Auto (multi-shot)', title: 'Professional multi-shot count chosen from the duration' },
    ...(showWriter || mode === 'writer' ? [{ value: 'writer' as const, label: 'Writer decides', title: 'Let the brief writer pick the shot count' }] : []),
    { value: 'fixed', label: 'Fixed', title: 'Choose an exact number of shots (1–10)' },
  ]
  return (
    <div>
      <Label hint={hint}>Shots</Label>
      <Segmented<ShotsMode>
        ariaLabel="Shots"
        size="sm"
        value={mode}
        onChange={(m) => onChange(m === 'fixed' ? lastFixed.current : m)}
        options={options}
      />
      {mode === 'fixed' && (
        <div className="animate-fade-in mt-2 flex h-9 items-center rounded-xl border border-white/[0.07] bg-white/[0.03] p-1 touch:h-11">
          <button
            type="button"
            onClick={() => onChange(Math.max(1, count - 1))}
            disabled={count <= 1}
            aria-label="Fewer shots"
            className="flex size-7 items-center justify-center rounded-lg text-white/60 transition hover:bg-white/[0.07] hover:text-white disabled:opacity-30 touch:size-9"
          >
            <Minus className="size-3.5" />
          </button>
          <div className="flex-1 text-center text-[13px] font-medium tabular-nums" aria-live="polite">
            {count} shot{count > 1 ? 's' : ''}
          </div>
          <button
            type="button"
            onClick={() => onChange(Math.min(10, count + 1))}
            disabled={count >= 10}
            aria-label="More shots"
            className="flex size-7 items-center justify-center rounded-lg text-white/60 transition hover:bg-white/[0.07] hover:text-white disabled:opacity-30 touch:size-9"
          >
            <Plus className="size-3.5" />
          </button>
        </div>
      )}
    </div>
  )
}
