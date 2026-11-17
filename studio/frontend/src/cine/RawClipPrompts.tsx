import { useState } from 'react'
import { Check, Copy, Terminal } from 'lucide-react'
import { cn } from '../lib/utils'
import { sec, selectedTakeOf, STATUS_TONE } from './lib'
import type { Clip, Scene } from './types'
import { Badge, Seg } from './ui'

function wordCount(text: string): number {
  const trimmed = text.trim()
  return trimmed ? trimmed.split(/\s+/).length : 0
}

function CopyRawButton({ text }: { text: string }) {
  const [copied, setCopied] = useState(false)
  return (
    <button
      type="button"
      disabled={!text}
      onClick={() => {
        if (!text || !navigator.clipboard) return
        void navigator.clipboard.writeText(text).then(() => {
          setCopied(true)
          setTimeout(() => setCopied(false), 1500)
        })
      }}
      className="inline-flex h-6 items-center gap-1 rounded-md border border-white/[0.08] bg-white/[0.04] px-2 text-[10.5px] font-medium text-white/65 transition hover:border-white/20 hover:text-white disabled:opacity-35 max-lg:h-8 max-lg:px-2.5 max-lg:text-[12px]"
      title="Copy exact raw prompt passed to ComfyUI"
    >
      {copied ? <Check className="size-3 text-emerald-300" /> : <Copy className="size-3" />}
      {copied ? 'Copied' : 'Copy'}
    </button>
  )
}

export function ClipRawPromptCard({
  clip,
  index,
  compact = false,
  onSelectClip,
}: {
  clip: Clip
  index: number
  compact?: boolean
  onSelectClip?: (id: string) => void
}) {
  const selectedTake = selectedTakeOf(clip)
  const takesWithBrief = clip.takes.filter((t) => Boolean(t.brief))
  const [source, setSource] = useState<string>('compiled')

  const activeTake =
    source === 'compiled' ? null : (takesWithBrief.find((t) => t.id === source) ?? null)
  const rawText = (activeTake ? (activeTake.brief ?? '') : clip.brief) || ''
  const selectedMatchesCompiled =
    selectedTake?.brief != null && selectedTake.brief.trim() === (clip.brief || '').trim()

  return (
    <div className="rounded-lg border border-white/[0.08] bg-black/35 p-2.5 space-y-2">
      <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
        <button
          type="button"
          onClick={() => onSelectClip?.(clip.id)}
          className={cn(
            'rounded px-1.5 py-0.5 font-mono text-[11px] font-semibold tabular-nums transition',
            onSelectClip
              ? 'bg-accent/15 text-accent hover:bg-accent/25 cursor-pointer'
              : 'bg-white/[0.08] text-white/85 cursor-default',
          )}
          title={onSelectClip ? `Focus clip c${index + 1}` : undefined}
        >
          c{index + 1}
        </button>
        <span className="text-white/65 tabular-nums">
          {sec(clip.startS, 2)}–{sec(clip.endS, 2)} s
        </span>
        <span className="text-white/35">·</span>
        <span className="font-mono text-[10.5px] text-white/55">
          {clip.mode} · {clip.width}×{clip.height} · {clip.renderFrames}f · {clip.steps} steps
          {clip.turbo ? ' · HyperFlow' : ''}
        </span>
        <Badge className={STATUS_TONE[clip.status]}>{clip.status}</Badge>
        {clip.briefCustom && (
          <Badge className="border-violet-400/30 bg-violet-400/10 text-violet-200">custom</Badge>
        )}
        {clip.stale && (
          <Badge className="border-amber-400/30 bg-amber-400/10 text-amber-200">stale</Badge>
        )}
        {selectedTake && (
          <span
            className={cn(
              'text-[10.5px] tabular-nums',
              selectedMatchesCompiled ? 'text-emerald-300/75' : 'text-amber-200/80',
            )}
          >
            {selectedMatchesCompiled
              ? `matches Take #${selectedTake.take}`
              : `compiled differs from Take #${selectedTake.take}`}
          </span>
        )}
        <span className="ml-auto flex items-center gap-1.5">
          <span className="text-[10.5px] text-white/35 tabular-nums">
            {wordCount(rawText)} w · {rawText.length} ch
          </span>
          <CopyRawButton text={rawText} />
        </span>
      </div>

      {takesWithBrief.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="text-[10.5px] text-white/35">Prompt version:</span>
          <button
            type="button"
            onClick={() => setSource('compiled')}
            className={cn(
              'h-6 rounded-md border px-2 text-[10.5px] font-medium transition max-lg:h-8 max-lg:text-[12px]',
              source === 'compiled'
                ? 'border-accent/45 bg-accent/10 text-accent'
                : 'border-white/[0.07] bg-white/[0.02] text-white/50 hover:text-white/85',
            )}
          >
            Compiled (next render)
          </button>
          {takesWithBrief.map((t) => (
            <button
              key={t.id}
              type="button"
              onClick={() => setSource(t.id)}
              className={cn(
                'h-6 rounded-md border px-2 text-[10.5px] font-medium tabular-nums transition max-lg:h-8 max-lg:text-[12px]',
                source === t.id
                  ? 'border-accent/45 bg-accent/10 text-accent'
                  : 'border-white/[0.07] bg-white/[0.02] text-white/50 hover:text-white/85',
              )}
              title={`Exact raw prompt sent when Take #${t.take} rendered (seed ${t.seed ?? '—'})`}
            >
              Take #{t.take}
              {t.id === clip.selectedTake ? ' (selected)' : ''}
            </button>
          ))}
        </div>
      )}

      {(clip.refs.length > 0 || clip.guides.length > 0 || (clip.loras?.length ?? 0) > 0) && (
        <div className="flex flex-wrap items-center gap-1 text-[10.5px]">
          <span className="text-white/35 mr-0.5">Wired inputs:</span>
          {clip.refs.map((r) => (
            <span
              key={`${r.upload_id}-${r.label}`}
              className="inline-flex items-center gap-1 rounded border border-white/[0.07] bg-white/[0.03] px-1.5 py-0.5 font-mono text-[10px] text-white/65"
            >
              <span className="text-accent/85">{r.label}</span>
              {r.subject ? `@${r.subject}` : r.name}
              <span className="text-white/40">
                ({r.role}
                {r.motionMode ? `:${r.motionMode}` : ''}
                {r.duration_s != null ? ` · ${r.duration_s.toFixed(2)}s` : ''}
                {r.source_slice
                  ? ` [${r.source_slice[0].toFixed(2)}–${r.source_slice[1].toFixed(2)}s]`
                  : r.trim
                    ? ` [${r.trim[0].toFixed(2)}–${r.trim[1].toFixed(2)}s]`
                    : ''})
              </span>
            </span>
          ))}
          {clip.guides.map((g, gi) => (
            <span
              key={gi}
              className="inline-flex items-center gap-1 rounded border border-sky-400/20 bg-sky-400/[0.06] px-1.5 py-0.5 font-mono text-[10px] text-sky-200/80"
            >
              guide:{g.kind} {g.frames}f
            </span>
          ))}
          {(clip.loras ?? []).map((lo, li) => (
            <span
              key={li}
              className="inline-flex items-center gap-1 rounded border border-violet-400/20 bg-violet-400/[0.06] px-1.5 py-0.5 font-mono text-[10px] text-violet-200/80"
            >
              lora:{lo.name} ({lo.strength})
            </span>
          ))}
        </div>
      )}

      {rawText ? (
        <pre
          className={cn(
            'scroll-thin overflow-auto rounded-md border border-white/[0.05] bg-black/55 p-2.5 font-mono text-[11px] leading-relaxed whitespace-pre-wrap text-white/80 select-text',
            compact ? 'max-h-[280px]' : 'max-h-[360px]',
          )}
        >
          {rawText}
        </pre>
      ) : (
        <p className="text-[11px] text-white/35">No compiled raw prompt on this clip yet.</p>
      )}
    </div>
  )
}

export function SceneRawPromptsPanel({
  scene,
  onSelectClip,
  defaultOpen = false,
}: {
  scene: Scene
  onSelectClip?: (id: string) => void
  defaultOpen?: boolean
}) {
  const [open, setOpen] = useState(defaultOpen)
  const [filter, setFilter] = useState<string>('all')

  if (scene.clips.length === 0) return null

  const activeFilter =
    filter === 'all' || scene.clips.some((c) => c.id === filter) ? filter : 'all'
  const visible =
    activeFilter === 'all'
      ? scene.clips.map((clip, idx) => ({ clip, idx }))
      : scene.clips
          .map((clip, idx) => ({ clip, idx }))
          .filter(({ clip }) => clip.id === activeFilter)

  return (
    <div className="mt-2.5 rounded-lg border border-white/[0.08] bg-white/[0.02] px-2.5 py-1.5 text-[11.5px] text-white/65">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen((o) => !o)}
        className="flex w-full cursor-pointer flex-wrap items-center gap-x-2 gap-y-0.5 text-left touch:min-h-9"
      >
        <Terminal className="size-3.5 shrink-0 text-accent/80" />
        <span className="font-medium text-white/85">Raw model prompts</span>
        <span className="text-white/45 tabular-nums">
          {scene.clips.length} clip{scene.clips.length === 1 ? '' : 's'} · exact text &amp; slots sent to MiniMax H3
        </span>
        <span className="ml-auto text-[11px] text-accent/80 hover:text-accent">
          {open ? 'Hide' : 'Show per clip'}
        </span>
      </button>

      {open && (
        <div className="mt-2.5 space-y-2.5 border-t border-white/[0.06] pt-2.5">
          {scene.clips.length > 1 && (
            <div className="flex flex-wrap items-center gap-1">
              <button
                type="button"
                onClick={() => setFilter('all')}
                className={cn(
                  'h-6 rounded-md border px-2 text-[11px] font-medium transition max-lg:h-8 max-lg:text-[12px]',
                  activeFilter === 'all'
                    ? 'border-accent/50 bg-accent/10 text-accent'
                    : 'border-white/[0.08] bg-white/[0.02] text-white/55 hover:text-white',
                )}
              >
                All ({scene.clips.length})
              </button>
              {scene.clips.map((c, i) => (
                <button
                  key={c.id}
                  type="button"
                  onClick={() => setFilter(c.id)}
                  className={cn(
                    'h-6 rounded-md border px-2 font-mono text-[11px] tabular-nums transition max-lg:h-8 max-lg:text-[12px]',
                    activeFilter === c.id
                      ? 'border-accent/50 bg-accent/10 text-accent'
                      : 'border-white/[0.08] bg-white/[0.02] text-white/55 hover:text-white',
                  )}
                >
                  c{i + 1} · {sec(c.startS, 0)}–{sec(c.endS, 0)}s
                </button>
              ))}
            </div>
          )}

          <div className="space-y-2">
            {visible.map(({ clip, idx }) => (
              <ClipRawPromptCard
                key={clip.id}
                clip={clip}
                index={idx}
                onSelectClip={onSelectClip}
              />
            ))}
          </div>
        </div>
      )}
    </div>
  )
}

export function InspectorRawPromptsSwitch({
  mode,
  onMode,
  count,
}: {
  mode: 'clip' | 'scene'
  onMode: (m: 'clip' | 'scene') => void
  count: number
}) {
  if (count <= 0) return null
  return (
    <Seg<'clip' | 'scene'>
      ariaLabel="Raw prompt scope"
      value={mode}
      onChange={onMode}
      options={[
        { value: 'clip', label: 'Selected clip' },
        { value: 'scene', label: `All scene clips (${count})` },
      ]}
    />
  )
}
