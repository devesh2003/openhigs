import { useState } from 'react'
import { ChevronLeft, ChevronRight, FolderPlus, Pencil, Plus, X } from 'lucide-react'
import { cn } from '../lib/utils'
import { countOf, sec } from './lib'
import type { Scene } from './types'
import type { StudioApi } from './useStudio'
import { Btn, ConfirmDelete, inputCls, Select } from './ui'

type SceneState = 'draft' | 'compiled' | 'rendering' | 'rendered' | 'cut' | 'error'

function sceneState(scene: Scene): SceneState {
  const clips = scene.clips
  if (clips.some((c) => c.status === 'rendering' || c.status === 'queued' || c.status === 'waiting')) return 'rendering'
  if (Object.values(scene.cuts).some((c) => c?.status === 'running')) return 'rendering'
  if (Object.values(scene.cuts).some((c) => c?.status === 'done')) return 'cut'
  if (clips.some((c) => c.status === 'error')) return 'error'
  if (clips.length && clips.every((c) => c.status === 'done')) return 'rendered'
  return scene.compiled ? 'compiled' : 'draft'
}

const STATE_DOT: Record<SceneState, { cls: string; label: string }> = {
  draft: { cls: 'bg-white/20', label: 'Draft' },
  compiled: { cls: 'bg-white/50', label: 'Compiled' },
  rendering: { cls: 'bg-amber-300 animate-pulse', label: 'Rendering' },
  rendered: { cls: 'bg-emerald-300', label: 'All clips rendered' },
  cut: { cls: 'bg-accent', label: 'Scene cut ready' },
  error: { cls: 'bg-rose-400', label: 'A clip failed' },
}

function NewProjectForm({ studio, onDone }: { studio: StudioApi; onDone?: () => void }) {
  const [name, setName] = useState('')
  return (
    <form
      className="flex items-center gap-1.5 max-lg:w-full"
      onSubmit={(e) => {
        e.preventDefault()
        if (!name.trim()) return
        void studio.createProject(name.trim()).then(() => {
          setName('')
          onDone?.()
        })
      }}
    >
      <input autoFocus value={name} onChange={(e) => setName(e.target.value)} placeholder="Project name" aria-label="Project name" className={cn(inputCls, 'w-48 max-lg:w-auto max-lg:flex-1')} />
      <Btn type="submit" variant="primary" busy={studio.isBusy('project:new')} disabled={!name.trim()}>
        Create
      </Btn>
      {onDone && (
        <Btn variant="ghost" onClick={onDone} aria-label="Cancel">
          <X className="size-3.5" />
        </Btn>
      )}
    </form>
  )
}

export function NewProjectEmpty({ studio }: { studio: StudioApi }) {
  return (
    <div className="flex flex-col items-center gap-3 rounded-2xl border border-dashed border-white/[0.1] bg-white/[0.015] px-6 py-12 text-center">
      <span className="flex size-11 items-center justify-center rounded-2xl bg-white/[0.06] text-white/60">
        <FolderPlus className="size-5" />
      </span>
      <div>
        <p className="text-[14px] font-medium text-white/85">Start a cinematic project</p>
        <p className="mt-1 max-w-sm text-[12px] leading-relaxed text-white/40">
          A project holds your cast and products, a film look, and scenes that compile into H3 clips.
        </p>
      </div>
      <NewProjectForm studio={studio} />
    </div>
  )
}

export function ProjectBar({
  studio,
  sceneId,
  onSelectScene,
  onOpenProject,
}: {
  studio: StudioApi
  sceneId: string | null
  onSelectScene: (id: string) => void
  onOpenProject?: (pid: string | null) => void
}) {
  const { bundle, projects } = studio
  const [creating, setCreating] = useState(false)
  const [renaming, setRenaming] = useState(false)
  const [name, setName] = useState('')
  const scenes = bundle?.scenes ?? []
  const selIdx = scenes.findIndex((s) => s.id === sceneId)

  const move = (dir: -1 | 1) => {
    const j = selIdx + dir
    if (selIdx < 0 || j < 0 || j >= scenes.length) return
    const ids = scenes.map((s) => s.id)
    ;[ids[selIdx], ids[j]] = [ids[j], ids[selIdx]]
    void studio.reorderScenes(ids)
  }

  const addScene = async () => {
    const scene = await studio.createScene({ title: `Scene ${scenes.length + 1}` })
    if (scene) onSelectScene(scene.id)
  }

  return (
    <div className="space-y-2.5">
      <div className="flex flex-wrap items-center gap-2">
        {creating ? (
          <NewProjectForm studio={studio} onDone={() => setCreating(false)} />
        ) : renaming && bundle ? (
          <form
            className="flex items-center gap-1.5 max-lg:w-full"
            onSubmit={(e) => {
              e.preventDefault()
              if (name.trim() && name.trim() !== bundle.project.name) void studio.patchProject({ name: name.trim() })
              setRenaming(false)
            }}
          >
            <input autoFocus value={name} onChange={(e) => setName(e.target.value)} aria-label="Project name" className={cn(inputCls, 'w-56 max-lg:w-auto max-lg:flex-1')} />
            <Btn type="submit" variant="primary">
              Save
            </Btn>
            <Btn variant="ghost" onClick={() => setRenaming(false)} aria-label="Cancel">
              <X className="size-3.5" />
            </Btn>
          </form>
        ) : (
          <>
            <Select
              ariaLabel="Project"
              className="w-56 font-medium max-lg:w-auto max-lg:flex-1"
              value={studio.projectId ?? ''}
              options={(projects ?? []).map((p) => ({ value: p.id, label: `${p.name} · ${p.scenes} scene${p.scenes === 1 ? '' : 's'}` }))}
              onChange={(v) => (onOpenProject ?? studio.openProject)(v || null)}
            />
            {bundle && (
              <Btn
                variant="ghost"
                aria-label="Rename project"
                title="Rename project"
                onClick={() => {
                  setName(bundle.project.name)
                  setRenaming(true)
                }}
              >
                <Pencil className="size-3.5" />
              </Btn>
            )}
            <Btn variant="ghost" icon={<FolderPlus className="size-3.5" />} aria-label="New project" onClick={() => setCreating(true)}>
              <span className="max-sm:hidden">New project</span>
            </Btn>
            {bundle && (
              <span className="ml-auto max-lg:ml-0 max-lg:[&>button]:h-10 max-lg:[&>button]:min-w-10">
                <ConfirmDelete
                  title={`Delete “${bundle.project.name}”?`}
                  body={`Its ${countOf(bundle.scenes.length, 'scene')}, ${countOf(bundle.scenes.reduce((n, sc) => n + sc.clips.reduce((m, c) => m + c.takes.length, 0), 0), 'take')}, cuts, masters and cast are deleted for good. This cannot be undone.`}
                  onConfirm={() => void studio.deleteProject(bundle.project.id)}
                />
              </span>
            )}
          </>
        )}
      </div>

      {bundle && (
        <div className="flex items-center gap-1.5">
          <span className="text-[11px] font-semibold tracking-[0.08em] text-white/35 uppercase max-sm:hidden">Scenes</span>
          <div className="scroll-thin flex min-w-0 flex-1 items-center gap-1.5 overflow-x-auto pb-0.5">
            {scenes.map((s, i) => {
              const st = STATE_DOT[sceneState(s)]
              const active = s.id === sceneId
              return (
                <button
                  key={s.id}
                  type="button"
                  onClick={() => onSelectScene(s.id)}
                  aria-pressed={active}
                  title={`${s.title || `Scene ${i + 1}`} · ${st.label}`}
                  className={cn(
                    'inline-flex h-8 max-w-[220px] shrink-0 items-center gap-1.5 rounded-lg border px-2.5 text-[12px] transition max-lg:h-10 max-lg:max-w-[200px] max-lg:text-[13px]',
                    active ? 'border-accent/45 bg-accent/10 text-white' : 'border-white/[0.08] bg-white/[0.03] text-white/65 hover:border-white/15 hover:text-white',
                  )}
                >
                  <span className={cn('size-1.5 shrink-0 rounded-full', st.cls)} />
                  <span className="font-semibold tabular-nums">S{i + 1}</span>
                  <span className="truncate text-white/55">{s.title}</span>
                  <span className="text-white/35 tabular-nums">{sec(s.durationS, 0)} s</span>
                </button>
              )
            })}
            <Btn variant="ghost" aria-label="Add scene" title="Add scene" busy={studio.isBusy('scene:new')} onClick={() => void addScene()}>
              <Plus className="size-3.5" />
            </Btn>
          </div>
          {selIdx >= 0 && scenes.length > 1 && (
            <div className="flex items-center">
              <Btn variant="ghost" size="sm" aria-label="Move scene earlier" title="Move earlier" disabled={selIdx === 0} onClick={() => move(-1)}>
                <ChevronLeft className="size-3.5" />
              </Btn>
              <Btn variant="ghost" size="sm" aria-label="Move scene later" title="Move later" disabled={selIdx === scenes.length - 1} onClick={() => move(1)}>
                <ChevronRight className="size-3.5" />
              </Btn>
            </div>
          )}
        </div>
      )}
    </div>
  )
}
