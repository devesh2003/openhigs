import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { AlertTriangle, AudioLines, Info, Loader2, Pause, Play, Repeat, Scissors, X } from 'lucide-react'
import { api, type Upload } from '../api'
import {
  CLIP_MAX_S,
  CLIP_MIN_S,
  cn,
  DURATION_TOLERANCE_S,
  formatClock,
  formatSeconds,
  NAME_MAX,
  nameFromFilename,
  sanitizeName,
} from '../lib/utils'
import { CheckMark, useModal } from './ui'

export interface ClipTarget {
  id: string
  source: Upload
  /** Initial selection, e.g. the current clip range when re-clipping from the original. */
  initial?: { start: number; end: number }
  /** Composer reference to replace with the clip (attach mode). */
  refKey?: string
  /** `attach`: attach the clip as a reference; `asset`: only save it to the library. */
  mode: 'attach' | 'asset'
  /** Opened automatically because the attached media is longer than the clip maximum. */
  auto?: boolean
}

interface Props {
  target: ClipTarget
  /** Seconds used by other references of the same kind (per-type total limit). */
  otherSeconds: number
  /** Clip dialogs still waiting after this one. */
  queued: number
  onCancel: () => void
  onDone: (result: Upload) => void
}

interface Range {
  start: number
  end: number
}

type Hit = 'min' | 'max' | null
type DragKind = 'start' | 'end' | 'range' | 'seek'

const FILMSTRIP_FRAMES = 12
const WAVE_BARS = 140
const MAX_WAVEFORM_BYTES = 40 * 2 ** 20

const snap = (t: number) => Math.round(t * 10) / 10
const round3 = (t: number) => Math.round(t * 1000) / 1000
const clamp = (v: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, v))
const len = (r: Range) => round3(r.end - r.start)

function clampStart(value: number, end: number): { value: number; hit: Hit } {
  let s = Math.max(0, snap(value))
  let hit: Hit = null
  if (end - s < CLIP_MIN_S) {
    s = end - CLIP_MIN_S
    hit = 'min'
  } else if (end - s > CLIP_MAX_S) {
    s = end - CLIP_MAX_S
    hit = 'max'
  }
  return { value: round3(Math.max(0, s)), hit }
}

function clampEnd(value: number, start: number, duration: number): { value: number; hit: Hit } {
  let e = value >= duration - 0.05 ? duration : snap(value)
  let hit: Hit = null
  if (e - start < CLIP_MIN_S) {
    e = start + CLIP_MIN_S
    hit = 'min'
  } else if (e - start > CLIP_MAX_S) {
    e = start + CLIP_MAX_S
    hit = 'max'
  }
  return { value: round3(Math.min(duration, e)), hit }
}

function initialRange(duration: number, initial?: Range): Range {
  if (initial) {
    const start = clamp(round3(initial.start), 0, Math.max(0, duration - CLIP_MIN_S))
    const end = clampEnd(clamp(initial.end, start, duration), start, duration).value
    return { start, end }
  }
  return { start: 0, end: round3(Math.min(duration, CLIP_MAX_S)) }
}

function tickStep(duration: number): number {
  if (duration <= 12) return 1
  if (duration <= 40) return 5
  if (duration <= 120) return 10
  if (duration <= 600) return 60
  return 120
}

/** Evenly spaced poster frames of a video, decoded progressively. */
function useFilmstrip(url: string, duration: number | null, enabled: boolean): string[] {
  const [frames, setFrames] = useState<string[]>([])
  useEffect(() => {
    setFrames([])
    if (!enabled || !url || !duration) return
    let cancelled = false
    const video = document.createElement('video')
    video.muted = true
    video.preload = 'auto'
    video.playsInline = true
    const canvas = document.createElement('canvas')
    const ctx = canvas.getContext('2d')
    const out: string[] = []
    const seekTo = (i: number) => {
      video.currentTime = Math.min(duration - 0.05, ((i + 0.5) * duration) / FILMSTRIP_FRAMES)
    }
    video.onloadeddata = () => {
      if (cancelled || !ctx) return
      const h = 72
      canvas.height = h
      canvas.width = Math.round((h * (video.videoWidth || 16)) / (video.videoHeight || 9))
      seekTo(0)
    }
    video.onseeked = () => {
      if (cancelled || !ctx) return
      try {
        ctx.drawImage(video, 0, 0, canvas.width, canvas.height)
        out.push(canvas.toDataURL('image/jpeg', 0.6))
      } catch {
        cancelled = true
        return
      }
      setFrames([...out])
      if (out.length < FILMSTRIP_FRAMES) seekTo(out.length)
    }
    video.src = url
    return () => {
      cancelled = true
      video.onloadeddata = null
      video.onseeked = null
      video.removeAttribute('src')
      video.load()
    }
  }, [url, duration, enabled])
  return frames
}

/** Peak envelope of an audio file (skipped for very large files). */
function useWaveform(url: string, size: number | null | undefined, enabled: boolean): number[] | null {
  const [peaks, setPeaks] = useState<number[] | null>(null)
  useEffect(() => {
    setPeaks(null)
    if (!enabled || !url || (size ?? 0) > MAX_WAVEFORM_BYTES) return
    const ctrl = new AbortController()
    void (async () => {
      try {
        const buf = await (await fetch(url, { signal: ctrl.signal })).arrayBuffer()
        if (buf.byteLength > MAX_WAVEFORM_BYTES) return
        const audio = await new OfflineAudioContext(1, 1, 44100).decodeAudioData(buf)
        const data = audio.getChannelData(0)
        const block = Math.max(1, Math.floor(data.length / WAVE_BARS))
        const out: number[] = []
        for (let i = 0; i < WAVE_BARS; i++) {
          let peak = 0
          for (let j = i * block, end = Math.min(data.length, j + block); j < end; j += 16) peak = Math.max(peak, Math.abs(data[j]))
          out.push(peak)
        }
        const max = Math.max(...out, 1e-4)
        if (!ctrl.signal.aborted) setPeaks(out.map((p) => p / max))
      } catch {
        /* decoding unsupported or aborted: fall back to the decorative waveform */
      }
    })()
    return () => ctrl.abort()
  }, [url, size, enabled])
  return peaks
}

function pseudoPeaks(seed: string, n: number): number[] {
  let h = 0
  for (const ch of seed) h = (h * 31 + ch.charCodeAt(0)) >>> 0
  return Array.from({ length: n }, (_, i) => {
    h = (h * 1103515245 + 12345 + i) >>> 0
    const env = 0.55 + 0.45 * Math.sin((i / n) * Math.PI * 3 + (h % 7))
    return Math.max(0.12, Math.min(1, env * (0.35 + ((h >>> 8) % 1000) / 1500)))
  })
}

function Bars({ peaks, className }: { peaks: number[]; className?: string }) {
  return (
    <div className={cn('flex size-full items-center gap-px', className)} aria-hidden>
      {peaks.map((p, i) => (
        <span key={i} className="min-w-px flex-1 rounded-full bg-current" style={{ height: `${Math.max(6, Math.round(p * 100))}%` }} />
      ))}
    </div>
  )
}

function Kbd({ children }: { children: React.ReactNode }) {
  return <kbd className="rounded border border-white/10 bg-white/[0.06] px-1 py-px font-sans text-[10px] font-medium text-white/60 touch:hidden">{children}</kbd>
}

export function Clipper({ target, otherSeconds, queued, onCancel, onDone }: Props) {
  const { source, mode, auto } = target
  const isVideo = source.kind === 'video'
  const busyRef = useRef(false)
  const dialogRef = useModal<HTMLDivElement>(() => {
    if (!busyRef.current) onCancel()
  })
  const mediaRef = useRef<HTMLMediaElement | null>(null)
  const trackRef = useRef<HTMLDivElement>(null)
  const dragRef = useRef<{ kind: DragKind; offset: number; x: number; moved: boolean } | null>(null)
  const feedbackTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)

  const [duration, setDuration] = useState<number | null>(source.duration_s && source.duration_s > 0 ? source.duration_s : null)
  const [range, setRange] = useState<Range | null>(() =>
    source.duration_s && source.duration_s > 0 ? initialRange(source.duration_s, target.initial) : null,
  )
  const [time, setTime] = useState(0)
  const [playing, setPlaying] = useState(false)
  const [looping, setLooping] = useState(false)
  const [feedback, setFeedback] = useState<string | null>(null)
  const [saveAsset, setSaveAsset] = useState(true)
  const [name, setName] = useState(() => {
    const base = sanitizeName(source.name ?? '') || nameFromFilename(source.filename) || source.kind
    return `${base.replace(/-clip(-\d+)?$/, '').slice(0, NAME_MAX - 5)}-clip`
  })
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [mediaError, setMediaError] = useState(false)

  busyRef.current = busy
  const rangeRef = useRef(range)
  rangeRef.current = range
  const loopingRef = useRef(looping)
  loopingRef.current = looping

  const filmstrip = useFilmstrip(source.url, duration, isVideo)
  const peaks = useWaveform(source.url, source.size, !isVideo)
  const fallbackPeaks = useMemo(() => pseudoPeaks(source.id, WAVE_BARS), [source.id])
  const tooShort = duration != null && duration < CLIP_MIN_S

  useEffect(() => () => clearTimeout(feedbackTimer.current), [])

  const flash = useCallback((msg: string) => {
    setFeedback(msg)
    clearTimeout(feedbackTimer.current)
    feedbackTimer.current = setTimeout(() => setFeedback(null), 1800)
  }, [])

  const report = useCallback(
    (hit: Hit) => {
      if (hit === 'min') flash(`Clips must be at least ${CLIP_MIN_S} s`)
      else if (hit === 'max') flash(`Clips can be at most ${CLIP_MAX_S} s`)
    },
    [flash],
  )

  useEffect(() => {
    if (!playing) return
    let raf = 0
    const tick = () => {
      const el = mediaRef.current
      if (!el) return
      const r = rangeRef.current
      if (loopingRef.current && r && el.currentTime >= r.end - 0.03) el.currentTime = r.start
      setTime(el.currentTime)
      raf = requestAnimationFrame(tick)
    }
    raf = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(raf)
  }, [playing])

  const seek = useCallback((t: number) => {
    const el = mediaRef.current
    if (el) {
      try {
        el.currentTime = t
      } catch {
        /* not seekable yet */
      }
    }
    setTime(t)
  }, [])

  const togglePlay = useCallback(() => {
    const el = mediaRef.current
    if (!el || mediaError) return
    if (!el.paused) {
      el.pause()
      return
    }
    const r = rangeRef.current
    if (loopingRef.current && r && (el.currentTime < r.start - 0.05 || el.currentTime >= r.end - 0.05)) el.currentTime = r.start
    else if (el.ended || (duration != null && el.currentTime >= duration - 0.05)) el.currentTime = 0
    void el.play().catch(() => {})
  }, [duration, mediaError])

  const playSelection = useCallback(() => {
    const el = mediaRef.current
    const r = rangeRef.current
    if (!el || !r || mediaError) return
    if (looping && !el.paused) {
      el.pause()
      setLooping(false)
      return
    }
    setLooping(true)
    el.currentTime = r.start
    setTime(r.start)
    void el.play().catch(() => {})
  }, [looping, mediaError])

  const setIn = useCallback(() => {
    const r = rangeRef.current
    if (!r || duration == null || tooShort) return
    let s = clamp(snap(mediaRef.current?.currentTime ?? time), 0, Math.max(0, duration - CLIP_MIN_S))
    let e = r.end
    let msg: string | null = null
    if (e - s < CLIP_MIN_S) {
      e = Math.min(duration, s + CLIP_MIN_S)
      msg = `Out moved to keep at least ${CLIP_MIN_S} s`
    } else if (e - s > CLIP_MAX_S) {
      e = s + CLIP_MAX_S
      msg = `Out moved to keep the clip within ${CLIP_MAX_S} s`
    }
    if (e - s < CLIP_MIN_S) s = Math.max(0, e - CLIP_MIN_S)
    setRange({ start: round3(s), end: round3(e) })
    if (msg) flash(msg)
  }, [duration, flash, time, tooShort])

  const setOut = useCallback(() => {
    const r = rangeRef.current
    if (!r || duration == null || tooShort) return
    const t = mediaRef.current?.currentTime ?? time
    let e = clamp(t >= duration - 0.05 ? duration : snap(t), Math.min(duration, CLIP_MIN_S), duration)
    let s = r.start
    let msg: string | null = null
    if (e - s < CLIP_MIN_S) {
      s = Math.max(0, e - CLIP_MIN_S)
      msg = `In moved to keep at least ${CLIP_MIN_S} s`
    } else if (e - s > CLIP_MAX_S) {
      s = e - CLIP_MAX_S
      msg = `In moved to keep the clip within ${CLIP_MAX_S} s`
    }
    if (e - s < CLIP_MIN_S) e = Math.min(duration, s + CLIP_MIN_S)
    setRange({ start: round3(s), end: round3(e) })
    if (msg) flash(msg)
  }, [duration, flash, time, tooShort])

  const nudgeHandle = (which: 'start' | 'end', delta: number) => {
    const r = rangeRef.current
    if (!r || duration == null) return
    if (which === 'start') {
      const { value, hit } = clampStart(r.start + delta, r.end)
      setRange({ ...r, start: value })
      seek(value)
      report(hit)
    } else {
      const { value, hit } = clampEnd(r.end + delta, r.start, duration)
      setRange({ ...r, end: value })
      seek(value)
      report(hit)
    }
  }

  const timeAt = (clientX: number): number => {
    const el = trackRef.current
    if (!el || duration == null) return 0
    const rect = el.getBoundingClientRect()
    return clamp((clientX - rect.left) / rect.width, 0, 1) * duration
  }

  const applyDrag = (kind: DragKind, t: number, offset: number) => {
    const r = rangeRef.current
    if (!r || duration == null) return
    if (kind === 'start') {
      const { value, hit } = clampStart(t, r.end)
      setRange({ ...r, start: value })
      seek(value)
      report(hit)
    } else if (kind === 'end') {
      const { value, hit } = clampEnd(t, r.start, duration)
      setRange({ ...r, end: value })
      seek(value)
      report(hit)
    } else if (kind === 'range') {
      const l = r.end - r.start
      const s = round3(clamp(snap(t - offset), 0, duration - l))
      const e = s + l >= duration - 0.001 ? duration : round3(s + l)
      setRange({ start: round3(e - l), end: e })
      seek(round3(e - l))
    } else {
      seek(t)
    }
  }

  const onPointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    if (e.button !== 0 || duration == null || !range || busy) return
    const handle = (e.target as HTMLElement).closest<HTMLElement>('[data-drag]')
    const kind = (handle?.dataset.drag as DragKind | undefined) ?? 'seek'
    if (kind !== 'seek' && kind !== 'range') handle?.focus()
    e.preventDefault()
    e.currentTarget.setPointerCapture(e.pointerId)
    const t = timeAt(e.clientX)
    if (kind !== 'seek') mediaRef.current?.pause()
    dragRef.current = { kind, offset: t - range.start, x: e.clientX, moved: false }
    if (kind === 'seek') seek(t)
  }

  const onPointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    const d = dragRef.current
    if (!d) return
    if (!d.moved && Math.abs(e.clientX - d.x) < 3) return
    d.moved = true
    applyDrag(d.kind, timeAt(e.clientX), d.offset)
  }

  const endDrag = (e: React.PointerEvent<HTMLDivElement>) => {
    const d = dragRef.current
    dragRef.current = null
    if (e.currentTarget.hasPointerCapture(e.pointerId)) e.currentTarget.releasePointerCapture(e.pointerId)
    if (d && d.kind === 'range' && !d.moved) seek(timeAt(e.clientX))
  }

  const onKeyDown = (e: React.KeyboardEvent<HTMLDivElement>) => {
    const el = e.target as HTMLElement
    if (e.metaKey || e.ctrlKey || e.altKey || busy) return
    if (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.tagName === 'SELECT') return
    const key = e.key.toLowerCase()
    if (e.key === ' ') {
      e.preventDefault()
      togglePlay()
    } else if (key === 'i') {
      e.preventDefault()
      setIn()
    } else if (key === 'o') {
      e.preventDefault()
      setOut()
    } else if (key === 'l') {
      e.preventDefault()
      playSelection()
    } else if ((e.key === 'ArrowLeft' || e.key === 'ArrowRight') && el.getAttribute('role') !== 'slider' && duration != null) {
      e.preventDefault()
      const step = (e.shiftKey ? 1 : 0.1) * (e.key === 'ArrowLeft' ? -1 : 1)
      seek(clamp(snap((mediaRef.current?.currentTime ?? time) + step), 0, duration))
    }
  }

  const handleKeys = (which: 'start' | 'end') => (e: React.KeyboardEvent<HTMLDivElement>) => {
    const step = e.shiftKey ? 1 : 0.1
    if (e.key === 'ArrowLeft' || e.key === 'ArrowDown') nudgeHandle(which, -step)
    else if (e.key === 'ArrowRight' || e.key === 'ArrowUp') nudgeHandle(which, step)
    else if (e.key === 'Home') nudgeHandle(which, -1e6)
    else if (e.key === 'End') nudgeHandle(which, 1e6)
    else return
    e.preventDefault()
    e.stopPropagation()
  }

  const submit = async () => {
    if (!range || busy || tooShort) return
    mediaRef.current?.pause()
    setBusy(true)
    setError(null)
    try {
      const result = await api.clip({
        source_id: source.id,
        start_s: round3(range.start),
        end_s: round3(range.end),
        save_as_asset: mode === 'asset' ? true : saveAsset,
        name: sanitizeName(name).slice(0, NAME_MAX) || undefined,
      })
      setBusy(false)
      onDone(result)
    } catch (e) {
      setBusy(false)
      setError(e instanceof Error ? e.message : 'Could not render the clip')
    }
  }

  const pct = (t: number) => (duration ? (t / duration) * 100 : 0)
  const selLen = range ? len(range) : 0
  const kindWord = isVideo ? 'video' : 'audio'
  const over = otherSeconds > 0 && otherSeconds + selLen > CLIP_MAX_S + DURATION_TOLERANCE_S
  const step = duration ? tickStep(duration) : 1
  const ticks = duration ? Array.from({ length: Math.floor(duration / step) + 1 }, (_, i) => i * step) : []
  const saving = mode === 'asset' || saveAsset

  return (
    <div className="fixed inset-0 z-[90] flex items-center justify-center p-3 sm:p-6 sheet:bottom-(--footer-h) sheet:p-0!" role="presentation">
      <div className="animate-fade-in absolute inset-0 bg-black/80 backdrop-blur-md" onClick={() => !busy && onCancel()} />
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby="clipper-title"
        tabIndex={-1}
        onKeyDown={onKeyDown}
        onKeyUp={(e) => {
          if (e.key === ' ' && (e.target as HTMLElement).tagName !== 'INPUT') e.preventDefault()
        }}
        className="animate-pop-in relative flex max-h-full w-full max-w-[980px] flex-col overflow-hidden rounded-3xl border border-white/10 bg-[#0f0f11] shadow-2xl shadow-black outline-none sheet:h-full! sheet:rounded-none! sheet:border-0! sheet:pt-[env(safe-area-inset-top)] sheet:pr-[env(safe-area-inset-right)] sheet:pl-[env(safe-area-inset-left)]"
      >
        <header className="flex items-center gap-3 border-b border-white/[0.06] px-5 py-3.5 max-sm:px-4 max-sm:py-3">
          <span className="flex size-9 shrink-0 items-center justify-center rounded-xl bg-accent/10 text-accent">
            <Scissors className="size-4" />
          </span>
          <div className="min-w-0 flex-1">
            <h2 id="clipper-title" className="text-[15px] font-semibold tracking-tight text-white/90">
              Clip {kindWord}
              {queued > 0 && <span className="ml-2 text-[11.5px] font-normal text-white/35">{queued} more after this</span>}
            </h2>
            <p className="truncate text-[11.5px] text-white/40">
              {source.name || source.filename}
              {duration != null && <span className="tabular-nums"> · {formatClock(duration)}</span>}
            </p>
          </div>
          <button
            type="button"
            onClick={onCancel}
            disabled={busy}
            aria-label="Close clipper"
            className="flex size-9 items-center justify-center rounded-xl text-white/50 transition hover:bg-white/10 hover:text-white disabled:opacity-30 touch:size-10 touch:bg-white/[0.06] touch:text-white/80"
          >
            <X className="size-4" />
          </button>
        </header>

        <div className="scroll-thin min-h-0 flex-1 overflow-x-hidden overflow-y-auto overscroll-contain">
          {auto && duration != null && (
            <div className="mx-5 mt-4 flex items-start gap-2 rounded-xl border border-amber-400/20 bg-amber-400/[0.06] px-3 py-2 text-[12px] leading-snug text-amber-100/90">
              <Info className="mt-px size-3.5 shrink-0 text-amber-300" />
              <span>
                This {kindWord} is {formatSeconds(duration, 1)} s long. References must be {CLIP_MIN_S}–{CLIP_MAX_S} s, so pick the part to use — the first{' '}
                {CLIP_MAX_S} s are selected.
              </span>
            </div>
          )}

          <div className="relative mx-5 mt-4 overflow-hidden rounded-2xl bg-black">
            {isVideo ? (
              <video
                ref={(el) => {
                  mediaRef.current = el
                }}
                src={source.url}
                poster={source.thumb_url ?? undefined}
                playsInline
                preload="auto"
                onClick={togglePlay}
                onPlay={() => setPlaying(true)}
                onPause={() => setPlaying(false)}
                onEnded={() => setPlaying(false)}
                onSeeked={(e) => !playing && setTime(e.currentTarget.currentTime)}
                onLoadedMetadata={(e) => {
                  const d = e.currentTarget.duration
                  if (duration == null && Number.isFinite(d) && d > 0) {
                    setDuration(d)
                    setRange(initialRange(d, target.initial))
                  }
                }}
                onError={() => setMediaError(true)}
                className="mx-auto block aspect-video max-h-[46vh] w-full cursor-pointer object-contain max-sm:max-h-[34dvh]"
              />
            ) : (
              <div className="relative flex h-[200px] flex-col items-center justify-center gap-3 bg-gradient-to-br from-violet-500/15 via-black to-sky-500/10 px-8">
                <audio
                  ref={(el) => {
                    mediaRef.current = el
                  }}
                  src={source.url}
                  preload="auto"
                  onPlay={() => setPlaying(true)}
                  onPause={() => setPlaying(false)}
                  onEnded={() => setPlaying(false)}
                  onSeeked={(e) => !playing && setTime(e.currentTarget.currentTime)}
                  onLoadedMetadata={(e) => {
                    const d = e.currentTarget.duration
                    if (duration == null && Number.isFinite(d) && d > 0) {
                      setDuration(d)
                      setRange(initialRange(d, target.initial))
                    }
                  }}
                  onError={() => setMediaError(true)}
                />
                <AudioLines className="size-6 text-violet-200/70" />
                <div className="relative h-20 w-full text-violet-200/40">
                  <Bars peaks={peaks ?? fallbackPeaks} />
                  <div className="absolute inset-0 overflow-hidden text-violet-200/90" style={{ clipPath: `inset(0 ${100 - pct(time)}% 0 0)` }}>
                    <Bars peaks={peaks ?? fallbackPeaks} />
                  </div>
                </div>
              </div>
            )}
            {mediaError && (
              <div className="absolute inset-0 flex items-center justify-center gap-2 bg-black/70 text-[12.5px] text-white/60">
                <AlertTriangle className="size-4 text-amber-300" /> Preview unavailable — you can still drag the handles to set the range.
              </div>
            )}
            {busy && (
              <div className="animate-fade-in absolute inset-0 flex flex-col items-center justify-center gap-2 bg-black/70 backdrop-blur-sm" role="status">
                <Loader2 className="size-6 animate-spin text-accent" />
                <span className="text-[13px] font-medium text-white/85">Rendering clip…</span>
                <span className="text-[11.5px] text-white/40">Usually takes a few seconds</span>
              </div>
            )}
          </div>

          <div className="mx-5 mt-3 flex flex-wrap items-center gap-2">
            <button
              type="button"
              data-autofocus
              onClick={togglePlay}
              disabled={mediaError || busy}
              aria-label={playing ? 'Pause' : 'Play'}
              className="flex size-9 items-center justify-center rounded-xl bg-white text-black transition hover:bg-white/90 disabled:opacity-30 touch:size-11"
            >
              {playing ? <Pause className="size-4 fill-current" /> : <Play className="size-4 translate-x-px fill-current" />}
            </button>
            <span className="min-w-[110px] text-[12.5px] text-white/70 tabular-nums" aria-live="off">
              {formatClock(time)} <span className="text-white/30">/ {duration != null ? formatClock(duration) : '–:–'}</span>
            </span>
            <div className="ml-auto flex flex-wrap items-center gap-1.5">
              <button
                type="button"
                onClick={setIn}
                disabled={!range || busy || tooShort}
                className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-white/10 bg-white/[0.04] px-2.5 text-[12px] font-medium text-white/75 transition hover:bg-white/10 hover:text-white disabled:opacity-30 touch:h-10 touch:px-3"
              >
                Set in <Kbd>I</Kbd>
              </button>
              <button
                type="button"
                onClick={setOut}
                disabled={!range || busy || tooShort}
                className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-white/10 bg-white/[0.04] px-2.5 text-[12px] font-medium text-white/75 transition hover:bg-white/10 hover:text-white disabled:opacity-30 touch:h-10 touch:px-3"
              >
                Set out <Kbd>O</Kbd>
              </button>
              <button
                type="button"
                onClick={playSelection}
                disabled={!range || busy || mediaError}
                aria-pressed={looping && playing}
                className={cn(
                  'inline-flex h-8 items-center gap-1.5 rounded-lg border px-2.5 text-[12px] font-medium transition disabled:opacity-30 touch:h-10 touch:px-3',
                  looping && playing
                    ? 'border-accent/40 bg-accent/15 text-accent'
                    : 'border-white/10 bg-white/[0.04] text-white/75 hover:bg-white/10 hover:text-white',
                )}
              >
                <Repeat className="size-3.5" />
                {looping && playing ? 'Stop loop' : 'Play selection'}
              </button>
            </div>
          </div>

          <div
            className="mx-5 mt-4 touch-none px-3 select-none touch:mt-5"
            onPointerDown={onPointerDown}
            onPointerMove={onPointerMove}
            onPointerUp={endDrag}
            onPointerCancel={endDrag}
          >
            <div ref={trackRef} className={cn('relative h-16', duration == null && 'opacity-50')} aria-label="Timeline">
              <div className="absolute inset-0 overflow-hidden rounded-lg bg-white/[0.04]">
                {isVideo ? (
                  <div className="flex size-full">
                    {Array.from({ length: FILMSTRIP_FRAMES }, (_, i) =>
                      filmstrip[i] ? (
                        <img key={i} src={filmstrip[i]} alt="" draggable={false} className="animate-fade-in h-full min-w-0 flex-1 object-cover" />
                      ) : (
                        <div key={i} className="skeleton-shimmer h-full flex-1 border-r border-black/30" />
                      ),
                    )}
                  </div>
                ) : (
                  <div className="size-full px-1 py-2 text-violet-300/60">
                    <Bars peaks={peaks ?? fallbackPeaks} />
                  </div>
                )}
              </div>
              {range && duration != null && (
                <>
                  <div className="pointer-events-none absolute inset-y-0 left-0 rounded-l-lg bg-black/70" style={{ width: `${pct(range.start)}%` }} />
                  <div className="pointer-events-none absolute inset-y-0 right-0 rounded-r-lg bg-black/70" style={{ width: `${100 - pct(range.end)}%` }} />
                  <div
                    data-drag="range"
                    title="Drag to move the selection"
                    className="absolute inset-y-0 cursor-grab border-y-2 border-accent active:cursor-grabbing"
                    style={{ left: `${pct(range.start)}%`, width: `${pct(range.end) - pct(range.start)}%` }}
                  />
                  <div
                    data-drag="start"
                    role="slider"
                    tabIndex={busy ? -1 : 0}
                    aria-label="Clip start (in point)"
                    aria-valuemin={0}
                    aria-valuemax={round3(Math.max(0, range.end - CLIP_MIN_S))}
                    aria-valuenow={range.start}
                    aria-valuetext={`${formatSeconds(range.start, 1)} seconds`}
                    onKeyDown={handleKeys('start')}
                    className="absolute inset-y-0 flex w-3 -translate-x-full cursor-ew-resize items-center justify-center rounded-l-md bg-accent outline-offset-2 transition-shadow hover:shadow-[0_0_0_3px_rgb(198_255_61/0.25)] touch:w-5 touch:before:absolute touch:before:inset-y-0 touch:before:-right-2 touch:before:-left-2.5"
                    style={{ left: `${pct(range.start)}%` }}
                  >
                    <span className="pointer-events-none h-6 w-[3px] rounded-full border-x border-accent-ink/40" />
                  </div>
                  <div
                    data-drag="end"
                    role="slider"
                    tabIndex={busy ? -1 : 0}
                    aria-label="Clip end (out point)"
                    aria-valuemin={round3(range.start + CLIP_MIN_S)}
                    aria-valuemax={round3(duration)}
                    aria-valuenow={range.end}
                    aria-valuetext={`${formatSeconds(range.end, 1)} seconds`}
                    onKeyDown={handleKeys('end')}
                    className="absolute inset-y-0 flex w-3 cursor-ew-resize items-center justify-center rounded-r-md bg-accent outline-offset-2 transition-shadow hover:shadow-[0_0_0_3px_rgb(198_255_61/0.25)] touch:w-5 touch:before:absolute touch:before:inset-y-0 touch:before:-right-2.5 touch:before:-left-2"
                    style={{ left: `${pct(range.end)}%` }}
                  >
                    <span className="pointer-events-none h-6 w-[3px] rounded-full border-x border-accent-ink/40" />
                  </div>
                  <div className="pointer-events-none absolute -inset-y-1.5 w-0.5 -translate-x-1/2 bg-white shadow-[0_0_6px_rgb(0_0_0/0.8)]" style={{ left: `${pct(time)}%` }}>
                    <span
                      data-drag="seek"
                      title="Drag to scrub"
                      className="pointer-events-auto absolute -top-1.5 left-1/2 size-3 -translate-x-1/2 cursor-grab rounded-full bg-white shadow active:cursor-grabbing touch:-top-3 touch:size-5"
                    />
                  </div>
                </>
              )}
            </div>
            <div
              data-drag="seek"
              title="Click or drag to scrub"
              className="relative mt-1 h-5 cursor-pointer rounded text-[10px] text-white/30 tabular-nums transition-colors hover:bg-white/[0.03] hover:text-white/50"
              aria-hidden
            >
              {ticks.map((t) => (
                <span key={t} className="pointer-events-none absolute top-0.5 -translate-x-1/2" style={{ left: `${pct(t)}%` }}>
                  {formatClock(t).replace(/\.0$/, '')}
                </span>
              ))}
            </div>
          </div>

          <div className="mx-5 mt-3 flex flex-wrap items-center gap-x-4 gap-y-2 text-[12px] tabular-nums">
            {tooShort ? (
              <span className="flex items-center gap-1.5 text-amber-200/90">
                <AlertTriangle className="size-3.5" /> This {kindWord} is shorter than {CLIP_MIN_S} s and can't be clipped.
              </span>
            ) : range ? (
              <>
                <span className="text-white/45">
                  In <span className="font-medium text-white/85">{formatClock(range.start)}</span>
                </span>
                <span className="text-white/45">
                  Out <span className="font-medium text-white/85">{formatClock(range.end)}</span>
                </span>
                <span
                  className={cn(
                    'rounded-md px-2 py-0.5 font-semibold transition-colors',
                    feedback ? 'bg-amber-400/15 text-amber-200' : 'bg-accent/12 text-accent',
                  )}
                  aria-live="polite"
                >
                  {formatSeconds(selLen, 1)} s selected
                </span>
                <span className={cn('text-[11.5px]', feedback ? 'text-amber-200/90' : 'text-white/30')} aria-live="polite">
                  {feedback ?? `${CLIP_MIN_S}–${CLIP_MAX_S} s allowed`}
                </span>
              </>
            ) : (
              <span className="flex items-center gap-1.5 text-white/40">
                <Loader2 className="size-3.5 animate-spin" /> Loading media…
              </span>
            )}
          </div>

          {mode === 'attach' && otherSeconds > 0 && range && (
            <p className={cn('mx-5 mt-2 text-[11.5px] leading-snug', over ? 'text-amber-200/90' : 'text-white/35')}>
              Other {kindWord} references use {formatSeconds(otherSeconds, 1)} s; all {kindWord} references together must stay within {CLIP_MAX_S} s
              {over ? ` — keep this clip ≤ ${formatSeconds(Math.max(0, CLIP_MAX_S - otherSeconds), 1)} s.` : '.'}
            </p>
          )}

          {error && (
            <div role="alert" className="mx-5 mt-3 flex items-start gap-2 rounded-xl border border-rose-400/20 bg-rose-400/[0.06] px-3 py-2 text-[12px] text-rose-200/90">
              <AlertTriangle className="mt-px size-3.5 shrink-0" />
              {error}
            </div>
          )}

          <div className="mx-5 mt-3 mb-4 flex flex-wrap items-center gap-x-3 gap-y-1 text-[10.5px] text-white/30 touch:hidden">
            <span className="flex items-center gap-1">
              <Kbd>Space</Kbd> play / pause
            </span>
            <span className="flex items-center gap-1">
              <Kbd>I</Kbd> <Kbd>O</Kbd> set in / out at playhead
            </span>
            <span className="flex items-center gap-1">
              <Kbd>L</Kbd> loop selection
            </span>
            <span className="flex items-center gap-1">
              <Kbd>←</Kbd> <Kbd>→</Kbd> step 0.1 s (<Kbd>Shift</Kbd> 1 s)
            </span>
          </div>
        </div>

        <footer className="flex flex-wrap items-center gap-3 border-t border-white/[0.06] px-5 py-3 max-sm:px-4">
          {mode === 'attach' ? (
            <label className="flex cursor-pointer items-center gap-2 text-[12.5px] text-white/70 select-none touch:min-h-10">
              <input type="checkbox" className="peer sr-only" checked={saveAsset} onChange={(e) => setSaveAsset(e.target.checked)} disabled={busy} />
              <CheckMark checked={saveAsset} className="peer-focus-visible:outline-2 peer-focus-visible:outline-offset-2 peer-focus-visible:outline-accent/70" />
              Save clip to assets
            </label>
          ) : (
            <span className="text-[12.5px] text-white/50">Saved as a new asset</span>
          )}
          {saving && (
            <label className="flex h-8 min-w-0 items-center rounded-lg border border-white/[0.08] bg-white/[0.03] px-2 text-[12px] focus-within:border-white/20 max-sm:flex-1 touch:h-10">
              <span className="mr-1.5 text-white/35">Name</span>
              <input
                value={name}
                maxLength={NAME_MAX}
                onChange={(e) => setName(sanitizeName(e.target.value.replace(/\s/g, '-')))}
                disabled={busy}
                aria-label="Clip name"
                spellCheck={false}
                className="w-36 min-w-0 bg-transparent font-medium text-white/85 outline-none max-sm:w-auto max-sm:flex-1"
              />
            </label>
          )}
          <div className="ml-auto flex items-center gap-2">
            <button
              type="button"
              onClick={onCancel}
              disabled={busy}
              className="inline-flex h-9 items-center rounded-xl px-3 text-[13px] font-medium text-white/60 transition hover:bg-white/[0.06] hover:text-white disabled:opacity-40 touch:h-11"
            >
              Cancel
            </button>
            <button
              type="button"
              onClick={() => void submit()}
              disabled={!range || busy || tooShort}
              className="inline-flex h-9 min-w-[120px] items-center justify-center gap-1.5 rounded-xl bg-accent px-4 text-[13px] font-semibold text-accent-ink transition hover:bg-accent-hover disabled:cursor-not-allowed disabled:bg-white/[0.06] disabled:text-white/30 touch:h-11"
            >
              {busy ? <Loader2 className="size-3.5 animate-spin" /> : <Scissors className="size-3.5" />}
              {busy ? 'Rendering…' : mode === 'attach' ? 'Attach clip' : 'Save clip'}
            </button>
          </div>
        </footer>
      </div>
    </div>
  )
}
