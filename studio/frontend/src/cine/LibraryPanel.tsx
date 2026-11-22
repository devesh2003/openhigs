import { useState } from 'react'
import { AudioLines, Box, ChevronDown, Film, MapPin, Mic, Package, Palette, Pin, Plus, Sparkles, Users, X } from 'lucide-react'
import type { Asset } from '../api'
import type { StudioPickRequest } from '../components/AssetLibrary'
import { DeleteButton } from '../components/JobControls'
import { cn } from '../lib/utils'
import { toHandle } from './lib'
import type { StudioApi } from './useStudio'
import type { Subject, SubjectKind } from './types'
import { Btn, EmptyState, inputCls, SectionTitle, Select, TextField, Thumb } from './ui'

export type PickAssets = (req: Omit<StudioPickRequest, 'mode' | 'target'>) => void

const KINDS: Array<{ kind: SubjectKind; label: string; icon: typeof Users }> = [
  { kind: 'character', label: 'Cast', icon: Users },
  { kind: 'product', label: 'Product', icon: Package },
  { kind: 'location', label: 'Locations', icon: MapPin },
  { kind: 'prop', label: 'Props', icon: Box },
  { kind: 'style', label: 'Style', icon: Palette },
  { kind: 'motion', label: 'Motion', icon: Sparkles },
]

const KIND_NAME: Record<SubjectKind, string> = {
  character: 'Character',
  product: 'Product',
  location: 'Location',
  prop: 'Prop',
  style: 'Style',
  motion: 'Motion',
}

/** Subjects may reference images; motion and product subjects may also use short videos. */
const assetKinds = (kind: SubjectKind): Array<'image' | 'video'> => (kind === 'motion' || kind === 'product' ? ['image', 'video'] : ['image'])

function AssetChip({ asset, onRemove }: { asset: Asset; onRemove: () => void }) {
  return (
    <div className="group/chip relative size-12 shrink-0 overflow-hidden rounded-md border border-white/[0.08] max-lg:size-16 max-lg:rounded-lg" title={asset.name}>
      {asset.kind === 'video' && !asset.thumb_url ? (
        <div className="flex size-full items-center justify-center bg-white/[0.04] text-white/30">
          <Film className="size-4" />
        </div>
      ) : (
        <Thumb src={asset.thumb_url ?? asset.url} className="size-full" />
      )}
      {asset.kind === 'video' && (
        <span className="absolute bottom-0.5 left-0.5 rounded bg-black/60 p-px text-white/80">
          <Film className="size-2.5" />
        </span>
      )}
      <button
        type="button"
        onClick={onRemove}
        aria-label={`Remove ${asset.name}`}
        className="absolute top-0.5 right-0.5 flex size-4 items-center justify-center rounded bg-black/70 text-white/80 opacity-0 transition group-hover/chip:opacity-100 focus-visible:opacity-100 hover:bg-rose-500/80 max-lg:size-7 max-lg:rounded-md max-lg:opacity-100"
      >
        <X className="size-3" />
      </button>
    </div>
  )
}

function SubjectCard({ subject, studio, onPickAssets }: { subject: Subject; studio: StudioApi; onPickAssets: PickAssets }) {
  const [open, setOpen] = useState(false)
  const busy = studio.isBusy(`subject:${subject.id}`)
  const describing = studio.isBusy(`describe:${subject.id}`)
  const hasImages = subject.assetInfo.some((a) => a.kind === 'image')
  const update = (patch: Parameters<StudioApi['updateSubject']>[1]) => void studio.updateSubject(subject.id, patch)
  const firstThumb = subject.assetInfo.find((a) => a.thumb_url || a.kind === 'image')

  return (
    <div className={cn('rounded-lg border bg-white/[0.02] transition max-lg:rounded-xl', open ? 'border-white/[0.12]' : 'border-white/[0.06] hover:border-white/[0.1]')}>
      <button type="button" onClick={() => setOpen((o) => !o)} aria-expanded={open} className="flex w-full items-center gap-2 px-2 py-1.5 text-left max-lg:min-h-14 max-lg:gap-2.5 max-lg:px-2.5">
        <Thumb src={firstThumb ? (firstThumb.thumb_url ?? firstThumb.url) : null} className="size-7 shrink-0 rounded-md max-lg:size-10 max-lg:rounded-lg" />
        <span className="min-w-0 flex-1">
          <span className="flex items-center gap-1">
            <span className="truncate text-[12.5px] font-medium text-white/85 max-lg:text-[14px]">@{subject.handle}</span>
            {subject.pinned && <Pin className="size-3 shrink-0 text-accent/80" aria-label="pinned" />}
            {subject.voice && <Mic className="size-3 shrink-0 text-violet-300/80" aria-label="has voice" />}
          </span>
          <span className="block truncate text-[11px] text-white/40 max-lg:text-[12.5px]">{subject.descriptor || 'No descriptor yet'}</span>
        </span>
        <span className="text-[10.5px] text-white/30 tabular-nums">{subject.assets.length || ''}</span>
        <ChevronDown className={cn('size-3.5 shrink-0 text-white/30 transition-transform', open && 'rotate-180')} />
      </button>

      {open && (
        <div className="animate-fade-in space-y-2.5 border-t border-white/[0.06] px-2 pt-2 pb-2.5 max-lg:space-y-3 max-lg:px-2.5 max-lg:pt-2.5">
          <div className="grid grid-cols-[1fr_auto] gap-1.5">
            <TextField
              ariaLabel="Handle"
              value={subject.handle}
              onCommit={(v) => {
                const h = toHandle(v)
                if (h === subject.handle) return Promise.resolve(null)
                return h ? studio.updateSubject(subject.id, { handle: h }) : Promise.resolve(null)
              }}
            />
            <Select
              ariaLabel="Kind"
              value={subject.kind}
              className="w-[104px] max-lg:w-[132px]"
              options={KINDS.map((k) => ({ value: k.kind, label: KIND_NAME[k.kind] }))}
              onChange={(v) => update({ kind: v as SubjectKind })}
            />
          </div>
          <div className="space-y-1.5">
            <div className="flex items-center gap-1.5">
              <span className="text-[10.5px] text-white/35 max-lg:text-[12px]">Description</span>
              {hasImages && (
                <Btn
                  size="sm"
                  variant="subtle"
                  busy={describing}
                  icon={<Sparkles className="size-3 text-accent" />}
                  onClick={() => void studio.describeSubject(subject.id)}
                  title={
                    subject.kind === 'character'
                      ? 'Auto-generate descriptor and head-to-toe features (hair, face, chest, torso, hips, legs) from attached images'
                      : 'Auto-generate descriptor and visual details from attached images'
                  }
                  className="ml-auto h-6 px-2 text-[10.5px] max-lg:h-8 max-lg:px-2.5 max-lg:text-[12px]"
                >
                  {describing ? 'Generating…' : 'Auto-generate'}
                </Btn>
              )}
            </div>
            <TextField
              ariaLabel="Descriptor"
              disabled={describing}
              placeholder="Descriptor, e.g. a young woman"
              value={subject.descriptor}
              onCommit={(v) => update({ descriptor: v })}
            />
          </div>
          <div>
            <div className="mb-1 text-[10.5px] text-white/35 max-lg:text-[12px]">Identity details · repeated verbatim in every brief</div>
            <TextField
              multiline
              rows={4}
              disabled={describing}
              ariaLabel="Identity details"
              placeholder={
                subject.kind === 'character'
                  ? 'Top-to-bottom features: hair, face, neck, shoulders, chest, torso, waist, hips, legs…'
                  : 'Shape, materials, colors, surface textures, logo placement…'
              }
              value={subject.details}
              onCommit={(v) => update({ details: v })}
            />
          </div>

          <div>
            <div className="mb-1 flex items-center text-[10.5px] text-white/35 max-lg:text-[12px]">
              References
              <button
                type="button"
                onClick={() =>
                  onPickAssets({
                    title: `References for @${subject.handle}`,
                    kinds: assetKinds(subject.kind),
                    multiple: true,
                    exclude: subject.assets,
                    confirmLabel: 'Add',
                    onPick: (picked) => void studio.addSubjectAssets(subject.id, picked.map((a) => a.id)),
                  })
                }
                className="ml-auto inline-flex items-center gap-0.5 rounded px-1 text-[10.5px] font-medium text-white/55 transition hover:bg-white/[0.06] hover:text-white max-lg:-my-1 max-lg:h-9 max-lg:rounded-lg max-lg:border max-lg:border-white/[0.08] max-lg:px-3 max-lg:text-[13px]"
              >
                <Plus className="size-3" /> Add
              </button>
            </div>
            {subject.assetInfo.length ? (
              <div className="flex flex-wrap gap-1.5">
                {subject.assetInfo.map((a) => (
                  <AssetChip key={a.id} asset={a} onRemove={() => void studio.removeSubjectAsset(subject.id, a.id)} />
                ))}
              </div>
            ) : (
              <p className="text-[11px] text-white/30 max-lg:text-[12px]">
                {subject.kind === 'motion'
                  ? 'No video yet. Add the clip whose movement your characters should perform.'
                  : 'No references. Add 1-4 images from different angles.'}
              </p>
            )}
          </div>

          {subject.kind === 'motion' && (
            <div className="space-y-1.5">
              <div className="text-[10.5px] text-white/35 max-lg:text-[12px]">
                Write “@a and @b do @{subject.handle}” in a scene and they perform this video.
              </div>
              <Select
                ariaLabel="How the motion is used"
                value={subject.motionMode ?? 'swap'}
                options={[
                  { value: 'swap', label: 'Swap the characters into the video' },
                  { value: 'camera', label: 'Copy only the camera movement' },
                  ...(subject.motionMode === 'transfer' ? [{ value: 'transfer', label: 'Copy the moves (unreliable)' }] : []),
                ]}
                onChange={(v) => update({ motionMode: v as Subject['motionMode'] })}
              />
              {(subject.motionMode ?? 'swap') === 'swap' && (
                <TextField
                  ariaLabel="Who each character replaces"
                  placeholder="Who each replaces, in order: the woman on the left, the man on the right"
                  value={subject.motionWho ?? ''}
                  onCommit={(v) => update({ motionWho: v })}
                />
              )}
            </div>
          )}

          {subject.kind === 'character' && (
            <div>
              <div className="mb-1 flex items-center text-[10.5px] text-white/35 max-lg:text-[12px]">
                Voice · timbre only
                <button
                  type="button"
                  onClick={() =>
                    onPickAssets({
                      title: `Voice for @${subject.handle}`,
                      kinds: ['audio'],
                      multiple: false,
                      exclude: subject.voice ? [subject.voice] : [],
                      confirmLabel: 'Use voice',
                      onPick: (picked) => picked[0] && update({ voice: picked[0].id }),
                    })
                  }
                  className="ml-auto inline-flex items-center gap-0.5 rounded px-1 text-[10.5px] font-medium text-white/55 transition hover:bg-white/[0.06] hover:text-white max-lg:-my-1 max-lg:h-9 max-lg:rounded-lg max-lg:border max-lg:border-white/[0.08] max-lg:px-3 max-lg:text-[13px]"
                >
                  <AudioLines className="size-3" /> {subject.voice ? 'Change' : 'Pick'}
                </button>
              </div>
              {subject.voiceInfo ? (
                <div className="flex items-center gap-1.5">
                  <audio src={subject.voiceInfo.url} controls preload="none" className="h-7 min-w-0 flex-1 max-lg:h-10" />
                  <button
                    type="button"
                    onClick={() => update({ voice: null })}
                    aria-label="Remove voice"
                    className="flex size-6 items-center justify-center rounded text-white/40 transition hover:bg-white/[0.06] hover:text-white max-lg:size-10 max-lg:rounded-lg"
                  >
                    <X className="size-3.5" />
                  </button>
                </div>
              ) : (
                <p className="text-[11px] text-white/30 max-lg:text-[12px]">No voice. H3 will invent one.</p>
              )}
            </div>
          )}

          <div className="flex items-center gap-1.5 pt-0.5">
            <Btn
              size="sm"
              variant={subject.pinned ? 'subtle' : 'ghost'}
              icon={<Pin className={cn('size-3', subject.pinned && 'text-accent')} />}
              onClick={() => update({ pinned: !subject.pinned })}
              title="Pinned subjects are routed into every clip"
              aria-pressed={subject.pinned}
            >
              {subject.pinned ? 'Pinned' : 'Pin'}
            </Btn>
            {busy && <span className="text-[10.5px] text-white/35">Saving…</span>}
            <span className="ml-auto max-lg:[&>button]:h-10 max-lg:[&>button]:min-w-10">
              <DeleteButton onConfirm={() => void studio.deleteSubject(subject.id)} />
            </span>
          </div>
        </div>
      )}
    </div>
  )
}

function NewSubject({ studio, onDone }: { studio: StudioApi; onDone: () => void }) {
  const [handle, setHandle] = useState('')
  const [kind, setKind] = useState<SubjectKind>('character')
  const busy = studio.isBusy('subject:new')
  const submit = async () => {
    const h = toHandle(handle)
    if (!h) return
    const s = await studio.createSubject({ handle: h, kind })
    if (s) {
      setHandle('')
      onDone()
    }
  }
  return (
    <form
      className="animate-fade-in mb-3 space-y-1.5 rounded-lg border border-white/[0.08] bg-white/[0.02] p-2"
      onSubmit={(e) => {
        e.preventDefault()
        void submit()
      }}
    >
      <div className="flex items-center gap-1.5">
        <span className="text-[12.5px] text-white/35 max-lg:text-base">@</span>
        <input
          autoFocus
          value={handle}
          aria-label="New subject handle"
          placeholder="maya"
          spellCheck={false}
          onChange={(e) => setHandle(toHandle(e.target.value, true))}
          className={inputCls}
        />
      </div>
      <div className="flex items-center gap-1.5">
        <Select
          ariaLabel="New subject kind"
          value={kind}
          options={KINDS.map((k) => ({ value: k.kind, label: KIND_NAME[k.kind] }))}
          onChange={(v) => setKind(v as SubjectKind)}
        />
        <Btn type="submit" variant="primary" size="md" busy={busy} disabled={!handle}>
          Add
        </Btn>
        <Btn variant="ghost" onClick={onDone} aria-label="Cancel">
          <X className="size-3.5" />
        </Btn>
      </div>
    </form>
  )
}

export function LibraryPanel({ studio, onPickAssets }: { studio: StudioApi; onPickAssets: PickAssets }) {
  const [adding, setAdding] = useState(false)
  const subjects = studio.bundle?.subjects ?? []
  return (
    <div className="p-3">
      <SectionTitle
        actions={
          <Btn size="sm" variant="ghost" icon={<Plus className="size-3.5" />} onClick={() => setAdding((a) => !a)} disabled={!studio.bundle}>
            New subject
          </Btn>
        }
      >
        Library
      </SectionTitle>
      {adding && <NewSubject studio={studio} onDone={() => setAdding(false)} />}
      {subjects.length === 0 && !adding ? (
        <EmptyState
          icon={<Users className="size-4" />}
          title="No subjects yet"
          body="Add cast, products and locations, then mention them in a scene prompt with @handle."
          action={
            <Btn size="sm" icon={<Plus className="size-3.5" />} onClick={() => setAdding(true)} disabled={!studio.bundle}>
              New subject
            </Btn>
          }
        />
      ) : (
        <div className="space-y-3 max-lg:space-y-4">
          {KINDS.map(({ kind, label, icon: Icon }) => {
            const list = subjects.filter((s) => s.kind === kind)
            if (!list.length) return null
            return (
              <section key={kind}>
                <div className="mb-1.5 flex items-center gap-1.5 text-[11px] font-medium text-white/45 max-lg:text-[12.5px]">
                  <Icon className="size-3.5" />
                  {label}
                  <span className="text-white/25 tabular-nums">{list.length}</span>
                </div>
                <div className="space-y-1.5 max-lg:space-y-2">
                  {list.map((s) => (
                    <SubjectCard key={s.id} subject={s} studio={studio} onPickAssets={onPickAssets} />
                  ))}
                </div>
              </section>
            )
          })}
        </div>
      )}
    </div>
  )
}
