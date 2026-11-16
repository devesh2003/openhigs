import { useState } from 'react'
import { Film, Loader2 } from 'lucide-react'
import { playableVersions } from '../lib/jobs'
import { resLabel } from '../lib/utils'
import { playableTake, selectedTakeOf } from './lib'
import type { Clip, CutResolution, Scene } from './types'
import { Seg } from './ui'

export type PreviewMode = 'take' | 'cut'

const CUT_ORDER: CutResolution[] = ['2k', '1080p', 'draft']

/** Highest-resolution finished cut, else any cut that exists. */
export function latestCut(scene: Scene) {
  const cuts = CUT_ORDER.map((r) => scene.cuts[r]).filter((c): c is NonNullable<typeof c> => !!c)
  return cuts.filter((c) => c.status === 'done' && c.url).sort((a, b) => b.made_at - a.made_at)[0] ?? cuts[0] ?? null
}

export function Preview({
  scene,
  clip,
  mode,
  onMode,
  cutRes,
  onCutRes,
}: {
  scene: Scene
  clip: Clip | null
  mode: PreviewMode
  onMode: (m: PreviewMode) => void
  cutRes: CutResolution | null
  onCutRes: (r: CutResolution) => void
}) {
  const [takeRes, setTakeRes] = useState<string | undefined>()
  const available = CUT_ORDER.filter((r) => scene.cuts[r])
  const cut = mode === 'cut' ? ((cutRes && scene.cuts[cutRes]) || latestCut(scene)) : null
  const take = selectedTakeOf(clip)
  const version = mode === 'take' ? playableTake(take, takeRes) : null
  const versions = mode === 'take' && take ? playableVersions(take) : []
  const src = mode === 'cut' ? (cut?.status === 'done' ? cut.url : null) : (version?.url ?? null)
  const poster = mode === 'cut' ? cut?.thumb_url : take?.thumb_url

  let empty: string
  if (mode === 'cut') {
    if (!cut) empty = 'No scene cut yet. Render the clips, then Stitch.'
    else if (cut.status === 'running') empty = `Stitching the ${cut.resolution} cut…`
    else empty = cut.error ?? 'The cut failed.'
  } else if (!clip) empty = 'Select a clip to preview its take.'
  else if (!take) empty = clip.takes.length ? 'Pick a take below.' : 'No takes yet. Render the scene or this clip.'
  else if (take.status === 'queued' || take.status === 'running') empty = `Take ${take.take} is ${take.stage ?? take.status}… ${Math.round(take.progress * 100)}%`
  else empty = take.error ?? 'This take has no video.'

  return (
    <section className="overflow-hidden rounded-xl border border-white/[0.07] bg-black">
      <div className="flex items-center gap-2 border-b border-white/[0.06] bg-panel px-2 py-1.5 max-lg:flex-wrap">
        <Seg
          ariaLabel="Preview source"
          className="w-[190px] max-lg:w-full"
          value={mode}
          onChange={onMode}
          options={[
            { value: 'take', label: 'Selected take' },
            { value: 'cut', label: 'Scene cut' },
          ]}
        />
        {mode === 'cut' && available.length > 1 && (
          <Seg
            ariaLabel="Cut resolution"
            className="w-[170px] max-lg:w-full"
            value={cut?.resolution ?? available[0]}
            onChange={onCutRes}
            options={available.map((r) => ({ value: r, label: r === 'draft' ? 'Draft' : resLabel(r) }))}
          />
        )}
        {versions.length > 1 && (
          <Seg
            ariaLabel="Take version"
            className="w-[170px] max-lg:w-full"
            value={version?.resolution ?? versions[0].resolution}
            onChange={setTakeRes}
            options={versions.map((v) => ({ value: v.resolution, label: v.base ? 'Draft' : resLabel(v.resolution) }))}
          />
        )}
        <span className="ml-auto truncate text-[11px] text-white/40 tabular-nums max-lg:ml-0 max-lg:w-full max-lg:px-0.5 max-lg:text-[12px] max-lg:empty:hidden">
          {mode === 'take' && take
            ? `Take ${take.take}${take.seed != null ? ` · seed ${take.seed}` : ''}${version && !version.base ? ` · ${resLabel(version.resolution)}` : ''}`
            : mode === 'cut' && cut?.duration_s
              ? `${cut.resolution} · ${cut.duration_s.toFixed(1)} s · ${cut.seams.length} seams`
              : ''}
        </span>
      </div>
      <div className="relative aspect-video w-full">
        {src ? (
          <video key={src} src={src} poster={poster ?? undefined} controls playsInline preload="metadata" className="size-full bg-black object-contain" />
        ) : (
          <div className="flex size-full flex-col items-center justify-center gap-2 text-center">
            {poster && <img src={poster} alt="" className="absolute inset-0 size-full object-contain opacity-25" />}
            <span className="relative flex size-9 items-center justify-center rounded-full bg-white/[0.06] text-white/45">
              {empty.includes('…') ? <Loader2 className="size-4 animate-spin" /> : <Film className="size-4" />}
            </span>
            <p className="relative max-w-xs px-4 text-[12px] text-white/50">{empty}</p>
          </div>
        )}
      </div>
    </section>
  )
}
