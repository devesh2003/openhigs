import { AlertTriangle, Clock, Film, Link2 } from 'lucide-react'
import { cn } from '../lib/utils'
import { clipSeconds, sec, selectedTakeOf, STATUS_TONE } from './lib'
import type { Clip, Scene } from './types'
import { Badge, EmptyState, SectionTitle, Thumb } from './ui'

function ClipCard({ clip, n, fps, active, onSelect }: { clip: Clip; n: number; fps: number; active: boolean; onSelect: () => void }) {
  const take = selectedTakeOf(clip)
  const thumb = take?.thumb_url ?? clip.takes.find((t) => t.thumb_url)?.thumb_url ?? null
  const live = clip.takes.find((t) => t.status === 'running')
  const warns = clip.warnings.length + clip.findings.length
  return (
    <button
      type="button"
      onClick={onSelect}
      aria-pressed={active}
      className={cn(
        'group/clip relative flex w-[168px] shrink-0 snap-start flex-col overflow-hidden rounded-lg border bg-white/[0.02] text-left transition max-lg:rounded-xl',
        active ? 'border-accent/55 shadow-[0_0_0_1px_rgb(198_255_61/0.25)]' : 'border-white/[0.07] hover:border-white/20',
      )}
    >
      <div className="relative aspect-video w-full">
        {thumb ? (
          <Thumb src={thumb} className="size-full" />
        ) : (
          <div className="flex size-full items-center justify-center bg-white/[0.03] text-white/20">
            <Film className="size-5" />
          </div>
        )}
        <span className="absolute top-1 left-1 rounded bg-black/65 px-1 text-[10.5px] font-semibold text-white/90 tabular-nums backdrop-blur">c{n}</span>
        {clip.kind !== 'scene' && (
          <span className="absolute top-1 left-8 flex items-center gap-0.5 rounded bg-violet-500/70 px-1 text-[10px] font-medium text-white backdrop-blur">
            <Link2 className="size-2.5" />
            {clip.kind}
          </span>
        )}
        {clip.stale && (
          <span className="absolute top-1 right-1 rounded bg-amber-400/85 px-1 text-[10px] font-semibold text-black" title="Takes were rendered from an older brief or predecessor">
            stale
          </span>
        )}
        {live && (
          <div className="absolute inset-x-0 bottom-0 h-0.5 bg-white/10">
            <div className="h-full bg-accent transition-[width] duration-500" style={{ width: `${Math.round(live.progress * 100)}%` }} />
          </div>
        )}
      </div>
      <div className="space-y-1 px-2 py-1.5">
        <div className="flex items-center gap-1.5 text-[12px] tabular-nums">
          <span className="font-medium text-white/85">{sec(clipSeconds(clip))} s</span>
          <span className="text-white/35">{clip.renderFrames} f · {sec(clip.renderFrames / fps)} s</span>
        </div>
        <div className="flex items-center gap-1">
          <Badge className={STATUS_TONE[clip.status]}>{clip.status === 'waiting' ? 'waiting' : clip.status}</Badge>
          {warns > 0 && (
            <Badge className="border-amber-400/25 bg-amber-400/10 text-amber-200" title={[...clip.warnings, ...clip.findings].join('\n')}>
              <AlertTriangle className="size-2.5" />
              {warns}
            </Badge>
          )}
          {clip.takes.length > 0 && <span className="ml-auto text-[10.5px] text-white/35 tabular-nums max-lg:whitespace-nowrap">{clip.takes.length} take{clip.takes.length === 1 ? '' : 's'}</span>}
          {clip.startsInShot && (
            <span title="Starts inside a shot (in-shot seam)" className="text-white/35">
              <Clock className="size-3" />
            </span>
          )}
        </div>
      </div>
    </button>
  )
}

export function ClipStrip({
  scene,
  fps,
  clipId,
  onSelect,
}: {
  scene: Scene
  fps: number
  clipId: string | null
  onSelect: (id: string) => void
}) {
  return (
    <section>
      <SectionTitle>
        Clips {scene.clips.length > 0 && <span className="ml-1 text-white/25 tabular-nums">{scene.clips.length}</span>}
      </SectionTitle>
      {scene.clips.length === 0 ? (
        <EmptyState
          icon={<Film className="size-4" />}
          title={scene.shots.length ? 'Not compiled yet' : 'No clips yet'}
          body={scene.shots.length ? 'Press “Compile” to split the shots into H3 clips and write their briefs.' : 'Plan shots, then compile them into clips.'}
          className="py-6"
        />
      ) : (
        <div className="scroll-thin flex gap-2 overflow-x-auto pb-1.5 max-lg:-mx-3 max-lg:snap-x max-lg:snap-mandatory max-lg:scroll-px-3 max-lg:px-3 sm:max-lg:-mx-4 sm:max-lg:scroll-px-4 sm:max-lg:px-4">
          {scene.clips.map((c, i) => (
            <ClipCard key={c.id} clip={c} n={i + 1} fps={fps} active={c.id === clipId} onSelect={() => onSelect(c.id)} />
          ))}
        </div>
      )}
    </section>
  )
}
