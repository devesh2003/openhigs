import type { Aspect, Config, Job, Resolution } from '../api'

export function cn(...classes: Array<string | false | null | undefined>): string {
  return classes.filter(Boolean).join(' ')
}

/** Smallest legal frame count f with f/fps >= seconds (capped at the largest legal count). */
export function snapFrames(seconds: number, config: Config): number {
  const target = seconds * config.fps
  const legal = [...config.legal_frames].sort((a, b) => a - b)
  for (const f of legal) if (f >= target - 1e-9) return f
  return legal[legal.length - 1] ?? Math.round(target)
}

export function formatSeconds(s: number, maxDecimals = 3): string {
  return `${parseFloat(s.toFixed(maxDecimals))}`
}

export function formatElapsed(totalSeconds: number): string {
  const s = Math.max(0, Math.floor(totalSeconds))
  const h = Math.floor(s / 3600)
  const m = Math.floor((s % 3600) / 60)
  const sec = s % 60
  if (h > 0) return `${h}:${String(m).padStart(2, '0')}:${String(sec).padStart(2, '0')}`
  return `${m}:${String(sec).padStart(2, '0')}`
}

export function formatDuration(seconds: number | null | undefined): string {
  if (seconds == null || !Number.isFinite(seconds)) return '—'
  if (seconds < 60) return `${seconds.toFixed(seconds < 10 ? 1 : 0)}s`
  return formatElapsed(seconds)
}

export function sanitizeName(raw: string): string {
  return raw.toLowerCase().replace(/[^a-z0-9_-]/g, '')
}

/** Max length of an asset / @reference name (matches the backend's asset name rule). */
export const NAME_MAX = 40

/** Suggested @name from a filename stem, mirroring the backend's asset `name` default. */
export function nameFromFilename(filename: string): string {
  const stem = filename.replace(/\.[^.]*$/, '')
  return sanitizeName(stem.replace(/[\s.]+/g, '-'))
    .replace(/-{2,}/g, '-')
    .replace(/^[-_]+|[-_]+$/g, '')
    .slice(0, NAME_MAX)
}

/** Video/audio references and clips must be within this range (seconds). */
export const CLIP_MIN_S = 2
export const CLIP_MAX_S = 15
/** Backend tolerance on media durations. */
export const DURATION_TOLERANCE_S = 0.05

export function isOverClipMax(duration: number | null | undefined): boolean {
  return duration != null && duration > CLIP_MAX_S + DURATION_TOLERANCE_S
}

/** `m:ss.t` clock with tenths, e.g. 0:03.2 or 1:04.0. */
export function formatClock(seconds: number): string {
  const t = Math.max(0, Math.round(seconds * 10) / 10)
  const m = Math.floor(t / 60)
  const s = t - m * 60
  return `${m}:${s.toFixed(1).padStart(4, '0')}`
}

export function formatBytes(bytes: number | null | undefined): string {
  if (bytes == null || !Number.isFinite(bytes)) return ''
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 ** 2) return `${(bytes / 1024).toFixed(0)} KB`
  if (bytes < 1024 ** 3) return `${(bytes / 1024 ** 2).toFixed(1)} MB`
  return `${(bytes / 1024 ** 3).toFixed(2)} GB`
}

export function aspectToRatio(aspect: Aspect | null | undefined, config: Config): number {
  if (!aspect || aspect === 'auto') return 16 / 9
  const size = config.draft_sizes[aspect]
  if (size) return size[0] / size[1]
  const [w, h] = aspect.split(':').map(Number)
  return w && h ? w / h : 16 / 9
}

export function jobRatio(job: Job, config: Config): number {
  if (job.width && job.height) return job.width / job.height
  return aspectToRatio(job.params?.aspect, config)
}

/** Display label for a resolution; drafts report `{short side}p` (e.g. "768p", "992p"). */
export function resLabel(r: Resolution | null | undefined): string {
  if (!r) return '—'
  return r.toLowerCase() === '2k' ? '2K' : r
}

export function relativeTime(iso: string): string {
  const t = Date.parse(iso)
  if (Number.isNaN(t)) return ''
  const diff = (Date.now() - t) / 1000
  if (diff < 45) return 'just now'
  if (diff < 3600) return `${Math.round(diff / 60)}m ago`
  if (diff < 86400) return `${Math.round(diff / 3600)}h ago`
  return new Date(t).toLocaleDateString(undefined, { month: 'short', day: 'numeric' })
}

export async function copyText(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text)
    return true
  } catch {
    try {
      const ta = document.createElement('textarea')
      ta.value = text
      ta.style.position = 'fixed'
      ta.style.opacity = '0'
      document.body.appendChild(ta)
      ta.select()
      const ok = document.execCommand('copy')
      document.body.removeChild(ta)
      return ok
    } catch {
      return false
    }
  }
}

export function randomSeed(): number {
  return Math.floor(Math.random() * 2_147_483_647)
}
