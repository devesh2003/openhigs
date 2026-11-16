import type { Job, JobStatus, Resolution, UpscaleResolution } from '../api'

export interface Version {
  resolution: Resolution
  url: string | null
  status: JobStatus
  progress: number
  base: boolean
}

const UPSCALE_ORDER: Record<string, number> = { '1080p': 1, '2k': 2 }
const rank = (v: Version) => (v.base ? 0 : (UPSCALE_ORDER[v.resolution] ?? 3))

export function baseResolution(job: Job): Resolution {
  return job.resolution ?? '768p'
}

/** All versions of a draft: the base render plus every upscale entry. */
export function versionsOf(job: Job): Version[] {
  const base: Version = {
    resolution: baseResolution(job),
    url: job.video_url,
    status: job.status,
    progress: job.progress,
    base: true,
  }
  const ups: Version[] = (job.upscales ?? []).map((u) => ({
    resolution: u.resolution,
    url: u.video_url,
    status: u.status,
    progress: u.progress,
    base: false,
  }))
  return [base, ...ups].sort((a, b) => rank(a) - rank(b))
}

export function playableVersions(job: Job): Version[] {
  return versionsOf(job).filter((v) => v.status === 'done' && v.url)
}

export function pickVersion(job: Job, selected: Resolution | undefined): Version | null {
  const playable = playableVersions(job)
  return playable.find((v) => v.resolution === selected) ?? playable.find((v) => v.base) ?? playable[0] ?? null
}

export function activeUpscales(job: Job) {
  return (job.upscales ?? []).filter((u) => u.status === 'queued' || u.status === 'running')
}

export function upscaleState(job: Job, res: UpscaleResolution) {
  return (job.upscales ?? []).find((u) => u.resolution === res) ?? null
}

export function isActive(status: JobStatus) {
  return status === 'queued' || status === 'running'
}

export function elapsedFor(job: Job & { _rx?: number }, now: number): number {
  if (isActive(job.status)) {
    if (job.elapsed_s != null && job._rx) return job.elapsed_s + Math.max(0, now - job._rx) / 1000
    const created = Date.parse(job.created_at)
    return Number.isNaN(created) ? 0 : Math.max(0, (now - created) / 1000)
  }
  if (job.elapsed_s != null) return job.elapsed_s
  const a = Date.parse(job.created_at)
  const b = job.finished_at ? Date.parse(job.finished_at) : NaN
  return !Number.isNaN(a) && !Number.isNaN(b) ? (b - a) / 1000 : 0
}

export function downloadName(job: Job, res: Resolution, url: string): string {
  const ext = url.split('?')[0].split('.').pop()
  const safe = (ext && ext.length <= 4 ? ext : 'mp4').toLowerCase()
  return `h3-${job.id}-${res}.${safe}`
}
