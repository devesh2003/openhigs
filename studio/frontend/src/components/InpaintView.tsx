import { useCallback, useEffect, useRef, useState } from 'react'
import { Brush, Eraser, Film, ImagePlus, Layers, Loader2, Pause, Play, RotateCcw, Sparkles, X } from 'lucide-react'
import { inpaintApi, lookupUpload, type Asset, type Config, type Job, type QualityId, type Resolution } from '../api'
import type { PickAssets } from '../cine/LibraryPanel'
import type { ClientJob } from '../hooks/useJobs'
import { cn, formatSeconds, sanitizeName } from '../lib/utils'
import { LoraPicker } from './Composer'
import { Gallery } from './Gallery'
import type { JobHandlers } from './JobCard'
import { Label, Segmented, Switch } from './ui'

const MIN_S = 2
const MAX_S = 15
const PAINT = 'rgb(200 255 60)'

interface Ref {
  asset: Asset
  name: string
}

interface Props extends JobHandlers {
  config: Config
  jobs: ClientJob[]
  versions: Record<string, Resolution>
  loading: boolean
  loadError: string | null
  onPickAssets: PickAssets
  notify: (message: string, tone?: 'info' | 'success' | 'error') => void
  ingest: (job: Job) => void
  /** A finished inpaint whose settings should be loaded (Reuse settings). */
  reuse: { job: Job; nonce: number } | null
}

/** Paint-over-a-frame mask editor on top of the source clip; strokes are kept at the video's own size. */
function MaskCanvas({
  video,
  brush,
  erase,
  hidden,
  canvasRef,
  onChange,
}: {
  video: HTMLVideoElement | null
  brush: number
  erase: boolean
  hidden: boolean
  canvasRef: React.RefObject<HTMLCanvasElement>
  onChange: (painted: boolean) => void
}) {
  const drawing = useRef(false)
  const last = useRef<{ x: number; y: number } | null>(null)

  const point = (e: React.PointerEvent<HTMLCanvasElement>) => {
    const c = e.currentTarget
    const r = c.getBoundingClientRect()
    return { x: ((e.clientX - r.left) / r.width) * c.width, y: ((e.clientY - r.top) / r.height) * c.height, scale: c.width / r.width }
  }
  const stroke = (e: React.PointerEvent<HTMLCanvasElement>) => {
    const ctx = e.currentTarget.getContext('2d')
    if (!ctx) return
    const p = point(e)
    ctx.globalCompositeOperation = erase ? 'destination-out' : 'source-over'
    ctx.strokeStyle = PAINT
    ctx.fillStyle = PAINT
    ctx.lineCap = 'round'
    ctx.lineJoin = 'round'
    ctx.lineWidth = brush * p.scale
    ctx.beginPath()
    if (last.current) {
      ctx.moveTo(last.current.x, last.current.y)
      ctx.lineTo(p.x, p.y)
      ctx.stroke()
    } else {
      ctx.arc(p.x, p.y, (brush * p.scale) / 2, 0, Math.PI * 2)
      ctx.fill()
    }
    last.current = p
  }
  const painted = () => {
    const c = canvasRef.current
    const ctx = c?.getContext('2d')
    if (!c || !ctx) return false
    const data = ctx.getImageData(0, 0, c.width, c.height).data
    for (let i = 3; i < data.length; i += 64) if (data[i] > 0) return true
    return false
  }
  return (
    <canvas
      ref={canvasRef}
      width={video?.videoWidth || 1280}
      height={video?.videoHeight || 720}
      aria-label="Paint the area to replace"
      className={cn('absolute inset-0 size-full cursor-crosshair touch-none opacity-55', hidden && 'pointer-events-none opacity-0')}
      onPointerDown={(e) => {
        e.currentTarget.setPointerCapture(e.pointerId)
        drawing.current = true
        last.current = null
        stroke(e)
      }}
      onPointerMove={(e) => drawing.current && stroke(e)}
      onPointerUp={() => {
        drawing.current = false
        last.current = null
        onChange(painted())
      }}
      onPointerCancel={() => {
        drawing.current = false
        last.current = null
      }}
    />
  )
}

export function InpaintView({ config, jobs, versions, loading, loadError, onPickAssets, notify, ingest, reuse, ...handlers }: Props) {
  const [source, setSource] = useState<Asset | null>(null)
  const [range, setRange] = useState<[number, number]>([0, 5])
  const [prompt, setPrompt] = useState('')
  const [refs, setRefs] = useState<Ref[]>([])
  const [quality, setQuality] = useState<QualityId>('standard')
  const [strength, setStrength] = useState(1)
  const [keepOutside, setKeepOutside] = useState(true)
  const [keepAudio, setKeepAudio] = useState(true)
  const [followMotion, setFollowMotion] = useState(true)
  const [lora, setLora] = useState<string | null>(null)
  const [loraStrength, setLoraStrength] = useState(1)
  const [brush, setBrush] = useState(48)
  const [erase, setErase] = useState(false)
  const [painted, setPainted] = useState(false)
  const [ghost, setGhost] = useState(true)
  const [ready, setReady] = useState(false)
  const [playing, setPlaying] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const videoRef = useRef<HTMLVideoElement>(null)
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const duration = source?.duration_s ?? 0

  const clearMask = useCallback(() => {
    const c = canvasRef.current
    c?.getContext('2d')?.clearRect(0, 0, c.width, c.height)
    setPainted(false)
  }, [])

  const pickSource = () =>
    onPickAssets({
      title: 'Video to inpaint',
      kinds: ['video'],
      multiple: false,
      confirmLabel: 'Use video',
      onPick: (picked) => {
        const v = picked[0]
        if (!v) return
        setSource(v)
        setReady(false)
        clearMask()
        setRange([0, Math.min(v.duration_s ?? MAX_S, 8)])
      },
    })

  const pickRefs = () =>
    onPickAssets({
      title: 'Who or what goes into the painted area',
      kinds: ['image'],
      multiple: true,
      exclude: refs.map((r) => r.asset.id),
      confirmLabel: 'Add',
      onPick: (picked) =>
        setRefs((cur) => {
          const taken = new Set(cur.map((r) => r.name))
          const next = [...cur]
          for (const a of picked) {
            let name = sanitizeName(a.name || a.filename.replace(/\.\w+$/, '')) || `picture${next.length + 1}`
            for (let i = 2; taken.has(name); i++) name = `${name.replace(/-\d+$/, '')}-${i}`
            taken.add(name)
            next.push({ asset: a, name })
          }
          return next.slice(0, 9)
        }),
    })

  // Reuse settings from a finished inpaint
  useEffect(() => {
    if (!reuse) return
    const p = reuse.job.params
    const src = p.source ? (lookupUpload(p.source.upload_id) as Asset | null) : null
    if (src) setSource(src)
    if (p.source) setRange([p.source.start_s, p.source.end_s])
    setPrompt(p.prompt ?? '')
    setQuality(p.quality ?? 'standard')
    setStrength(p.strength ?? 1)
    setKeepOutside(p.keep_outside ?? true)
    setKeepAudio(p.keep_audio ?? true)
    setFollowMotion(p.follow_motion ?? true)
    setRefs(
      (p.references ?? [])
        .map((r) => ({ asset: lookupUpload(r.upload_id) as Asset | null, name: r.name }))
        .filter((r): r is Ref => !!r.asset),
    )
    clearMask()
    notify(src ? 'Settings loaded. Paint the area again to inpaint.' : 'Settings loaded; pick the source video again.', 'success')
  }, [reuse, clearMask, notify])

  // Paint on the first frame of the selection
  useEffect(() => {
    const v = videoRef.current
    if (v && ready && !playing) v.currentTime = range[0]
  }, [range, ready, playing])

  const togglePlay = () => {
    const v = videoRef.current
    if (!v) return
    if (playing) {
      v.pause()
      setPlaying(false)
      return
    }
    v.currentTime = range[0]
    void v.play()
    setPlaying(true)
  }

  const len = range[1] - range[0]
  const problems = [
    !source && 'Pick a video.',
    source && (len < MIN_S - 1e-6 || len > MAX_S + 0.05) && `Select ${MIN_S}-${MAX_S} s (now ${formatSeconds(len, 1)} s).`,
    source && !painted && 'Paint over the area to replace.',
    !prompt.trim() && 'Describe what should appear there.',
  ].filter(Boolean) as string[]

  const submit = async () => {
    if (problems.length || !source || !canvasRef.current) return
    setSubmitting(true)
    try {
      const created = await inpaintApi.create({
        video: source.id,
        start_s: range[0],
        end_s: range[1],
        mask: canvasRef.current.toDataURL('image/png'),
        prompt: prompt.replace(/@([\w-]+)/g, (m, n) => (refs.some((r) => r.name === n) ? m : n)),
        references: refs.map((r) => ({ upload_id: r.asset.id, name: r.name })),
        quality,
        strength,
        keep_outside: keepOutside,
        keep_audio: keepAudio,
        follow_motion: followMotion,
        lora,
        lora_strength: loraStrength,
      })
      created.forEach(ingest)
      notify('Inpaint queued', 'success')
    } catch (e) {
      notify(e instanceof Error ? e.message : 'Could not start the inpaint', 'error')
    } finally {
      setSubmitting(false)
    }
  }

  const btnBase =
    'inline-flex h-8 items-center gap-1.5 rounded-lg border px-2.5 text-[12px] font-medium transition hover:bg-white/10 touch:h-10'
  const btn = `${btnBase} border-white/10 bg-white/[0.05] text-white/80 hover:border-white/20 hover:text-white`
  const btnOn = `${btnBase} border-accent/50 bg-accent/10 text-accent`

  return (
    <div className="flex flex-1 flex-col lg:min-h-0 lg:flex-row">
      <aside className="scroll-thin w-full shrink-0 border-b border-white/[0.06] bg-panel lg:w-[460px] lg:overflow-y-auto lg:border-r lg:border-b-0" aria-label="Inpaint">
        <form
          className="space-y-5 p-4 sm:p-5"
          onSubmit={(e) => {
            e.preventDefault()
            void submit()
          }}
        >
          <section>
            <Label hint={source ? `${formatSeconds(duration, 1)} s · ${source.width}×${source.height}` : undefined}>Video</Label>
            {!source ? (
              <button type="button" onClick={pickSource} className="flex w-full flex-col items-center justify-center gap-2 rounded-2xl border border-dashed border-white/[0.12] bg-white/[0.015] px-4 py-8 text-[12.5px] text-white/55 transition hover:border-white/25 hover:text-white">
                <Film className="size-5" />
                Choose the video to change
              </button>
            ) : (
              <div className="space-y-2">
                <div className="relative overflow-hidden rounded-xl border border-white/[0.08] bg-black">
                  <video
                    ref={videoRef}
                    src={source.url}
                    muted
                    playsInline
                    preload="auto"
                    className="block w-full"
                    onLoadedMetadata={() => setReady(true)}
                    onTimeUpdate={(e) => {
                      if (playing && e.currentTarget.currentTime >= range[1]) {
                        e.currentTarget.pause()
                        setPlaying(false)
                      }
                    }}
                  />
                  {ready && ghost && !playing && (
                    <img
                      src={`/api/inpaint/trail?video=${encodeURIComponent(source.id)}&start=${range[0].toFixed(2)}&end=${range[1].toFixed(2)}`}
                      alt=""
                      className="pointer-events-none absolute inset-0 size-full object-cover"
                    />
                  )}
                  {ready && (
                    <MaskCanvas video={videoRef.current} brush={brush} erase={erase} hidden={playing} canvasRef={canvasRef} onChange={setPainted} />
                  )}
                </div>
                <div className="flex flex-wrap items-center gap-1.5">
                  <button type="button" className={!erase ? btnOn : btn} onClick={() => setErase(false)}>
                    <Brush className="size-3.5" /> Paint
                  </button>
                  <button type="button" className={erase ? btnOn : btn} onClick={() => setErase(true)}>
                    <Eraser className="size-3.5" /> Erase
                  </button>
                  <button type="button" className={btn} onClick={clearMask}>
                    <RotateCcw className="size-3.5" /> Clear
                  </button>
                  <button
                    type="button"
                    className={ghost ? btnOn : btn}
                    title="Overlay every frame of the selection so you can paint over the whole movement"
                    onClick={() => setGhost((g) => !g)}
                  >
                    <Layers className="size-3.5" /> Movement
                  </button>
                  <button type="button" className={btn} onClick={togglePlay}>
                    {playing ? <Pause className="size-3.5" /> : <Play className="size-3.5" />} {playing ? 'Pause' : 'Play selection'}
                  </button>
                  <button type="button" className={cn(btn, 'ml-auto')} onClick={pickSource}>
                    Change video
                  </button>
                </div>
                <label className="flex items-center gap-2 text-[11.5px] text-white/45">
                  Brush
                  <input type="range" min={8} max={160} value={brush} onChange={(e) => setBrush(Number(e.target.value))} className="flex-1 accent-[var(--color-accent)]" aria-label="Brush size" />
                </label>
                <p className="text-[11px] leading-snug text-white/35">
                  Paint over everything that should change. The painted area stays fixed for the whole selection, so with
                  Movement on (every frame overlaid) cover the whole path the person or object moves through.
                </p>
              </div>
            )}
          </section>

          {source && (
            <section>
              <Label hint={`${formatSeconds(range[0], 1)}–${formatSeconds(range[1], 1)} s · ${formatSeconds(len, 1)} s`}>Part of the video</Label>
              <div className="space-y-1.5">
                <label className="flex items-center gap-2 text-[11.5px] text-white/45">
                  <span className="w-9">Start</span>
                  <input
                    type="range"
                    min={0}
                    max={Math.max(0, duration - MIN_S)}
                    step={0.05}
                    value={range[0]}
                    aria-label="Selection start"
                    onChange={(e) => {
                      const s = Number(e.target.value)
                      setRange(([, end]) => [s, Math.min(Math.max(end, s + MIN_S), s + MAX_S, duration)])
                    }}
                    className="flex-1 accent-[var(--color-accent)]"
                  />
                </label>
                <label className="flex items-center gap-2 text-[11.5px] text-white/45">
                  <span className="w-9">End</span>
                  <input
                    type="range"
                    min={MIN_S}
                    max={duration}
                    step={0.05}
                    value={range[1]}
                    aria-label="Selection end"
                    onChange={(e) => {
                      const end = Number(e.target.value)
                      setRange(([s]) => [Math.min(s, end - MIN_S) < 0 ? 0 : Math.max(Math.min(s, end - MIN_S), end - MAX_S), end])
                    }}
                    className="flex-1 accent-[var(--color-accent)]"
                  />
                </label>
              </div>
            </section>
          )}

          <section>
            <Label hint={refs.length ? 'Type @name in the prompt' : 'Optional'}>Character or object</Label>
            <div className="flex flex-wrap gap-2">
              {refs.map((r) => (
                <div key={r.asset.id} className="group relative w-20">
                  <img src={r.asset.thumb_url ?? r.asset.url} alt="" className="aspect-square w-20 rounded-lg border border-white/[0.08] object-cover" />
                  <span className="mt-0.5 block truncate text-[11px] text-accent/80">@{r.name}</span>
                  <button
                    type="button"
                    aria-label={`Remove @${r.name}`}
                    onClick={() => setRefs((cur) => cur.filter((x) => x.asset.id !== r.asset.id))}
                    className="absolute top-1 right-1 flex size-5 items-center justify-center rounded-full bg-black/70 text-white/80 hover:bg-white hover:text-black"
                  >
                    <X className="size-3" />
                  </button>
                </div>
              ))}
              <button type="button" onClick={pickRefs} className="flex aspect-square w-20 flex-col items-center justify-center gap-1 rounded-lg border border-dashed border-white/[0.15] text-[10.5px] text-white/45 hover:border-white/30 hover:text-white">
                <ImagePlus className="size-4" /> Add picture
              </button>
            </div>
          </section>

          <section>
            <Label>What appears in the painted area</Label>
            <textarea
              id="inpaint-prompt"
              value={prompt}
              onChange={(e) => setPrompt(e.target.value)}
              rows={4}
              placeholder={refs[0] ? `@${refs[0].name} dances in the kitchen, same moves as the person she replaces` : 'A golden retriever sits on the sofa, wagging its tail'}
              className="w-full resize-y rounded-xl border border-white/[0.08] bg-white/[0.03] px-3 py-2.5 text-[13px] leading-relaxed text-white/85 outline-none placeholder:text-white/25 focus:border-accent/50"
            />
            <p className="mt-1 text-[11px] text-white/35">Describe the whole shot as it should look; the area outside the paint is kept.</p>
          </section>

          <section className="space-y-3">
            <div>
              <Label>Quality</Label>
              <Segmented<QualityId>
                ariaLabel="Quality"
                value={quality}
                onChange={setQuality}
                options={config.qualities.map((q) => ({ value: q.id as QualityId, label: q.label }))}
              />
            </div>
            <div>
              <Label hint={strength.toFixed(2)}>Hold to the source</Label>
              <input type="range" min={0.3} max={1.5} step={0.05} value={strength} onChange={(e) => setStrength(Number(e.target.value))} className="w-full accent-[var(--color-accent)]" aria-label="Control strength" />
            </div>
            <div className="flex items-center justify-between gap-3 text-[12.5px] text-white/70">
              <span>
                Follow the original movement
                <span className="block text-[11px] text-white/35">The new subject moves like the one it replaces</span>
              </span>
              <Switch checked={followMotion} onChange={setFollowMotion} label="Follow the original movement" />
            </div>
            <div className="flex items-center justify-between text-[12.5px] text-white/70">
              Keep everything outside the paint exactly
              <Switch checked={keepOutside} onChange={setKeepOutside} label="Keep everything outside the paint exactly" />
            </div>
            <div className="flex items-center justify-between text-[12.5px] text-white/70">
              Keep the original sound
              <Switch checked={keepAudio} onChange={setKeepAudio} label="Keep the original sound" />
            </div>
            {(config.loras?.length ?? 0) > 0 && (
              <LoraPicker
                loras={config.loras ?? []}
                range={(config.lora_strength_range as [number, number]) ?? [0, 2]}
                value={lora}
                strength={loraStrength}
                onChange={setLora}
                onStrength={setLoraStrength}
              />
            )}
          </section>

          <div className="space-y-1.5">
            <button
              type="submit"
              disabled={!!problems.length || submitting}
              className="flex h-12 w-full items-center justify-center gap-2 rounded-2xl bg-accent text-[14px] font-semibold text-black transition hover:brightness-110 disabled:cursor-not-allowed disabled:bg-white/[0.06] disabled:text-white/30"
            >
              {submitting ? <Loader2 className="size-4 animate-spin" /> : <Sparkles className="size-4" />} Inpaint
            </button>
            {problems[0] && <p className="text-center text-[11.5px] text-white/35">{problems[0]}</p>}
          </div>
        </form>
      </aside>

      <main className="scroll-thin min-w-0 flex-1 px-4 pt-5 pb-10 sm:px-6 lg:overflow-y-auto" aria-label="Inpaints">
        {jobs.length > 0 && (
          <div className="mb-5 flex items-baseline gap-3">
            <h1 className="text-[15px] font-semibold tracking-tight text-white/90">Inpaints</h1>
            <span className="text-[12px] text-white/35 tabular-nums">{jobs.length} total</span>
          </div>
        )}
        {jobs.length || loading ? (
          <Gallery jobs={jobs} config={config} versions={versions} loading={loading} loadError={loadError} onExample={() => undefined} {...handlers} />
        ) : (
          <div className="mx-auto mt-16 max-w-md text-center text-[13px] leading-relaxed text-white/45">
            <Brush className="mx-auto mb-3 size-6 text-white/30" />
            Choose a video, paint over the person or thing to replace, add a picture of who should be there and describe the shot.
            The painted area is regenerated; everything else stays as it was.
          </div>
        )}
      </main>
    </div>
  )
}
