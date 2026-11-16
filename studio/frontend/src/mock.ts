/* In-browser mock backend, enabled with `?mock=1`. Never loaded otherwise. */
import {
  DEFAULT_CONFIG,
  ApiError,
  type Client,
  type GenerateRequest,
  type Job,
  type Upload,
  type UploadKind,
  type WsMessage,
} from './api'
import { snapFrames } from './lib/utils'

const listeners = new Set<(msg: WsMessage) => void>()
const jobs = new Map<string, Job>()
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
  return 'image'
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
    const kind = kindOf(file)
    for (let p = 0; p <= 1; p += 0.25) {
      onProgress?.(p)
      await new Promise((r) => setTimeout(r, 120))
    }
    const url = URL.createObjectURL(file)
    let duration: number | null = null
    if (kind !== 'image') {
      duration = await new Promise<number | null>((resolve) => {
        const el = document.createElement(kind === 'audio' ? 'audio' : 'video')
        el.preload = 'metadata'
        el.onloadedmetadata = () => resolve(Number.isFinite(el.duration) ? el.duration : null)
        el.onerror = () => resolve(null)
        el.src = url
      })
    }
    const u: Upload = {
      id: nextId('u'),
      kind,
      filename: file.name,
      url,
      thumb_url: kind === 'image' ? url : null,
      width: null,
      height: null,
      duration_s: duration,
    }
    return u
  },
  subscribe(onMessage, onStatus) {
    listeners.add(onMessage)
    setTimeout(() => onStatus(true), 50)
    return () => {
      listeners.delete(onMessage)
    }
  },
}
