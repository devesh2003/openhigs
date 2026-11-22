import { useCallback, useEffect, useRef, useState } from 'react'
import { api, ApiError, type Job, type UpscaleEntry, type UpscaleResolution } from '../api'
import { useToast } from '../components/Toast'
import {
  compileConflict,
  studioApi,
  type ClipPatch,
  type CompileConflict,
  type PlanMethod,
  type ProjectPatch,
  type ScenePatch,
  type SubjectInput,
  type SubjectPatch,
} from './api'
import type { Clip, CutResolution, Estimate, ProjectBundle, ProjectSummary, Scene, StudioOptions, Subject, Take } from './types'

const PROJECT_KEY = 'h3studio.cine.project'
const REFETCH_MS = 300

const errMsg = (e: unknown, fallback: string) => (e instanceof Error && e.message ? e.message : fallback)

function readProjectId(): string | null {
  try {
    const fromUrl = new URLSearchParams(window.location.search).get('project')?.trim()
    if (fromUrl) {
      localStorage.setItem(PROJECT_KEY, fromUrl)
      return fromUrl
    }
    return localStorage.getItem(PROJECT_KEY)
  } catch {
    return null
  }
}

function writeProjectId(pid: string | null) {
  try {
    if (pid) localStorage.setItem(PROJECT_KEY, pid)
    else localStorage.removeItem(PROJECT_KEY)
    const url = new URL(window.location.href)
    if (url.hash === '#studio' || url.searchParams.has('project')) {
      if (pid) url.searchParams.set('project', pid)
      else url.searchParams.delete('project')
      window.history.replaceState(null, '', `${url.pathname}${url.search}${url.hash}`)
    }
  } catch {
    /* storage unavailable */
  }
}

function toUpscaleEntry(job: Job): UpscaleEntry | null {
  if (job.resolution !== '1080p' && job.resolution !== '2k') return null
  return { resolution: job.resolution as UpscaleResolution, job_id: job.id, status: job.status, progress: job.progress, video_url: job.video_url }
}

function withUpscale(take: Take, job: Job): Take {
  const entry = toUpscaleEntry(job)
  if (!entry) return take
  const list = take.upscales ?? []
  const idx = list.findIndex((u) => u.job_id === entry.job_id)
  const upscales = idx >= 0 ? list.map((u, i) => (i === idx ? { ...u, ...entry } : u)) : [...list.filter((u) => u.resolution !== entry.resolution), entry]
  return { ...take, upscales }
}

function mergeTakeIntoClip(clip: Clip, job: Job): Clip | null {
  const idx = clip.takes.findIndex((t) => t.id === job.id)
  if (idx < 0 && job.clip_id !== clip.id) return null
  const takes = clip.takes.slice()
  if (idx >= 0) takes[idx] = { ...takes[idx], ...job, upscales: job.upscales ?? takes[idx].upscales } as Take
  else takes.push({ ...job, upscales: job.upscales ?? [] } as Take)
  const status = job.status === 'running' && clip.status !== 'error' ? 'rendering' : clip.status
  return { ...clip, takes, status }
}

/** Live websocket progress for a studio take (or a master of one) merged into the open bundle. */
function mergeJob(bundle: ProjectBundle, job: Job): ProjectBundle {
  const upscale = job.kind === 'upscale'
  let changed = false
  const scenes = bundle.scenes.map((scene) => {
    let touched = false
    const clips = scene.clips.map((clip) => {
      if (upscale) {
        const i = clip.takes.findIndex((t) => t.id === job.parent_id)
        if (i < 0) return clip
        touched = true
        const takes = clip.takes.slice()
        takes[i] = withUpscale(takes[i], job)
        return { ...clip, takes }
      }
      const next = mergeTakeIntoClip(clip, job)
      if (!next) return clip
      touched = true
      return next
    })
    if (!touched) return scene
    changed = true
    return { ...scene, clips }
  })
  return changed ? { ...bundle, scenes } : bundle
}

function summaryOf(b: ProjectBundle): ProjectSummary {
  return { id: b.project.id, name: b.project.name, updated_at: b.project.updated_at, scenes: b.scenes.length }
}

export function useStudio() {
  const notify = useToast()
  const [options, setOptions] = useState<StudioOptions | null>(null)
  const [optionsError, setOptionsError] = useState<string | null>(null)
  const [projects, setProjects] = useState<ProjectSummary[] | null>(null)
  const [projectsError, setProjectsError] = useState<string | null>(null)
  const [projectId, setProjectIdState] = useState<string | null>(readProjectId)
  const [bundle, setBundle] = useState<ProjectBundle | null>(null)
  const [bundleError, setBundleError] = useState<string | null>(null)
  const [busy, setBusy] = useState<Record<string, number>>({})
  const [estimates, setEstimates] = useState<Record<string, Estimate>>({})
  const [connected, setConnected] = useState(false)

  const bundleRef = useRef(bundle)
  bundleRef.current = bundle
  const projectsRef = useRef(projects)
  projectsRef.current = projects
  const projectRef = useRef(projectId)
  projectRef.current = projectId
  const mutSeq = useRef(0)
  const loadSeq = useRef(0)
  const refetchTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const listTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)

  const setProjectId = useCallback((pid: string | null) => {
    projectRef.current = pid
    writeProjectId(pid)
    setProjectIdState(pid)
  }, [])

  const loadOptions = useCallback(async () => {
    try {
      setOptions(await studioApi.options())
      setOptionsError(null)
    } catch (e) {
      setOptionsError(errMsg(e, 'Could not load studio options'))
    }
  }, [])

  const loadProjects = useCallback(async () => {
    try {
      const list = await studioApi.listProjects()
      setProjects(list)
      setProjectsError(null)
      const current = projectRef.current
      if (!current || !list.some((p) => p.id === current)) setProjectId(list[0]?.id ?? null)
    } catch (e) {
      setProjectsError(errMsg(e, 'Could not load projects'))
    }
  }, [setProjectId])

  const syncSummary = useCallback((b: ProjectBundle) => {
    setProjects((list) => {
      if (!list) return list
      const s = summaryOf(b)
      return list.some((p) => p.id === s.id) ? list.map((p) => (p.id === s.id ? s : p)) : [s, ...list]
    })
  }, [])

  const scheduleRefetchRef = useRef<() => void>(() => {})

  const loadBundle = useCallback(
    async (pid: string) => {
      const seq = ++loadSeq.current
      const mut = mutSeq.current
      try {
        const b = await studioApi.getProject(pid)
        if (seq !== loadSeq.current || projectRef.current !== pid) return
        // A mutation landed while this was in flight; its response is newer, so fetch again.
        if (mut !== mutSeq.current) {
          scheduleRefetchRef.current()
          return
        }
        setBundle(b)
        setBundleError(null)
        syncSummary(b)
      } catch (e) {
        if (seq !== loadSeq.current || projectRef.current !== pid) return
        if (e instanceof ApiError && e.status === 404) {
          const rest = projectsRef.current?.filter((p) => p.id !== pid) ?? null
          setProjects(rest)
          setBundle(null)
          setProjectId(rest?.[0]?.id ?? null)
          return
        }
        setBundleError(errMsg(e, 'Could not load the project'))
      }
    },
    [setProjectId, syncSummary],
  )

  const scheduleRefetch = useCallback(() => {
    if (refetchTimer.current) clearTimeout(refetchTimer.current)
    refetchTimer.current = setTimeout(() => {
      const pid = projectRef.current
      if (pid) void loadBundle(pid)
    }, REFETCH_MS)
  }, [loadBundle])
  scheduleRefetchRef.current = scheduleRefetch

  const scheduleListRefresh = useCallback(() => {
    if (listTimer.current) clearTimeout(listTimer.current)
    listTimer.current = setTimeout(() => void loadProjects(), 1000)
  }, [loadProjects])

  useEffect(() => {
    void loadOptions()
    void loadProjects()
  }, [loadOptions, loadProjects])

  useEffect(() => {
    if (!projectId) {
      setBundle(null)
      return
    }
    if (bundleRef.current?.project.id !== projectId) setBundle(null)
    setBundleError(null)
    void loadBundle(projectId)
  }, [projectId, loadBundle])

  useEffect(() => {
    let first = true
    const unsubscribe = api.subscribe(
      (msg) => {
        if (msg.type === 'studio') {
          if (msg.project_id === projectRef.current) scheduleRefetch()
          else scheduleListRefresh()
        } else if (msg.type === 'job' && msg.job.scope === 'studio') {
          const job = msg.job
          setBundle((b) => (b ? mergeJob(b, job) : b))
        }
      },
      (ok) => {
        setConnected(ok)
        if (ok && !first) {
          scheduleRefetch()
          scheduleListRefresh()
        }
        if (ok) first = false
      },
    )
    return () => {
      unsubscribe()
      if (refetchTimer.current) clearTimeout(refetchTimer.current)
      if (listTimer.current) clearTimeout(listTimer.current)
    }
  }, [scheduleRefetch, scheduleListRefresh])

  /* ------------------------------------------------------------ state appliers */
  const applyBundle = useCallback(
    (b: ProjectBundle) => {
      if (b.project.id === projectRef.current) setBundle(b)
      syncSummary(b)
    },
    [syncSummary],
  )

  const applyScene = useCallback((scene: Scene) => {
    setBundle((b) => {
      if (!b || (scene.project_id && scene.project_id !== b.project.id)) return b
      const exists = b.scenes.some((s) => s.id === scene.id)
      const scenes = exists ? b.scenes.map((s) => (s.id === scene.id ? scene : s)) : [...b.scenes, scene].sort((x, y) => x.idx - y.idx)
      return { ...b, scenes }
    })
  }, [])

  const applySubject = useCallback((subject: Subject) => {
    setBundle((b) => {
      if (!b || (subject.project_id && subject.project_id !== b.project.id)) return b
      const exists = b.subjects.some((s) => s.id === subject.id)
      return { ...b, subjects: exists ? b.subjects.map((s) => (s.id === subject.id ? subject : s)) : [...b.subjects, subject] }
    })
  }, [])

  /** Runs one API action: tracks it as busy under `key`, bumps the mutation counter, toasts errors. */
  const run = useCallback(
    async <T>(key: string, fallback: string, fn: () => Promise<T>): Promise<T | undefined> => {
      setBusy((b) => ({ ...b, [key]: (b[key] ?? 0) + 1 }))
      try {
        const result = await fn()
        mutSeq.current++
        return result
      } catch (e) {
        notify(errMsg(e, fallback), 'error')
        return undefined
      } finally {
        setBusy((b) => {
          const next = { ...b }
          const n = (next[key] ?? 1) - 1
          if (n <= 0) delete next[key]
          else next[key] = n
          return next
        })
      }
    },
    [notify],
  )

  const isBusy = useCallback((key: string) => (busy[key] ?? 0) > 0, [busy])

  const sceneAction = useCallback(
    async (key: string, fallback: string, fn: () => Promise<Scene>, success?: (s: Scene) => string) => {
      const scene = await run(key, fallback, fn)
      if (scene) {
        applyScene(scene)
        if (success) notify(success(scene), 'success')
      }
      return scene
    },
    [run, applyScene, notify],
  )

  /* ------------------------------------------------------------ projects */
  const openProject = useCallback((pid: string | null) => setProjectId(pid), [setProjectId])

  const createProject = useCallback(
    async (name: string) => {
      const b = await run('project:new', 'Could not create the project', () => studioApi.createProject(name))
      if (!b) return
      setProjects((list) => [summaryOf(b), ...(list ?? []).filter((p) => p.id !== b.project.id)])
      setProjectId(b.project.id)
      setBundle(b)
      notify(`Project “${b.project.name}” created`, 'success')
    },
    [run, setProjectId, notify],
  )

  const patchProject = useCallback(
    async (body: ProjectPatch, key = 'project') => {
      const pid = projectRef.current
      if (!pid) return
      const b = await run(key, 'Could not update the project', () => studioApi.patchProject(pid, body))
      if (b) applyBundle(b)
    },
    [run, applyBundle],
  )

  const deleteProject = useCallback(
    async (pid: string) => {
      const ok = await run('project:delete', 'Could not delete the project', () => studioApi.deleteProject(pid))
      if (!ok) return
      const rest = projectsRef.current?.filter((p) => p.id !== pid) ?? null
      setProjects(rest)
      if (projectRef.current === pid) {
        setBundle(null)
        setProjectId(rest?.[0]?.id ?? null)
      }
      notify('Project deleted', 'success')
    },
    [run, setProjectId, notify],
  )

  /* ------------------------------------------------------------ subjects */
  const createSubject = useCallback(
    async (input: SubjectInput) => {
      const pid = projectRef.current
      if (!pid) return undefined
      const s = await run('subject:new', 'Could not add the subject', () => studioApi.createSubject(pid, input))
      if (s) {
        applySubject(s)
        notify(`@${s.handle} added`, 'success')
      }
      return s
    },
    [run, applySubject, notify],
  )

  const updateSubject = useCallback(
    async (sid: string, patch: SubjectPatch) => {
      const s = await run(`subject:${sid}`, 'Could not update the subject', () => studioApi.patchSubject(sid, patch))
      if (s) applySubject(s)
      return s
    },
    [run, applySubject],
  )

  const describeSubject = useCallback(
    async (sid: string) => {
      const s = await run(`describe:${sid}`, 'Could not generate description from attached images', () => studioApi.describeSubject(sid))
      if (s) {
        applySubject(s)
        scheduleRefetch()
        notify(`Description generated for @${s.handle}`, 'success')
      }
      return s
    },
    [run, applySubject, scheduleRefetch, notify],
  )

  const addSubjectAssets = useCallback(
    async (sid: string, ids: string[]) => {
      const subject = bundleRef.current?.subjects.find((s) => s.id === sid)
      if (!subject) return
      const assets = [...subject.assets, ...ids.filter((i) => !subject.assets.includes(i))]
      if (assets.length !== subject.assets.length) await updateSubject(sid, { assets })
    },
    [updateSubject],
  )

  const removeSubjectAsset = useCallback(
    async (sid: string, uploadId: string) => {
      const subject = bundleRef.current?.subjects.find((s) => s.id === sid)
      if (subject) await updateSubject(sid, { assets: subject.assets.filter((a) => a !== uploadId) })
    },
    [updateSubject],
  )

  const deleteSubject = useCallback(
    async (sid: string) => {
      const ok = await run(`subject:${sid}`, 'Could not delete the subject', () => studioApi.deleteSubject(sid))
      if (ok) setBundle((b) => (b ? { ...b, subjects: b.subjects.filter((s) => s.id !== sid) } : b))
    },
    [run],
  )

  /* ------------------------------------------------------------ scenes */
  const createScene = useCallback(
    async (body: { title?: string; prompt?: string; durationS?: number } = {}) => {
      const pid = projectRef.current
      if (!pid) return undefined
      return sceneAction('scene:new', 'Could not add the scene', () => studioApi.createScene(pid, body))
    },
    [sceneAction],
  )

  const patchScene = useCallback(
    (sceneId: string, body: ScenePatch, key = `scene:${sceneId}`) =>
      sceneAction(key, 'Could not update the scene', () => studioApi.patchScene(sceneId, body)),
    [sceneAction],
  )

  const deleteScene = useCallback(
    async (sceneId: string) => {
      const ok = await run(`scene:${sceneId}`, 'Could not delete the scene', () => studioApi.deleteScene(sceneId))
      if (ok) setBundle((b) => (b ? { ...b, scenes: b.scenes.filter((s) => s.id !== sceneId) } : b))
    },
    [run],
  )

  const reorderScenes = useCallback(
    async (ids: string[]) => {
      const pid = projectRef.current
      if (!pid) return
      const b = await run('scene:reorder', 'Could not reorder scenes', () => studioApi.reorderScenes(pid, ids))
      if (b) applyBundle(b)
    },
    [run, applyBundle],
  )

  const planScene = useCallback(
    (sceneId: string, method: PlanMethod, force = false) =>
      sceneAction(
        `plan:${sceneId}`,
        'Could not plan shots',
        () => studioApi.planScene(sceneId, { method, force }),
        (s) => `Shots planned · ${s.shots.length} shot${s.shots.length === 1 ? '' : 's'}`,
      ),
    [sceneAction],
  )

  /** Compiles clips and briefs; on a custom-brief conflict asks `confirmOverwrite` before retrying. */
  const compileScene = useCallback(
    async (sceneId: string, confirmOverwrite: (c: CompileConflict) => Promise<boolean>) => {
      const scene = await run(`compile:${sceneId}`, 'Could not compile the scene', async () => {
        try {
          return await studioApi.compileScene(sceneId)
        } catch (e) {
          const conflict = compileConflict(e)
          if (!conflict) throw e
          if (!(await confirmOverwrite(conflict))) return null
          return studioApi.compileScene(sceneId, { overwriteCustom: true })
        }
      })
      if (scene === null) notify('Compile cancelled · hand-edited briefs kept')
      else if (scene) {
        applyScene(scene)
        notify(`Scene compiled · ${scene.clips.length} clip${scene.clips.length === 1 ? '' : 's'}`, 'success')
      }
      return scene ?? undefined
    },
    [run, applyScene, notify],
  )

  const estimateScene = useCallback(
    async (sceneId: string) => {
      const est = await run(`estimate:${sceneId}`, 'Could not estimate the render', () => studioApi.estimateScene(sceneId))
      if (est) setEstimates((m) => ({ ...m, [sceneId]: est }))
      return est
    },
    [run],
  )

  const renderScene = useCallback(
    (sceneId: string, body: { clipIds?: string[]; takes?: number }) =>
      sceneAction(`render:${sceneId}`, 'Could not start the render', () => studioApi.renderScene(sceneId, body), () => 'Render queued'),
    [sceneAction],
  )

  const stitchScene = useCallback(
    (sceneId: string, resolution: CutResolution) =>
      sceneAction(`stitch:${sceneId}`, 'Could not stitch the scene', () => studioApi.stitchScene(sceneId, resolution), () => 'Stitching scene cut…'),
    [sceneAction],
  )

  /* ------------------------------------------------------------ clips and takes */
  const patchClip = useCallback(
    (clipId: string, body: ClipPatch, key = `clip:${clipId}`) =>
      sceneAction(key, 'Could not update the clip', () => studioApi.patchClip(clipId, body)),
    [sceneAction],
  )

  /** Optimistic take pick so number-key selection feels instant. */
  const selectTake = useCallback(
    (clipId: string, takeId: string) => {
      setBundle((b) =>
        b
          ? {
              ...b,
              scenes: b.scenes.map((s) =>
                s.clips.some((c) => c.id === clipId)
                  ? { ...s, clips: s.clips.map((c) => (c.id === clipId ? { ...c, selectedTake: takeId } : c)) }
                  : s,
              ),
            }
          : b,
      )
      return patchClip(clipId, { selectedTake: takeId }, `pick:${clipId}`).then((scene) => {
        if (!scene) scheduleRefetch()
        return scene
      })
    },
    [patchClip, scheduleRefetch],
  )

  const renderClip = useCallback(
    (clipId: string, takes?: number) =>
      sceneAction(`clip:${clipId}`, 'Could not start the render', () => studioApi.renderClip(clipId, takes), () => 'Clip render queued'),
    [sceneAction],
  )

  const deleteClip = useCallback(
    (clipId: string) => sceneAction(`clip:${clipId}`, 'Could not delete the clip', () => studioApi.deleteClip(clipId), () => 'Clip removed'),
    [sceneAction],
  )

  const addSequel = useCallback(
    (takeId: string, body: { prompt?: string; seconds?: number }) =>
      sceneAction(`take:${takeId}`, 'Could not add a sequel', () => studioApi.sequel(takeId, body), () => 'Sequel added'),
    [sceneAction],
  )

  const addPrequel = useCallback(
    (takeId: string, body: { prompt?: string; seconds?: number }) =>
      sceneAction(`take:${takeId}`, 'Could not add a prequel', () => studioApi.prequel(takeId, body), () => 'Prequel added'),
    [sceneAction],
  )

  const masterTake = useCallback(
    (takeId: string, resolution: '1080p' | '2k') =>
      sceneAction(`take:${takeId}`, 'Could not start the master', () => studioApi.master(takeId, resolution), () =>
        `Mastering to ${resolution === '2k' ? '2K' : resolution}…`,
      ),
    [sceneAction],
  )

  const cancelTake = useCallback(
    (takeId: string) => sceneAction(`take:${takeId}`, 'Could not cancel the take', () => studioApi.cancelTake(takeId)),
    [sceneAction],
  )

  const deleteTake = useCallback(
    (takeId: string) => sceneAction(`take:${takeId}`, 'Could not delete the take', () => studioApi.deleteTake(takeId)),
    [sceneAction],
  )

  return {
    options,
    optionsError,
    projects,
    projectsError,
    projectId,
    bundle,
    bundleError,
    estimates,
    connected,
    isBusy,
    reload: () => {
      void loadOptions()
      void loadProjects()
      if (projectRef.current) void loadBundle(projectRef.current)
    },
    openProject,
    createProject,
    patchProject,
    deleteProject,
    createSubject,
    updateSubject,
    describeSubject,
    addSubjectAssets,
    removeSubjectAsset,
    deleteSubject,
    createScene,
    patchScene,
    deleteScene,
    reorderScenes,
    planScene,
    compileScene,
    estimateScene,
    renderScene,
    stitchScene,
    patchClip,
    selectTake,
    renderClip,
    deleteClip,
    addSequel,
    addPrequel,
    masterTake,
    cancelTake,
    deleteTake,
  }
}

export type StudioApi = ReturnType<typeof useStudio>
