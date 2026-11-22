import { useCallback, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { AlertTriangle, Bot, Clapperboard, Layers, ListOrdered, Plus, RotateCcw, SlidersHorizontal, Users, type LucideIcon } from 'lucide-react'
import { cn } from '../lib/utils'
import type { CompileConflict } from './api'
import { ClipStrip } from './ClipStrip'
import { DirectorPanel } from './DirectorPanel'
import { Inspector } from './Inspector'
import { isLive } from './lib'
import { LibraryPanel, type PickAssets } from './LibraryPanel'
import { Preview, type PreviewMode } from './Preview'
import { NewProjectEmpty, ProjectBar } from './ProjectBar'
import { SceneEditor } from './SceneEditor'
import { ShotList } from './ShotList'
import { Timeline } from './Timeline'
import type { CutResolution } from './types'
import { useDirector } from './useDirector'
import { useStudio } from './useStudio'
import { Btn, ConfirmDialog, EmptyState, useIsMobile, type ConfirmRequest } from './ui'

/** Phone layout shows one section at a time; desktop shows everything. */
type Section = 'scene' | 'shots' | 'takes' | 'cast' | 'settings' | 'director'

const SECTIONS: Array<{ id: Section; label: string; icon: LucideIcon }> = [
  { id: 'scene', label: 'Scene', icon: Clapperboard },
  { id: 'shots', label: 'Shots', icon: ListOrdered },
  { id: 'takes', label: 'Takes', icon: Layers },
  { id: 'cast', label: 'Cast', icon: Users },
  { id: 'settings', label: 'Settings', icon: SlidersHorizontal },
  { id: 'director', label: 'Director', icon: Bot },
]

const SECTION_KEY = 'studio.section'
const DIRECTOR_KEY = 'studio.director'

function initialDirectorOpen(): boolean {
  try {
    return localStorage.getItem(DIRECTOR_KEY) === '1'
  } catch {
    return false
  }
}

function initialSection(): Section {
  try {
    const v = localStorage.getItem(SECTION_KEY)
    if (SECTIONS.some((s) => s.id === v)) return v as Section
  } catch {
    /* storage unavailable */
  }
  return 'scene'
}

export function StudioView({ active, onPickAssets }: { active: boolean; onPickAssets: PickAssets }) {
  const studio = useStudio()
  const isMobile = useIsMobile()
  const [sceneId, setSceneId] = useState<string | null>(null)
  const [clipId, setClipId] = useState<string | null>(null)
  const [previewMode, setPreviewMode] = useState<PreviewMode>('take')
  const [cutRes, setCutRes] = useState<CutResolution | null>(null)
  const [confirm, setConfirm] = useState<ConfirmRequest | null>(null)
  const [section, setSection] = useState<Section>(initialSection)
  const [shotsDirty, setShotsDirty] = useState(false)
  const [directorOpen, setDirectorOpen] = useState(initialDirectorOpen)
  const scrollBySection = useRef<Partial<Record<Section, number>>>({})

  const { bundle, projects } = studio
  const director = useDirector(bundle?.project.id ?? null)
  const directorNeedsYou = director.run?.status === 'needs_user'
  const toggleDirector = useCallback((open: boolean) => {
    setDirectorOpen(open)
    try {
      localStorage.setItem(DIRECTOR_KEY, open ? '1' : '0')
    } catch {
      /* storage unavailable */
    }
  }, [])
  const scenes = bundle?.scenes ?? []
  const scene = scenes.find((s) => s.id === sceneId) ?? scenes[0] ?? null
  const clip = scene?.clips.find((c) => c.id === clipId) ?? scene?.clips[0] ?? null
  const liveTakes = scene ? scene.clips.reduce((n, c) => n + c.takes.filter((t) => isLive(t.status)).length, 0) : 0

  useEffect(() => {
    setClipId(null)
    setCutRes(null)
  }, [scene?.id])

  const goTo = useCallback(
    (next: Section) => {
      if (next === section) {
        window.scrollTo({ top: 0, behavior: 'smooth' })
        return
      }
      scrollBySection.current[section] = window.scrollY
      setSection(next)
      try {
        localStorage.setItem(SECTION_KEY, next)
      } catch {
        /* storage unavailable */
      }
    },
    [section],
  )

  useLayoutEffect(() => {
    if (isMobile) window.scrollTo(0, scrollBySection.current[section] ?? 0)
  }, [section, isMobile])

  const selectClip = useCallback((id: string) => {
    setClipId(id)
    setPreviewMode('take')
  }, [])

  const openClip = useCallback(
    (id: string) => {
      selectClip(id)
      if (isMobile) goTo('takes')
    },
    [selectClip, isMobile, goTo],
  )

  /** Hides an element on phones unless one of `ids` is the active section. */
  const only = (...ids: Section[]) => (ids.includes(section) ? undefined : 'max-lg:hidden')

  const confirmOverwrite = useCallback(
    (c: CompileConflict) =>
      new Promise<boolean>((resolve) => {
        const labels = c.customClips.map((id) => {
          const i = scene?.clips.findIndex((x) => x.id === id) ?? -1
          return i >= 0 ? `c${i + 1}` : id
        })
        setConfirm({
          title: 'Overwrite hand-edited briefs?',
          body: (
            <>
              <p>{c.message}</p>
              {labels.length > 0 && <p className="mt-2 text-white/45">Custom briefs: {labels.join(', ')}</p>}
            </>
          ),
          confirmLabel: 'Recompile and overwrite',
          resolve: (ok) => {
            setConfirm(null)
            resolve(ok)
          },
        })
      }),
    [scene],
  )

  /** Runs `go` (switching scene or project) once unsaved shot-list edits are dealt with. */
  const leaveShots = useCallback(
    (go: () => void) => {
      if (!shotsDirty) return go()
      setConfirm({
        title: 'Discard unsaved shot edits?',
        body: <p>The shot list has changes you have not saved. Switching now throws them away.</p>,
        confirmLabel: 'Discard and switch',
        resolve: (ok) => {
          setConfirm(null)
          if (ok) {
            setShotsDirty(false)
            go()
          }
        },
      })
    },
    [shotsDirty],
  )

  useEffect(() => {
    if (!shotsDirty) return
    const warn = (e: BeforeUnloadEvent) => e.preventDefault()
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [shotsDirty])

  let center: ReactNode
  if (projects === null) {
    center = studio.projectsError ? (
      <EmptyState
        className={only('scene')}
        icon={<AlertTriangle className="size-4" />}
        title="Studio is unavailable"
        body={studio.projectsError}
        action={
          <Btn size="sm" icon={<RotateCcw className="size-3.5" />} onClick={studio.reload}>
            Retry
          </Btn>
        }
      />
    ) : (
      <div className={cn('space-y-3', only('scene'))} aria-busy="true" aria-label="Loading studio">
        <div className="skeleton-shimmer h-8 w-64 max-w-full rounded-lg" />
        <div className="skeleton-shimmer h-40 rounded-xl" />
        <div className="skeleton-shimmer aspect-video rounded-xl" />
      </div>
    )
  } else if (projects.length === 0 && !bundle) {
    center = (
      <div className={only('scene')}>
        <NewProjectEmpty studio={studio} />
      </div>
    )
  } else {
    center = (
      <>
        <div className={only('scene')}>
          <ProjectBar
            studio={studio}
            sceneId={scene?.id ?? null}
            onSelectScene={(id) => id !== scene?.id && leaveShots(() => setSceneId(id))}
            onOpenProject={(pid) => leaveShots(() => studio.openProject(pid))}
          />
        </div>
        {studio.optionsError && (
          <p className={cn('rounded-lg border border-amber-400/20 bg-amber-400/[0.06] px-2.5 py-1.5 text-[11.5px] text-amber-100/85', only('scene'))}>
            Studio options failed to load: {studio.optionsError}
          </p>
        )}
        {!bundle ? (
          studio.bundleError ? (
            <EmptyState
              className={only('scene')}
              icon={<AlertTriangle className="size-4" />}
              title="Could not open the project"
              body={studio.bundleError}
              action={
                <Btn size="sm" icon={<RotateCcw className="size-3.5" />} onClick={studio.reload}>
                  Retry
                </Btn>
              }
            />
          ) : (
            <div className={cn('skeleton-shimmer h-48 rounded-xl', only('scene'))} aria-busy="true" />
          )
        ) : !scene ? (
          <EmptyState
            className={only('scene')}
            icon={<Clapperboard className="size-4" />}
            title="No scenes yet"
            body="A scene is a prompt and a duration; it plans into shots and compiles into H3 clips."
            action={
              <Btn
                variant="primary"
                size="sm"
                icon={<Plus className="size-3.5" />}
                busy={studio.isBusy('scene:new')}
                onClick={async () => {
                  const s = await studio.createScene({ title: 'Scene 1' })
                  if (s) {
                    setSceneId(s.id)
                    goTo('scene')
                  }
                }}
              >
                Add scene
              </Btn>
            }
          />
        ) : (
          <>
            <div className={only('scene')}>
              <SceneEditor key={scene.id} studio={studio} scene={scene} confirmOverwrite={confirmOverwrite} onSelectClip={openClip} />
            </div>
            <div className={cn('mx-auto w-full max-w-[820px]', only('scene', 'takes'))}>
              <Preview scene={scene} clip={clip} mode={previewMode} onMode={setPreviewMode} cutRes={cutRes} onCutRes={setCutRes} />
            </div>
            <div className={only('scene', 'takes')}>
              <ClipStrip scene={scene} fps={studio.options?.fps ?? 24} clipId={clip?.id ?? null} onSelect={openClip} />
            </div>
            <div className={only('shots')}>
              <ShotList key={`shots-${scene.id}`} studio={studio} scene={scene} onDirtyChange={setShotsDirty} onOpenClip={openClip} />
            </div>
          </>
        )}
      </>
    )
  }

  const needsScene = !scene && (section === 'shots' || section === 'takes')

  return (
    <div className="flex flex-1 flex-col max-lg:pb-[calc(3.5rem+env(safe-area-inset-bottom))] lg:min-h-0">
      <div className="flex flex-1 flex-col lg:grid lg:min-h-0 lg:grid-cols-[264px_minmax(0,1fr)_340px]">
        <aside className={cn('scroll-thin bg-panel max-lg:bg-transparent lg:overflow-y-auto lg:border-r lg:border-white/[0.06]', only('cast'))} aria-label="Library">
          <LibraryPanel studio={studio} onPickAssets={onPickAssets} />
        </aside>
        <main className={cn('scroll-thin min-w-0 space-y-4 px-3 py-3 sm:px-4 lg:overflow-y-auto', only('scene', 'shots', 'takes'))} aria-label="Scene">
          {needsScene ? (
            <div className="lg:hidden">
              <EmptyState
                icon={<Clapperboard className="size-4" />}
                title="No scene open"
                body="Open a project and add a scene first."
                action={
                  <Btn size="sm" onClick={() => goTo('scene')}>
                    Go to Scene
                  </Btn>
                }
              />
            </div>
          ) : null}
          {center}
        </main>
        <aside className={cn('scroll-thin bg-panel max-lg:bg-transparent lg:overflow-y-auto lg:border-l lg:border-white/[0.06]', only('settings'))} aria-label="Inspector">
          {!bundle && section === 'settings' && (
            <div className="p-3 lg:hidden">
              <EmptyState icon={<SlidersHorizontal className="size-4" />} title="No project open" body="Settings apply to the open project, scene and clip." />
            </div>
          )}
          <Inspector studio={studio} scene={scene} clip={clip} onSelectClip={openClip} />
        </aside>
      </div>
      {section === 'director' && (
        <DirectorPanel director={director} className="h-[calc(100dvh-3.5rem-var(--footer-h)-3.5rem)] lg:hidden" />
      )}
      {bundle && (
        <>
          {directorOpen ? (
            <DirectorPanel
              director={director}
              onClose={() => toggleDirector(false)}
              className="fixed top-14 right-0 bottom-(--footer-h) z-[60] hidden w-[400px] border-l border-white/[0.08] shadow-2xl shadow-black/50 lg:flex"
            />
          ) : (
            <button
              type="button"
              onClick={() => toggleDirector(true)}
              className="fixed right-4 bottom-[calc(var(--footer-h)+1rem)] z-[55] hidden items-center gap-1.5 rounded-full border border-accent/40 bg-ink/90 px-3.5 py-2 text-[12.5px] font-medium text-accent shadow-lg shadow-black/40 backdrop-blur hover:bg-accent/10 lg:flex"
            >
              <Bot className="size-4" />
              Director
              {(director.active || directorNeedsYou) && (
                <span className={cn('size-2 rounded-full', directorNeedsYou ? 'bg-amber-300' : 'animate-pulse bg-accent')} aria-label={directorNeedsYou ? 'needs you' : 'working'} />
              )}
            </button>
          )}
        </>
      )}
      {scene && (
        <div
          className={cn(
            'scroll-thin shrink-0 border-t border-white/[0.06] bg-panel px-3 py-2.5 max-lg:border-t-0 max-lg:bg-transparent max-lg:pt-0 max-lg:pb-4 sm:px-4 lg:max-h-[38vh] lg:overflow-y-auto',
            only('takes'),
          )}
          aria-label="Timeline"
        >
          <Timeline studio={studio} scene={scene} clip={clip} active={active} onSelectClip={selectClip} />
        </div>
      )}

      <nav
        aria-label="Studio sections"
        className="fixed inset-x-0 bottom-7 z-30 border-t border-white/[0.06] bg-ink/90 pb-[env(safe-area-inset-bottom)] backdrop-blur-xl lg:hidden"
      >
        <div className="mx-auto flex max-w-xl">
          {SECTIONS.map(({ id, label, icon: Icon }) => {
            const on = id === section
            const badge =
              id === 'takes' && liveTakes > 0 ? (
                <span className="absolute -top-1.5 -right-2.5 flex h-4 min-w-4 items-center justify-center rounded-full bg-accent px-1 text-[9.5px] font-bold text-accent-ink tabular-nums" aria-label={`${liveTakes} rendering`}>
                  {liveTakes}
                </span>
              ) : id === 'shots' && shotsDirty ? (
                <span className="absolute -top-0.5 -right-1 size-2 rounded-full bg-amber-300 ring-2 ring-ink" aria-label="unsaved changes" />
              ) : id === 'director' && (directorNeedsYou || director.active) ? (
                <span className={cn('absolute -top-0.5 -right-1 size-2 rounded-full ring-2 ring-ink', directorNeedsYou ? 'bg-amber-300' : 'bg-accent')} aria-label={directorNeedsYou ? 'needs you' : 'working'} />
              ) : null
            return (
              <button
                key={id}
                type="button"
                data-section={id}
                aria-current={on ? 'page' : undefined}
                onClick={() => goTo(id)}
                className={cn('relative flex h-14 flex-1 flex-col items-center justify-center gap-1 text-[11px] font-medium transition', on ? 'text-accent' : 'text-white/45 active:text-white/80')}
              >
                {on && <span className="absolute inset-x-4 top-0 h-0.5 rounded-full bg-accent" aria-hidden />}
                <span className="relative">
                  <Icon className="size-5" />
                  {badge}
                </span>
                {label}
              </button>
            )
          })}
        </div>
      </nav>
      {confirm && <ConfirmDialog request={confirm} />}
    </div>
  )
}
