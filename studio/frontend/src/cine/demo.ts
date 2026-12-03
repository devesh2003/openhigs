/** Browser-only fixture. No project data, provider credentials or live render endpoints. */
import type { Asset, GenerateRequest } from '../api'
import optionsJson from './demo-options.json'
import type { Clip, Estimate, ProjectBundle, Scene, Shot, StudioOptions, Subject, Take } from './types'

const options = optionsJson as unknown as StudioOptions
const projectId = 'first-light'
const sceneId = 'fog-road'
const timestamp = Date.UTC(2026, 0, 1) / 1000
const instant = new Date(timestamp * 1000).toISOString()
const config = { ...options.defaults.config, takes: 1 }
const look = {
  ...options.defaults.look, director: 'cinematic', genre: 'commercial', era: 'contemporary',
  tempo: 'calm', cameraBody: 'digital', lens: 'spherical', aperture: 'f4', lighting: 'overcast', palette: 'cool_blue',
}
const audio = { ...options.defaults.audio, music: 'none' as const, soundscape: 'Wet tires, wind through pines, then silence.' }
const shots: Shot[] = [
  {
    idx: 0, startS: 0, framing: 'aerial', movement: 'drone_rise', camera: { lens: 'wide', focalMm: 24 },
    subjects: ['forest', 'trailcar'], action: 'Rise over the wet road as @trailcar rounds the first bend and disappears toward the fog.',
    performance: [], dialogue: [], sound: 'Distant wind. One soft pass of tires on wet asphalt.',
  },
  {
    idx: 1, startS: 4, framing: 'close', movement: 'side_track', camera: { lens: 'spherical', focalMm: 50 },
    subjects: ['trailcar'], action: 'Track the rear wheel at road height. The tire parts a shallow puddle; water beads on the slate-blue panel.',
    performance: [], dialogue: [], sound: 'A brief hiss of water, then the rolling tire.',
  },
  {
    idx: 2, startS: 8, framing: 'wide', movement: 'static', camera: { lens: 'spherical', focalMm: 35 },
    subjects: ['forest', 'trailcar'], action: 'Hold as @trailcar sits at the overlook. Pale fog opens in layers over the valley.',
    performance: [], dialogue: [], sound: 'Wind over the ridge fades into quiet.',
  },
]

function shotUrl(i: number, ext: 'jpg' | 'mp4') { return '/demo/first-light-' + (i + 1) + '.' + ext }

function asset(i: number): Asset {
  return {
    id: 'first-light-ref-' + i, kind: 'image', filename: 'first-light-' + (i + 1) + '.jpg',
    url: shotUrl(i, 'jpg'), thumb_url: shotUrl(i, 'jpg'), width: 960, height: 540,
    duration_s: null, name: ['Forest bend', 'Tire detail', 'Valley overlook'][i], is_asset: true, created_at: instant,
  }
}

function subject(handle: string, kind: Subject['kind'], descriptor: string, details: string, refs: number[]): Subject {
  const assetInfo = refs.map(asset)
  return { id: 'first-light-' + handle, project_id: projectId, handle, kind, descriptor, details,
    assets: assetInfo.map(a => a.id), assetInfo, voice: null, voiceInfo: null, tags: [], pinned: handle === 'trailcar' }
}

const clips: Clip[] = shots.map((shot, i) => {
  const id = 'first-light-clip-' + i
  const ref = asset(i)
  const brief = '[Storyboard fixture — no model inference]\n' + shot.action + '\nSound direction: ' + shot.sound
  const params: GenerateRequest = { prompt: shot.action, enhance: false, duration_s: 4,
    aspect: '16:9', quality: 'standard', takes: 1, seed: 120 + i, music: 'none',
    creativity: 'balanced', shots: 1, references: [], start_frame: null, end_frame: null }
  const take: Take = {
    id: id + '-take-1', clip_id: id, take: 1, scope: 'studio', kind: 'draft', parent_id: null,
    status: 'done', stage: null, progress: 1, queue_position: null, params, brief, seed: 120 + i,
    width: 960, height: 540, frames: 96, duration_s: 4, video_url: shotUrl(i, 'mp4'), thumb_url: shotUrl(i, 'jpg'),
    resolution: '540p', error: null, created_at: instant, finished_at: instant, elapsed_s: null, upscales: [],
  }
  return {
    id, scene_id: sceneId, idx: i, kind: 'scene', anchor: null, prompt: '',
    startS: shot.startS, endS: shot.startS + 4, renderFrames: 124, leadFrames: 0,
    keepStart: 0, keepEnd: 96, startsInShot: false, mode: 'ref2va',
    width: 960, height: 540, steps: 20, quality: 'standard',
    shots: [{ ...shot, startS: 0 }], refs: [{
      upload_id: ref.id, kind: 'image', subject: i === 0 ? 'forest' : 'trailcar',
      role: i === 0 ? 'location' : 'product', retention: 'reference', label: '<Picture 1>',
      sheet: false, name: ref.name, thumb_url: ref.thumb_url, url: ref.url,
    }],
    routerLog: ['Prepared reference frame for the demo.'], guides: [], brief, briefHash: id,
    briefCustom: false, warnings: [], findings: [], configOverrides: {}, resolvedConfig: config,
    selectedTake: take.id, stale: false, status: 'done', waitingFor: null, pendingTakes: 0, estimateS: 0, takes: [take],
  }
})

const scene: Scene = {
  id: sceneId, project_id: projectId, idx: 0, title: 'Fog Road',
  prompt: 'A 12-second automotive short: find @trailcar on a winding forest road, cut to the tire crossing water, then hold on a quiet overlook. Keep the slate-blue car and soft fog consistent.',
  durationS: 12, configOverrides: {}, lookOverrides: {}, shots,
  plan: { at: timestamp, hash: 'first-light-demo', method: 'heuristic',
    summary: 'Establish the road, cut to texture, then hold on the overlook.',
    soundscape: audio.soundscape, music: 'none', tempo: 'calm', resolvedLook: look, warnings: [] },
  sequence: clips.map(c => c.id),
  cuts: { draft: { status: 'done', resolution: 'draft', url: '/demo/first-light.mp4', thumb_url: shotUrl(0, 'jpg'),
    duration_s: 12, error: null, made_at: timestamp, seams: [{ atS: 4, kind: 'cut' }, { atS: 8, kind: 'cut' }] }},
  compiled: { at: timestamp, hash: 'first-light-demo' }, clips,
  effective: { config, look }, estimateS: 0, warnings: [],
}

const bundle: ProjectBundle = {
  project: { id: projectId, name: 'First Light', config: {}, look, audio, resolvedLook: look,
    created_at: timestamp, updated_at: timestamp },
  effective: { config, look, audio },
  subjects: [
    subject('trailcar', 'product', 'Fictional slate-blue electric SUV', 'Unbranded, squared arches, black roof.', [1, 2]),
    subject('forest', 'location', 'Foggy evergreen road', 'Wet tarmac, coastal fog and an open valley.', [0, 2]),
  ],
  scenes: [scene],
}

const estimate: Estimate = { totalS: 0, queueAhead: 0, clips: [] }

/** Recognize only the read routes needed to inspect the built-in project. */
export function readStudioDemo(path: string): unknown {
  let data: unknown
  switch (path) {
    case '/options': data = options; break
    case '/projects': data = { projects: [{ id: projectId, name: bundle.project.name, updated_at: timestamp, scenes: 1 }] }; break
    case '/projects/' + projectId: data = bundle; break
    case '/scenes/' + sceneId + '/estimate': data = estimate; break
  }
  return data === undefined ? undefined : structuredClone(data)
}
