/* In-browser mock backend, enabled with `?mock=1`. Never loaded otherwise. */
import {
  DEFAULT_CONFIG,
  isDemoOnly,
  ApiError,
  type Asset,
  type Client,
  type GenerateRequest,
  type Job,
  type Upload,
  type UploadKind,
  type WsMessage,
} from './api'
import { CLIP_MAX_S, CLIP_MIN_S, DURATION_TOLERANCE_S, NAME_MAX, nameFromFilename, sanitizeName, snapFrames } from './lib/utils'

const listeners = new Set<(msg: WsMessage) => void>()
const jobs = new Map<string, Job>()
const uploads = new Map<string, Upload>()
let counter = 100

const nowIso = () => new Date().toISOString()
const nextId = (p: string) => `${p}_${(counter++).toString(36)}${Math.random().toString(36).slice(2, 5)}`
const clone = <T,>(v: T): T => JSON.parse(JSON.stringify(v)) as T

function emit(job: Job) {
  jobs.set(job.id, job)
  const snapshot = clone(job)
  listeners.forEach((l) => l({ type: 'job', job: snapshot }))
}

function sizeFor(req: GenerateRequest): [number, number] {
  const aspect = req.aspect === 'auto' ? '16:9' : req.aspect
  return DEFAULT_CONFIG.draft_sizes[aspect] ?? [1344, 768]
}

const HUES = [78, 190, 265, 330, 25, 140]

async function renderClip(w: number, h: number, seed: number): Promise<{ video: string; thumb: string }> {
  const scale = 360 / Math.max(w, h)
  const cw = Math.round(w * scale)
  const ch = Math.round(h * scale)
  const canvas = document.createElement('canvas')
  canvas.width = cw
  canvas.height = ch
  const ctx = canvas.getContext('2d')
  if (!ctx) return { video: '', thumb: '' }
  const hue = HUES[seed % HUES.length]
  const draw = (t: number) => {
    const g = ctx.createLinearGradient(0, 0, cw, ch)
    g.addColorStop(0, `hsl(${hue} 70% ${18 + 6 * Math.sin(t)}%)`)
    g.addColorStop(1, `hsl(${(hue + 60) % 360} 60% 8%)`)
    ctx.fillStyle = g
    ctx.fillRect(0, 0, cw, ch)
    for (let i = 0; i < 5; i++) {
      const x = cw / 2 + Math.cos(t * (0.6 + i * 0.2) + i) * cw * 0.3
      const y = ch / 2 + Math.sin(t * (0.8 + i * 0.15) + i * 2) * ch * 0.3
      const r = Math.min(cw, ch) * (0.08 + i * 0.03)
      const rg = ctx.createRadialGradient(x, y, 0, x, y, r)
      rg.addColorStop(0, `hsla(${(hue + i * 25) % 360} 90% 65% / 0.75)`)
      rg.addColorStop(1, 'hsla(0 0% 0% / 0)')
      ctx.fillStyle = rg
      ctx.fillRect(0, 0, cw, ch)
    }
    ctx.fillStyle = 'rgba(255,255,255,0.55)'
    ctx.font = `600 ${Math.round(ch * 0.06)}px Inter, sans-serif`
    ctx.fillText('H3 · mock', 12, ch - 14)
  }
  draw(0.8)
  const thumb = canvas.toDataURL('image/jpeg', 0.8)
  if (typeof MediaRecorder === 'undefined' || !canvas.captureStream) return { video: '', thumb }
  const stream = canvas.captureStream(24)
  const mime = ['video/webm;codecs=vp9', 'video/webm;codecs=vp8', 'video/webm'].find((m) =>
    MediaRecorder.isTypeSupported(m),
  )
  const rec = new MediaRecorder(stream, mime ? { mimeType: mime } : undefined)
  const chunks: Blob[] = []
  rec.ondataavailable = (e) => e.data.size && chunks.push(e.data)
  const done = new Promise<void>((r) => (rec.onstop = () => r()))
  rec.start()
  const start = performance.now()
  await new Promise<void>((resolve) => {
    const tick = () => {
      const t = (performance.now() - start) / 1000
      draw(0.8 + t * 1.6)
      if (t < 2.5) requestAnimationFrame(tick)
      else resolve()
    }
    requestAnimationFrame(tick)
  })
  rec.stop()
  await done
  return { video: URL.createObjectURL(new Blob(chunks, { type: 'video/webm' })), thumb }
}

function runDraft(id: string) {
  const job = jobs.get(id)
  if (!job) return
  const steps = DEFAULT_CONFIG.qualities.find((q) => q.id === job.params.quality)?.steps ?? 20
  const willFail = job.params.prompt.toLowerCase().includes('fail')
  const plan: Array<{ stage: string; p: number }> = [
    ...(job.params.enhance ? [{ stage: 'Writing brief', p: 0.06 }] : []),
    { stage: 'Encoding', p: 0.12 },
    ...Array.from({ length: steps }, (_, i) => ({ stage: `Sampling ${i + 1}/${steps}`, p: 0.12 + (0.78 * (i + 1)) / steps })),
    { stage: 'Decoding', p: 0.96 },
  ]
  const startedAt = Date.now()
  let i = 0
  const step = async () => {
    const cur = jobs.get(id)
    if (!cur || cur.status === 'cancelled') return
    if (willFail && i > plan.length / 2) {
      emit({ ...cur, status: 'error', error: 'CUDA out of memory while sampling (mock failure).', stage: null, finished_at: nowIso() })
      return
    }
    if (i < plan.length) {
      const s = plan[i++]
      emit({
        ...cur,
        status: 'running',
        queue_position: 0,
        stage: s.stage,
        progress: s.p,
        elapsed_s: (Date.now() - startedAt) / 1000,
        brief:
          cur.brief ??
          (cur.params.enhance
            ? `SCENE BRIEF (Context-IR)\n- Subject: ${cur.params.prompt.slice(0, 80)}\n- Camera: slow dolly-in, 35mm, shallow DOF\n- Light: soft key, rim light, volumetric haze\n- Motion: subtle parallax, natural micro-movements\n- Audio: ${cur.params.music === 'auto' ? 'ambient score' : 'no music'}`
            : null),
      })
      setTimeout(step, 220 + Math.random() * 200)
      return
    }
    const [w, h] = sizeFor(cur.params)
    const clip = await renderClip(w, h, cur.seed ?? 0)
    const latest = jobs.get(id)
    if (!latest || latest.status === 'cancelled') return
    emit({
      ...latest,
      status: 'done',
      stage: 'Done',
      progress: 1,
      video_url: clip.video || null,
      thumb_url: clip.thumb || null,
      finished_at: nowIso(),
      elapsed_s: (Date.now() - startedAt) / 1000,
    })
  }
  setTimeout(step, 600)
}

function runUpscale(upId: string) {
  let p = 0
  const tick = () => {
    const up = jobs.get(upId)
    if (!up || up.status === 'cancelled' || !up.parent_id) return
    const parent = jobs.get(up.parent_id)
    p = Math.min(1, p + 0.08)
    const status = p >= 1 ? 'done' : 'running'
    const next: Job = {
      ...up,
      status,
      progress: p,
      stage: p >= 1 ? 'Done' : `Upscaling window ${p < 0.5 ? 1 : 2}/2`,
      video_url: p >= 1 ? parent?.video_url ?? null : null,
      thumb_url: parent?.thumb_url ?? null,
    }
    emit(next)
    if (parent) {
      emit({
        ...parent,
        upscales: parent.upscales.map((u) =>
          u.job_id === upId ? { ...u, status, progress: p, video_url: next.video_url } : u,
        ),
      })
    }
    if (p < 1) setTimeout(tick, 350)
  }
  setTimeout(tick, 400)
}

function kindOf(file: File): UploadKind {
  if (file.type.startsWith('video/')) return 'video'
  if (file.type.startsWith('audio/')) return 'audio'
  const ext = file.name.split('.').pop()?.toLowerCase() ?? ''
  if (['mp4', 'mov', 'webm', 'mkv', 'm4v'].includes(ext)) return 'video'
  if (['mp3', 'wav', 'ogg', 'flac', 'm4a', 'aac', 'opus'].includes(ext)) return 'audio'
  return 'image'
}

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms))

interface Probe {
  width: number | null
  height: number | null
  duration: number | null
  thumb: string | null
}

/** Reads dimensions / duration and grabs a poster frame for videos, like the backend's ffprobe step. */
async function probeMedia(url: string, kind: UploadKind): Promise<Probe> {
  if (kind === 'image') {
    const img = new Image()
    img.src = url
    try {
      await img.decode()
    } catch {
      return { width: null, height: null, duration: null, thumb: url }
    }
    return { width: img.naturalWidth || null, height: img.naturalHeight || null, duration: null, thumb: url }
  }
  const el = document.createElement(kind === 'audio' ? 'audio' : 'video')
  el.preload = 'auto'
  el.muted = true
  const once = (ev: string) =>
    new Promise<boolean>((resolve) => {
      const t = setTimeout(() => resolve(false), 6000)
      el.addEventListener(ev, () => (clearTimeout(t), resolve(true)), { once: true })
      el.addEventListener('error', () => (clearTimeout(t), resolve(false)), { once: true })
    })
  const meta = once('loadedmetadata')
  el.src = url
  if (!(await meta)) return { width: null, height: null, duration: null, thumb: null }
  const duration = Number.isFinite(el.duration) ? Math.round(el.duration * 1000) / 1000 : null
  if (!(el instanceof HTMLVideoElement)) return { width: null, height: null, duration, thumb: null }
  const width = el.videoWidth || null
  const height = el.videoHeight || null
  let thumb: string | null = null
  const seeked = once('seeked')
  el.currentTime = Math.min(0.5, (duration ?? 1) / 2)
  if (await seeked) {
    const canvas = document.createElement('canvas')
    const scale = 480 / Math.max(width ?? 480, height ?? 270)
    canvas.width = Math.round((width ?? 480) * scale)
    canvas.height = Math.round((height ?? 270) * scale)
    canvas.getContext('2d')?.drawImage(el, 0, 0, canvas.width, canvas.height)
    try {
      thumb = canvas.toDataURL('image/jpeg', 0.8)
    } catch {
      thumb = null
    }
  }
  el.removeAttribute('src')
  el.load()
  return { width, height, duration, thumb }
}

async function mockUpload(file: File, asAsset: boolean, onProgress?: (f: number) => void, name?: string): Promise<Upload> {
  const kind = kindOf(file)
  for (let p = 0; p <= 1; p += 0.25) {
    onProgress?.(p)
    await sleep(120)
  }
  const url = URL.createObjectURL(file)
  const probe = await probeMedia(url, kind)
  const u: Upload = {
    id: nextId('u'),
    kind,
    filename: file.name,
    name: sanitizeName(name ?? '').slice(0, NAME_MAX) || nameFromFilename(file.name) || kind,
    url,
    thumb_url: probe.thumb,
    width: probe.width,
    height: probe.height,
    duration_s: probe.duration,
    size: file.size,
    is_asset: asAsset,
    source_id: null,
    clip: null,
    created_at: nowIso(),
  }
  uploads.set(u.id, u)
  return clone(u)
}

function getAsset(id: string): Upload {
  const u = uploads.get(id)
  if (!u || !u.is_asset) throw new ApiError(`Asset ${id} not found`, 404)
  return u
}

/** Mirrors the backend's prepare_generate rules for references. */
function validateGenerate(req: GenerateRequest) {
  if (req.shots !== 'auto' && req.shots !== 'writer' && !(typeof req.shots === 'number' && req.shots >= 1 && req.shots <= 10))
    throw new ApiError("Shots must be 'auto', 'writer' or an integer from 1 to 10.", 400)
  const totals = { video: 0, audio: 0 }
  for (const r of req.references) {
    const u = uploads.get(r.upload_id)
    if (!u) continue
    if (u.kind === 'video' || u.kind === 'audio') {
      const d = u.duration_s ?? 0
      if (d < CLIP_MIN_S || d > CLIP_MAX_S + DURATION_TOLERANCE_S)
        throw new ApiError(
          `${u.kind === 'video' ? 'Video' : 'Audio'} reference '@${r.name}' is ${d.toFixed(1)} s; each ${u.kind} must be ${CLIP_MIN_S}-${CLIP_MAX_S} s long.`,
          400,
        )
      totals[u.kind] += d
    }
  }
  for (const kind of ['video', 'audio'] as const) {
    if (totals[kind] > CLIP_MAX_S + DURATION_TOLERANCE_S)
      throw new ApiError(
        `${kind === 'video' ? 'Video' : 'Audio'} references total ${totals[kind].toFixed(1)} s; the limit is ${CLIP_MAX_S} s per type.`,
        400,
      )
  }
}

function inUseByActiveJob(id: string): boolean {
  for (const j of jobs.values()) {
    if (j.status !== 'queued' && j.status !== 'running') continue
    const p = j.params
    if (p.start_frame === id || p.end_frame === id || p.references.some((r) => r.upload_id === id)) return true
  }
  return false
}

const DEMO_EXAMPLES = [
  ['first-light-1', 'Forest Approach — a blue-hour aerial move over a lone car on a foggy evergreen road.'],
  ['first-light-2', 'Water on Asphalt — track the rear wheel as it cuts through a shallow puddle.'],
  ['first-light-3', 'The Overlook — hold on the slate-blue car with a fog-filled valley behind it.'],
] as const

if (isDemoOnly) {
  DEMO_EXAMPLES.forEach(([id, prompt], idx) => {
    const stamp = new Date(Date.now() - (idx + 1) * 60000).toISOString()
    jobs.set(id, {
      id, kind: 'draft', parent_id: null, status: 'done', progress: 1, stage: null,
      queue_position: null, brief: 'Synthetic demo job. No live model generated this clip.',
      params: { prompt, enhance: true, duration_s: 5, aspect: '16:9', quality: 'standard',
        takes: 1, seed: idx + 42, music: 'auto', creativity: 'balanced', shots: 'auto',
        references: [], start_frame: null, end_frame: null },
      seed: idx + 42, width: 960, height: 540, frames: 96, duration_s: 4,
      video_url: '/demo/' + id + '.mp4', thumb_url: '/demo/' + id + '.jpg', resolution: '540p',
      error: null, created_at: stamp, finished_at: stamp, elapsed_s: 5, upscales: [],
    })
  })
}

export const mockClient: Client = {
  async getConfig() {
    return { ...DEFAULT_CONFIG, llm_ready: true, comfy_ready: true, gpu_ready: true }
  },
  async getHealth() {
    return { ok: true, comfy: true, llm: true, gpu: true }
  },
  async listJobs() {
    return [...jobs.values()].filter((j) => j.kind === 'draft').sort((a, b) => b.created_at.localeCompare(a.created_at)).map(clone)
  },
  async getJob(id) {
    const j = jobs.get(id)
    if (!j) throw new ApiError('Job not found', 404)
    return clone(j)
  },
  async generate(req) {
    validateGenerate(req)
    const [w, h] = sizeFor(req)
    const frames = snapFrames(req.duration_s, DEFAULT_CONFIG)
    const created: Job[] = []
    for (let t = 0; t < req.takes; t++) {
      const job: Job = {
        id: nextId('j'),
        kind: 'draft',
        parent_id: null,
        status: 'queued',
        progress: 0,
        stage: 'Queued',
        queue_position: t,
        params: clone(req),
        brief: null,
        seed: req.seed != null ? req.seed + t : Math.floor(Math.random() * 2 ** 31),
        width: w,
        height: h,
        frames,
        duration_s: frames / DEFAULT_CONFIG.fps,
        video_url: null,
        thumb_url: null,
        resolution: `${Math.min(w, h)}p`,
        error: null,
        created_at: new Date(Date.now() + t).toISOString(),
        finished_at: null,
        elapsed_s: 0,
        upscales: [],
      }
      jobs.set(job.id, job)
      created.push(clone(job))
      setTimeout(() => runDraft(job.id), t * 1500)
    }
    return created
  },
  async upscale(id, resolution) {
    const parent = jobs.get(id)
    if (!parent) throw new ApiError('Job not found', 404)
    const up: Job = {
      ...clone(parent),
      id: nextId('j'),
      kind: 'upscale',
      parent_id: id,
      status: 'queued',
      progress: 0,
      stage: 'Queued',
      resolution,
      video_url: null,
      upscales: [],
      created_at: nowIso(),
      finished_at: null,
    }
    jobs.set(up.id, up)
    emit({
      ...parent,
      upscales: [...parent.upscales.filter((u) => u.resolution !== resolution), { resolution, job_id: up.id, status: 'queued', progress: 0, video_url: null }],
    })
    runUpscale(up.id)
    return clone(up)
  },
  async cancel(id) {
    const j = jobs.get(id)
    if (!j) throw new ApiError('Job not found', 404)
    const next: Job = { ...j, status: 'cancelled', stage: null, finished_at: nowIso() }
    emit(next)
    return clone(next)
  },
  async remove(id) {
    jobs.delete(id)
  },
  async upload(file, onProgress) {
    return mockUpload(file, false, onProgress)
  },
  async listAssets(kind) {
    return [...uploads.values()]
      .filter((u): u is Asset => !!u.is_asset && !(u as Asset).deleted_at && (!kind || u.kind === kind))
      .sort((a, b) => (b.created_at ?? '').localeCompare(a.created_at ?? ''))
      .map(clone)
  },
  async uploadAsset(file, onProgress, _signal, name) {
    if (file.size > 500 * 2 ** 20) throw new ApiError('File is too large (max 500 MB).', 413)
    return (await mockUpload(file, true, onProgress, name)) as Asset
  },
  async renameAsset(id, name) {
    const a = getAsset(id)
    const clean = sanitizeName(name.trim().replace(/\s+/g, '-')).slice(0, NAME_MAX)
    if (!clean) throw new ApiError('Name must contain letters, digits, "-" or "_".', 400)
    a.name = clean
    await sleep(150)
    return clone(a) as Asset
  },
  async deleteAsset(id) {
    getAsset(id)
    await sleep(150)
    if (inUseByActiveJob(id))
      throw new ApiError('This asset is used by a queued or running generation. Wait for it to finish or cancel it, then try again.', 409)
    const a = uploads.get(id) as Asset
    a.deleted_at = new Date().toISOString()
    a.purge_at = new Date(Date.now() + 7 * 86400e3).toISOString()
  },
  async listTrash() {
    return [...uploads.values()].filter((u): u is Asset => !!u.is_asset && !!(u as Asset).deleted_at).map(clone)
  },
  async restoreAsset(id) {
    const a = getAsset(id) as Asset
    a.deleted_at = null
    a.purge_at = null
    return clone(a) as Asset
  },
  async purgeAsset(id) {
    getAsset(id)
    await sleep(150)
    uploads.delete(id)
  },
  async saveAsset(id) {
    const u = uploads.get(id)
    if (!u) throw new ApiError(`Upload ${id} not found`, 404)
    u.is_asset = true
    return clone(u) as Asset
  },
  async clip(req) {
    const src = uploads.get(req.source_id)
    if (!src) throw new ApiError(`Upload ${req.source_id} not found`, 404)
    if (src.kind === 'image') throw new ApiError('Only video or audio can be clipped.', 400)
    const len = req.end_s - req.start_s
    if (!(len >= CLIP_MIN_S - 1e-6 && len <= CLIP_MAX_S + 1e-6))
      throw new ApiError(`Clip length must be between ${CLIP_MIN_S} and ${CLIP_MAX_S} s (got ${len.toFixed(2)} s).`, 400)
    if (req.start_s < 0 || (src.duration_s != null && req.end_s > src.duration_s + DURATION_TOLERANCE_S))
      throw new ApiError('Clip range is outside the source media.', 400)
    await sleep(700 + Math.random() * 700)
    // Clips of clips point at the original so the media-fragment URL stays correct.
    const root = src.source_id && src.clip ? (uploads.get(src.source_id) ?? src) : src
    const offset = root === src ? 0 : (src.clip?.start_s ?? 0)
    const start = Math.round((req.start_s + offset) * 1000) / 1000
    const end = Math.round((req.end_s + offset) * 1000) / 1000
    const base = (src.name || nameFromFilename(src.filename) || src.kind).slice(0, NAME_MAX - 5)
    const ext = root.filename.split('.').pop() ?? (src.kind === 'audio' ? 'm4a' : 'mp4')
    const u: Upload = {
      id: nextId('u'),
      kind: src.kind,
      filename: `${base}-clip.${src.kind === 'audio' ? 'm4a' : ext}`,
      name: sanitizeName(req.name ?? '').slice(0, NAME_MAX) || `${base}-clip`,
      url: `${root.url.split('#')[0]}#t=${start},${end}`,
      thumb_url: root.thumb_url,
      width: root.width,
      height: root.height,
      duration_s: Math.round((end - start) * 1000) / 1000,
      size: root.size && root.duration_s ? Math.round((root.size * (end - start)) / root.duration_s) : null,
      is_asset: req.save_as_asset,
      source_id: root.id,
      clip: { start_s: start, end_s: end },
      created_at: nowIso(),
    }
    uploads.set(u.id, u)
    return clone(u)
  },
  subscribe(onMessage, onStatus) {
    listeners.add(onMessage)
    setTimeout(() => onStatus(true), 50)
    return () => {
      listeners.delete(onMessage)
    }
  },
}
