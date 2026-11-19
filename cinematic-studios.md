# H3 Studio: cinematic studio and long-video edit plan (v2)

Status: draft v2, 16 Nov 2026. Runtime: local MiniMax H3 through ComfyUI on one H100, behind the existing generator UI (quality, duration, aspect, Ref2VA references, start/end frames).

**What changed from v1**

- **H3 is now the spec.** Higgsfield's Cinema Studio moved to Appendix A as UX reference only. The 30 s scene cap and the 50-references-per-generation framing are gone.
- **New unit: the clip.** A clip is one H3 generation. Clip length is configurable per project, scene and clip (section 2).
- **New feature: Long Video Edit.** Upload a long video (for example 5 minutes) with one master prompt describing what should change. The app cuts it into clips, edits each one with H3, and reassembles them at the original timing (section 8).
- **H3-native controls added** that Higgsfield's panel doesn't expose: audio fields, locked dialogue, per-reference retention markers, frame guides, masks and control video.
- **v2.1: Long Video Create.** A long video from a master prompt, a duration and references only (images, short videos, audio), with no source video to remake (section 9).

---

## 0. Summary

Four modes share one studio, and all four compile down to the same unit, a clip:

| Mode | Input | Output |
|---|---|---|
| Scene studio | Scene prompt, look settings, reference library | Scenes of any length, made of one or more clips |
| Extend | A take or an uploaded clip | Sequel or prequel clips joined to it |
| Long Video Create | A master prompt, a target duration, references (images, short videos, audio) | A long video planned and generated from scratch |
| Long Video Edit | A source video, a master change prompt, optional new references | A same-length video with the change applied throughout |

Five subsystems sit between the UI and ComfyUI:

| Subsystem | Job |
|---|---|
| **Story planner and Clip Planner** | Outlines beats and shots from a master prompt (Long Video Create), then splits scenes or source videos into clips using the clip config |
| **Brief Compiler** | Turns look, performance, audio and retention settings into H3's brief fields |
| **Reference Router** | Picks at most 9 images, 3 videos and 3 audio clips per clip from a project library |
| **Chunker and Analyzer** | For Long Video Edit: shot detection, chunking, per-chunk captions and transcripts, edit routing |
| **Render scheduler** | Queues jobs on one GPU, grouped by checkpoint, resumable overnight |

Post-processing (stitching, LUT grading, master pass, assembly) finishes every mode.

---

## 1. H3 constraints the design is built around

Every number here comes from the official repo or Comfy's H3 docs (see Sources). The planner, router and validators enforce them, so the UI never offers something H3 can't render.

| Area | H3 fact | Design consequence |
|---|---|---|
| Checkpoints | `fl2va` covers text-to-video and first/last-frame; `ref2va` covers multi-reference, including video editing | Every clip is tagged fl2va or ref2va; the scheduler groups by checkpoint (about 40 GB per switch at pruned BF16) |
| Length | Frames on a 17k+5 grid at 24 fps; trained range 124 to 362 frames (5.17 to 15.08 s); nodes accept longer, with quality falling outside the range | Clip lengths are always grid values (Appendix B); outside-range lengths sit behind a warning toggle |
| Resolution | Native about 1 MP, 768 px short edge, sides in multiples of 32; larger sizes are slower without adding detail | Generate near 1 MP; reach 1080p, 2K or 4K through the master pass |
| References | At most 9 images, 3 videos and 3 audio clips, 12 files in total; each video or audio clip 2 to 15 s, at most 15 s per type | The router enforces the budget per clip. Long Video Edit chunks must fit inside the 15 s video budget |
| Reference video | Read as 24 fps; downscaled to a 768 px short edge, within a 768x1344 area | Conform uploads to 24 fps at ingest; edit output resolution is draft class until the master pass |
| Reference audio | A video's soundtrack is a separate input and must be wired to be used; audio carries timbre, not words | The compiler always states the spoken words; voice references give timbre only |
| Brief | Style line, `subject_definitions`, timed `[Shot N]` paragraphs, `overall_soundscape`, `non_diegetic_music`; Ref2VA adds retention analysis | The compiler fills these fields; no free-form prompt reaches H3 unvalidated |
| Guidance | CFG 1, no negative branch; ban lists add the banned thing | Every control is phrased positively ("keep X", "X stays"), never as "no X" |
| Dialogue | `<d>` tags with speaker IDs such as (S1); stable in 11 languages | Lines are locked and never paraphrased; non-listed languages are flagged as best effort |
| Retention | Visual: fully_preserved, partially_preserved. Audio: fully_copy, partially_copy, reference, weak_reference | Every reference gets an explicit retention role in the UI |
| Guides | `MiniMaxH3AddGuide` anchors an image or clip (plus audio) at any frame index, negative from the end | Used for keyframes, Sequel/Prequel and in-shot seams |
| Masks | Latent noise masks regenerate part of a clip (1 = regenerate, 0 = keep) | Region edit on takes |
| Control video | Fun ControlNet Union drives H3 from Canny, Depth, HED, MLSD or Pose video, or inpaints with a mask; works with fl2va and ref2va | Structure-locked restyles and masked swaps in Long Video Edit |
| Steps | 20 to 25 for reference work; 4-step turbo barely applies references | Turbo is offered for fl2va drafts only |

---

## 2. Clip generation config (configurable clip size)

### 2a. Settings

One `GenConfig` object resolves per clip. Project defaults apply first, then scene overrides, then clip overrides; the resolved values are stored on the clip so every take is reproducible.

| Setting | Values | Default | Notes |
|---|---|---|---|
| `clip.policy` | `auto`, `fixed`, `max` | `auto` | See 2b |
| `clip.targetS` | Any seconds; snapped up to the grid | 10.125 (243 frames) | Used by `fixed` and `max`; the preferred length for `auto` |
| `clip.minS`, `clip.maxS` | Grid values | 5.17 and 15.08 | Bounds for `auto` and `max` |
| `clip.allowOutsideTrained` | bool | false | Unlocks grid values below 124 or above 362 frames, with a visible warning |
| `clip.seams` | `cut-only`, `allow-in-shot` | `cut-only` | `cut-only` forces clip boundaries onto planned cuts when it can |
| `clip.overlapFrames` | 17k+5 values | 22 | Overlap used by in-shot seams, Sequel and Prequel |
| `clip.maxChainDepth` | int | 3 | In-shot continuations before a forced cut or re-anchor |
| `output.aspect` | 9:16, 4:5, 1:1, 16:9, 4:3, 3:4, 21:9 | project | Sizes from the reel plan's preset table |
| `output.megapixels` | 0.4 (draft), 0.98 (native), custom W x H in 32s | 0.98 | Draft tier is for blocking out, not for reference-heavy finals |
| `sampling.steps` | 8 to 50 | 20 (25 when references are attached) | Turbo allowed only on fl2va |
| `sampling.attention` | default, Sage, Comfy Kitchen | Comfy Kitchen on BF16 | Avoids INT8 attention garbling on-screen text |
| `takes` | 1 to 8 | 2 | Seeds per clip |
| `master.target` | none, 1080p, 2K, 4K | 1080p for 9:16, 2K for 16:9 | Regenerate-2K-IC pass |

### 2b. Length policies

- **`fixed`:** every clip is `snap(targetS)`. Any remainder is spread evenly across the clips, so no clip falls below `minS`. This gives predictable cost and identical clips, which suits batch jobs.
- **`max`:** clips are packed greedily with whole shots, up to `snap(targetS)`, cutting only at shot boundaries. A single shot longer than the cap is split with an in-shot seam.
- **`auto` (default):** choose boundaries at shot cuts to minimize seams plus cost, preferring lengths near `targetS`. A small dynamic program over the cut points does it:

```python
import math

# cuts: sorted shot-boundary times in seconds, including 0 and the scene end
# grid: legal clip lengths in seconds (17k+5 frames / 24), within [minS, maxS]
def plan_clips(cuts, grid, target, w_seam=3.0, w_cost=1.0, w_dev=0.5):
    # 1) Pre-split any shot longer than the max clip at evenly spaced in-shot points.
    pts, in_shot = [cuts[0]], set()
    for a, b in zip(cuts, cuts[1:]):
        n = math.ceil((b - a) / grid[-1])
        for k in range(1, n):
            p = a + k * (b - a) / n
            pts.append(p); in_shot.add(p)
        pts.append(b)
    # 2) DP over boundary points: a clip spans pts[i]..pts[j] when it fits the max length.
    best = {0: (0.0, [])}
    for i in range(len(pts)):
        if i not in best:
            continue
        for j in range(i + 1, len(pts)):
            span = pts[j] - pts[i]
            if span > grid[-1]:
                break
            L = next(g for g in grid if g >= span)      # render length on the grid
            seam = w_seam if pts[i] in in_shot else 0.0  # boundary inside a shot
            cost = (L / grid[0]) ** 2                    # attention-dominated upper bound
            score = best[i][0] + seam + w_cost * cost + w_dev * abs(L - target)
            if j not in best or score < best[j][0]:
                best[j] = (score, best[i][1] + [(pts[i], pts[j], L, pts[i] in in_shot)])
    return best[len(pts) - 1][1]   # [(start, end, renderLen, startsInShot)]
```

Rendered length `L` is always at least the span. The extra frames come from the next shot (borrowed) and are trimmed at stitch, so cut timing is preserved. The weights are starting values to tune.

### 2c. Cost versus seams

My arithmetic, assuming attention dominates (it grows with the square of token count; the real ratios are lower because the MLP layers scale linearly):

| Clip length | Frames | Relative cost per clip | Relative cost per output second | Seams per minute |
|---|---|---|---|---|
| 5.17 s | 124 | 1.0x | 1.0x | 11.6 |
| 8.0 s | 192 | 2.4x | 1.5x | 7.5 |
| 10.125 s | 243 | 3.8x | 2.0x | 5.9 |
| 15.08 s | 362 | 8.5x | 2.9x | 4.0 |

Short clips are cheaper per second and follow their brief more tightly, but they add seams. Long clips have fewer seams but cost more per second and drift more inside the clip. The default `auto` with an 8 to 12 s target sits in the middle; expose the table's trade-off in the UI as a hint beside the setting.

### 2d. Validation rules

1. A clip with reference videos keeps total reference video at 15 s or less, so long-edit chunks with a continuity tail are capped at about 13 s (section 8).
2. With a 0.4 MP draft tier and references attached, warn that references apply weakly.
3. Dialogue must fit: at roughly 2.5 words per second (my rule of thumb), warn when the lines exceed the clip length.
4. An outside-range length shows a warning on the clip card and in the estimate.

---

## 3. Architecture

```mermaid
flowchart LR
  UI[Studio UI] --> API[Studio API]
  API --> DB[(Projects, scenes, clips,<br/>takes, edit jobs)]
  API --> CP[Clip Planner<br/>GenConfig + frame grid]
  API --> CA[Chunker + Analyzer<br/>long video edit]
  CA --> CP
  API --> SP[Story planner<br/>long video create]
  SP --> CP
  CP --> BC[Brief Compiler<br/>look, audio, retention]
  API --> RR[Reference Router]
  RR --> BC
  BC --> Q[Render scheduler]
  Q --> CUI[ComfyUI API<br/>H3 workflow templates]
  CUI --> STORE[(Asset store)]
  STORE --> POST[Post: stitch, LUT,<br/>master pass, assemble]
  POST --> UI
```

| Layer | Status | Notes |
|---|---|---|
| Generator controls (quality, duration, aspect, refs, start/end frame) | **Built** | Becomes the per-clip render call; duration is now driven by the clip config |
| Data model (project, scene, clip, take, edit job) | New | Section 4 |
| Clip Planner | New | Section 2 and section 6 |
| Brief Compiler | New (or OpenH3-IR behind an adapter) | Section 5 |
| Reference Router | New | Section 7 |
| Chunker and Analyzer | New | Section 8 |
| Render scheduler | New or extended | Section 12 |
| Story planner (Long Video Create) | New | Section 9 |
| Post tools | Partly in the reel plan | Section 10 |

---

## 4. Data model

TypeScript-style types; map them to the backend. Every clip stores its resolved `GenConfig` and brief hash.

```ts
type GenConfig = {
  clip: { policy: "auto" | "fixed" | "max"; targetS: number; minS: number; maxS: number;
          allowOutsideTrained: boolean; seams: "cut-only" | "allow-in-shot";
          overlapFrames: number; maxChainDepth: number };
  output: { aspect: Aspect; megapixels?: number; width?: number; height?: number };   // sides in 32s
  sampling: { steps: number; turbo: boolean; attention: "default" | "sage" | "comfy_kitchen"; sparse: boolean };
  takes: number;
  master: { target: "none" | "1080p" | "2k" | "4k"; sampler: "up3" | "up4" | "hf8" };
};
type Aspect = "9:16" | "4:5" | "1:1" | "16:9" | "4:3" | "3:4" | "21:9";

type Project = { id: string; name: string; config: GenConfig; look: LookSpec; audio: AudioSpec;
                 library: Asset[]; subjects: Subject[]; scenes: string[]; editJobs: string[] };

type Asset = { id: string; kind: "image" | "video" | "audio"; uri: string;
               roleHint: "identity" | "product" | "location" | "style" | "motion" | "voice" | "music";
               label: string; tags: string[]; fps?: number; durationS?: number;
               transcript?: { t0: number; t1: number; speaker?: string; text: string }[];
               sheetOf?: string[] };                       // generated reference sheet

type Subject = { id: string; handle: string;               // "@maya", "@can"
                 kind: "character" | "product" | "location" | "prop";
                 assets: string[]; canonical: string;       // repeated verbatim in every brief
                 voice?: string };                          // timbre reference only

type LookSpec = {                                          // every field may be "auto"
  genre; era; tempo; cameraBody; lens; aperture; focalMm?; lighting; palette; movesetStyle };

type AudioSpec = {
  soundscape: "auto" | string;                             // -> overall_soundscape
  music: "none" | "h3" | { external: string };             // none/external -> non_diegetic_music: N/A
  dialogue: "none" | "locked-lines";
};

type Scene = { id: string; title: string; prompt: string;  // scene context only
               durationS: number;                           // any length; the Clip Planner splits it
               configOverrides?: Partial<GenConfig>; lookOverrides?: Partial<LookSpec>;
               subjects: string[]; shots: Shot[]; clips: string[] };

type Shot = { idx: number; startS: number; framing: string; movement: string;
              camera?: { cameraBody?; lens?; aperture?; focalMm?: number };
              performance?: { subject: string; emotion: string; intensity: 1 | 2 | 3 };
              action: string;
              dialogue?: { speaker: string; line: string; delivery?: string; lang?: string }[] };

type Clip = {
  id: string; owner: { scene: string } | { editJob: string }; idx: number;
  startS: number; endS: number; renderFrames: number;      // 17k+5, >= span; extra trimmed at stitch
  startsInShot: boolean;
  mode: "fl2va" | "ref2va";
  engine: "generate" | "edit_ref2va" | "edit_control" | "edit_mask" | "lut_only" | "passthrough";
  refs: { images: string[]; videos: string[]; audio: string[] };
  retention: Record<string, "fully_preserved" | "partially_preserved" | "fully_copy" | "partially_copy" | "reference" | "weak_reference">;
  guides: { source: { asset: string } | { takeTail: string } | { takeHead: string }; frameIdx: number; frames: number }[];
  control?: { kind: "canny" | "depth" | "hed" | "mlsd" | "pose"; video: string; strength: number };
  mask?: { video: string };                                 // 1 = regenerate
  resolvedConfig: GenConfig; briefId: string; takes: string[]; selectedTake?: string;
};

type Brief = { id: string; text: string; manifest: Record<string, string>;  // "<Picture 1>" -> asset id
               resolvedLook: LookSpec; compilerVersion: string; hash: string; routerLog: string[] };

type Take = { id: string; clipId: string; seed: number; steps: number; modelBuild: string;
              loras: string[]; template: string; latentUri: string; previewUri: string; masterUri?: string;
              metrics?: Record<string, number>; gpuSeconds: number;
              status: "queued" | "running" | "done" | "failed" };
```

Long Video Edit adds two types, described in section 8f.

---

## 5. Brief Compiler (look, performance, audio, retention)

**Principle:** settings carry the visual logic and the prompt carries the scene. H3 has no camera or look parameters, so each option is a tested phrase template placed in a fixed brief field, plus an optional deterministic post-process.

### 5a. Look and camera

| Control | H3 field | Template sketch (tune per option) | Post fallback |
|---|---|---|---|
| Genre | Style line, director paragraph | Noir: "low-key, hard single-source light, deep shadow, deliberate blocking" | none |
| Era | Style line, production design | 80s: "period wardrobe, props and signage, warm tungsten grade" | Era LUT |
| Camera body | Style line (render) | 35mm: "fine film grain, soft highlight roll-off". 8mm: "heavy grain, gate weave". DV: "consumer video look, clipped highlights" | Grain, gate weave, interlace filters |
| Lens | Style line (render) | Anamorphic: "oval bokeh, horizontal streak flares". Halation: "red glow around bright highlights" | Halation, flare filters |
| Aperture, focal length | Each `[Shot N]` | f/1.4: "very shallow depth of field". 85 mm: "compressed telephoto perspective" | none |
| Movement | Each `[Shot N]` | Dolly in: "the camera pushes in slowly at constant speed, then holds" | none |
| Tempo | Clip Planner, as shot count and holds | See 5d | Assembly trims |
| Lighting | Style line and shots | Window: "soft daylight from a large side window"; manual: angle, diffusion, color temperature, exposure | none |
| Palette | Style line, as named colors | Hex converted to nearest color names; optional swatch image as a style reference (costs a slot) | 3D LUT |

**Auto** fields are resolved by the planner LLM and written into `Brief.resolvedLook`, so the UI can show "Auto: Window light" and re-renders reproduce exactly.

### 5b. Performance and dialogue (replaces an emotion wheel)

- **Performance:** per shot, per subject: an emotion and an intensity become a concrete physical description tied to the subject tag, for example "`<Subject 1>` freezes, breath shallow, eyes widening". This uses visible action, not adjectives.
- **Dialogue:** lines are locked text in `<d>` tags with a speaker ID (S1, S2) and a delivery note outside the tags. The words never pass through the LLM. Voiceover lines state that lips stay closed.
- **Voices:** one audio reference per speaker gives timbre. When speaker assignment must be exact, keep one speaking character per clip.

### 5c. Audio direction (H3-native)

| Control | H3 field | Behavior |
|---|---|---|
| Soundscape | `overall_soundscape` | Auto-written from the shots (foley, ambience) or user text; 1 to 4 sentences |
| Music | `non_diegetic_music` | "H3" lets the model score; "none" or "external" writes N/A, and an external bed is mixed in post |
| Exact audio reuse | Audio reference marked fully_copy | Used by Long Video Edit to keep source dialogue timing (section 8) |

### 5d. Tempo, relative to the clip

Starting values (mine, to tune):

| Tempo | Typical hold | Minimum hold |
|---|---|---|
| Single shot | Whole clip | n/a |
| Calm | 4 to 6 s | 2.5 s |
| Dynamic | 2 to 3 s | 1.5 s |
| Chaotic | 1.2 to 1.8 s | 1.2 s (OpenH3-IR's floor) |

With a music bed, cuts snap to beats.

### 5e. Measure every option

Render a golden set per option (for example, 3 scenes x 3 seeds) and have a vision model judge whether the attribute is visible. Mark each option reliable, experimental (post fallback on by default) or hidden.

---

## 6. Clip Planner: seams, Sequel and Prequel

1. The planner runs `plan_clips` (section 2b) over the scene's shot cuts with the resolved `GenConfig`.
2. A boundary on a planned cut needs no guide: same subject definitions and references, and the cut hides the seam.
3. An **in-shot boundary** is continued with `MiniMaxH3AddGuide`: the previous take's last `overlapFrames` (default 22) plus its audio tail, at frame 0. At stitch, drop the overlap and crossfade about 4 to 6 frames of video and about 100 ms of audio (starting values).
4. **Sequel** is the same as an in-shot boundary, appended after a chosen take.
5. **Prequel** anchors the take's first 22 frames at `frame_idx` -22 of the new clip, then drops them at stitch.
6. **Drift controls:** cap the chain at `maxChainDepth`, re-inject identity references in every clip, apply an anti-burn LoRA at about 0.5 on later links (Comfy's suggestion), and never chain through turbo.

```mermaid
sequenceDiagram
  participant U as User
  participant API as Studio API
  participant BC as Brief Compiler
  participant C as ComfyUI
  participant P as Post
  U->>API: Add sequel to take T
  API->>API: Cut T's last 22 frames + audio tail
  API->>BC: Compile with same look, subjects, refs
  BC-->>API: Brief (shots re-timed from 0)
  API->>C: Render with AddGuide(T tail, frame_idx 0)
  C-->>API: Take T2
  API->>P: Stitch T + T2 (drop overlap, crossfade)
  P-->>U: Extended clip
```

---

## 7. Reference Router

The library size is a project setting (default 50, raise freely). H3 still takes at most 9 images, 3 videos and 3 audio clips, 12 files, per clip, so the router chooses per clip and the UI shows the result.

1. **Hard includes:** assets of every subject tagged in the clip's shots, the product hero, pinned assets. For Long Video Edit, the source chunk is always reference video 1.
2. **Compress:** auto-build labeled reference sheets (2x2 or 3x1 panels) when a subject has several angles, so one slot carries them all.
3. **Rank the rest** by tag match to the shots, then by continuity with the previous clip.
4. **Audio:** one voice per speaking character; audio always rides with at least one image or video.
5. **Budget tokens:** one full-size reference image costs roughly ten times the written brief (OpenH3-IR's measurement). Default `ref_image_size` to match; use max only for label-critical hero shots.
6. **Log** every choice to `Brief.routerLog`, shown as "References used in this clip".

---

## 8. Long Video Edit

**What it does:** you upload a long source video (5 minutes in the example below) and write one master prompt saying what should change. The app cuts the video into clips sized by the clip config and edits each clip with H3 under that same master prompt. It then reassembles the clips at the original timing, keeping the original audio by default.

**Expectation to state in the UI:** an H3 edit is a close remake, not a repaint of your frames. H3 watches the source and generates a new clip that follows it, so faces, small text and fine motion get redrawn. Masked edits keep more of the source exactly; for localized edits, chunks that don't contain the target pass through untouched.

### 8a. Pipeline

```mermaid
flowchart TD
  IN[Upload source + master prompt<br/>+ optional new refs] --> ING[Ingest: conform to 24 fps,<br/>extract audio, transcribe]
  ING --> SD[Shot detection]
  SD --> CH[Chunking with GenConfig<br/>edit caps, frame grid]
  CH --> AN[Per-chunk analysis<br/>VLM caption + transcript slice]
  AN --> SPEC[Edit planning: EditSpec<br/>types, targets, invariants]
  SPEC --> ROUTE[Route each chunk:<br/>passthrough / LUT / mask / control / ref2va]
  ROUTE --> PREV[Preview strip:<br/>4 to 6 sample chunks]
  PREV -->|approve| RUN[Full render, resumable]
  PREV -->|adjust spec| SPEC
  RUN --> QC[QC per chunk]
  QC -->|fail, up to 2 re-rolls| RUN
  QC --> ASM[Assemble at source timing<br/>source audio, seam crossfades]
  ASM --> OUT[Export; optional master pass]
```

### 8b. Steps

1. **Ingest.** Probe the file and conform it to 24 fps, since H3 reads reference video as 24 fps. Extract the audio track. Run speech recognition with timestamps, because the brief compiler cannot hear. Build low-res proxies for the UI.
2. **Shot detection.** Run a content-based cut detector (PySceneDetect or TransNetV2 class) to get the cut list, including fades.
3. **Chunking.** Run the Clip Planner (section 2b) with the job's `GenConfig` and two edit-specific rules:
    - **Chunk cap:** the source chunk is reference video 1, and total reference video must stay at 15 s or less. A chunk that starts inside a shot also carries a continuity tail of at least 2 s (H3's minimum reference clip), so in-shot chunks are capped at about 13 s. Chunks starting on a cut can use up to the clip config's max.
    - **Grid fit:** each chunk renders at the smallest grid length that covers it, borrowing frames from the next chunk; the borrowed frames are trimmed at assembly. Short shots are packed together, and their cut times go into the brief's `[Shot N]` timestamps.
4. **Per-chunk analysis.** A vision model reads sampled frames, and the transcript slice is attached. It records subjects, objects, setting, lighting, camera motion per shot, on-screen text, cut times inside the chunk, speakers, and whether each target from the master prompt is present.
5. **Edit planning.** An LLM turns the master prompt into an `EditSpec`: edit types, targets, replacements bound to new references, an invariants ("keep") list, any look change, and the audio policy. The user reviews and approves the spec before anything renders. Each chunk then gets an engine (8c).
6. **Brief per chunk.** Each brief opens with a global header that is byte-identical in every chunk, followed by a chunk body from the analyzer. The layout mirrors MiniMax's official Ref2VA editing example: subject definitions, a summary with task tags, retention analysis, and a timed detailed description (8e).
7. **Continuity.** A boundary on a source cut needs nothing extra. At an in-shot boundary, the previous output chunk's last 2 s go in as reference video 2, marked for continuation. The alternative is an `AddGuide` at frame 0, which needs verifying with the Ref2VA node. Use the same seed and the same replacement references across chunks.
8. **Preview strip.** Before committing a multi-hour run, render 4 to 6 sample chunks at final settings: the first, the last, one per target, and the highest-motion chunk. The user approves or adjusts the spec.
9. **Full render.** Queue every non-passthrough chunk, grouped by engine and checkpoint. Default to 1 take per chunk to bound time; QC triggers re-rolls. Chunks are independent and resumable.
10. **QC.** Check duration, cut alignment with the source, invariant preservation, and replacement identity (section 13). Re-roll a failing chunk up to 2 times, then flag it for manual review.
11. **Assemble.** Place outputs at their source timestamps, trim borrowed frames, and crossfade only at in-shot seams. Audio defaults to the original source track, bit-exact; use H3 audio only where the edit changes sound (dialogue rewrite, added effects). Optionally run a whole-video LUT to unify the grade, then the master pass per chunk if needed.

### 8c. Edit types and engines

| Edit type (from the master prompt) | Engine | How | Pass-through for chunks without the target? |
|---|---|---|---|
| Color or grade only ("teal and orange") | `lut_only` | 3D LUT over the whole video, no H3 | n/a, no GPU |
| Global restyle ("claymation", "film noir") | `edit_control`, or `edit_ref2va` | Fun ControlNet Union with depth or Canny from the source chunk locks structure and motion; the style goes in the brief. Or Ref2VA with the source as `<Video 1>` | No, every chunk |
| Relight, time of day, weather | `edit_ref2va`, optional depth control | Framing, blocking and subjects marked fully preserved; lighting changes | No |
| Product or object swap | `edit_mask`, fallback `edit_ref2va` | Track the object with a promptable video segmentation model to get a mask video; inpaint with Fun ControlNet (mask 1 = regenerate) plus the new product references | Yes |
| Wardrobe or identity swap | `edit_mask` or `edit_ref2va` | Person mask plus new identity references; soundtrack marked fully_copy to keep lip timing | Yes |
| Background replace | `edit_mask` | Inverse person mask | Per shot |
| Remove an object | `edit_mask` | Mask, and describe the clean background | Yes |
| Add an element ("falling snow", "our logo on the wall") | `edit_ref2va`, or `edit_mask` on a region | Everything fully preserved except the addition | Depends on where it appears |
| Rewrite dialogue | `edit_ref2va` with new audio | New lines (recorded or TTS) as audio marked fully_copy, plus a voice timbre reference; lips regenerated | Yes; flag as high risk |

Fun ControlNet Union works with both the fl2va and ref2va transformers and inpaints with a mask plus an optional source video. Keep guidance at 1, and raise the patch strength above 1 only if the output drifts from the control video.

### 8d. Worked example (illustrative numbers)

A 5-minute product video, master prompt "replace the glass bottle with our can, keep everything else".

- **Chunking:** `auto` at a 10.125 s target, with in-shot chunks capped near 13 s, gives roughly 26 to 30 chunks.
- **Routing:** suppose the analyzer finds the bottle in 11 chunks. Those 11 get `edit_mask` with the can's reference sheet; the rest pass through with no GPU.
- **Time (my estimate):** a chunk with a reference video roughly doubles the token count, so plan on about 10 to 20 minutes per 10 to 13 s chunk at 20 steps on one H100. That puts this job at roughly 2 to 4 hours for one take each.
- **Contrast:** a global restyle of the same video touches every chunk, so it is an overnight job (roughly 4 to 10 hours per take).

### 8e. Brief template for an edit chunk (sketch)

The bracketed section markers are app-side only and are stripped before the brief is sent to H3.

```text
[GLOBAL HEADER: identical in every chunk]
subject_definitions:
<Video 1> is the source footage for this segment.
<Audio 1> is the synchronized soundtrack of <Video 1>.
<Picture 1> is the replacement product: {canonical product description}.
<Subject 1> is the product shown in <Picture 1>.

summary:
[video editing + image reference + audio reuse] The target video is an edited
version of <Video 1>. {master prompt rewritten as one concrete instruction}.
Everything else in <Video 1> stays the same.

retention_analysis:
<Video 1>: fully_preserved except {targets}; camera framing and motion, cut timing,
people, setting and lighting are maintained.
<Audio 1>: fully_copy.
<Picture 1>: reference; <Subject 1> replaces {target} wherever it appears.

[CHUNK BODY: from the analyzer]
detailed_description:
The target video is in {source style} style.
[Shot 1] {source shot description, with the target written as <Subject 1>} ...
[Shot 2] At 00:03.250, the camera cuts to ...

overall_soundscape: {one or two sentences describing the source soundtrack}
non_diegetic_music: {as in the source, or N/A}
```

### 8f. Data model additions

```ts
type EditJob = {
  id: string; source: string;                  // Asset id of the uploaded video
  masterPrompt: string;
  spec?: EditSpec;                             // proposed by the LLM, approved by the user
  newRefs: string[];                           // replacement product, wardrobe, style frames
  config: GenConfig;                           // chunk sizing comes from here
  audioPolicy: "source" | "h3" | "mixed";
  chunks: string[];                            // Clip ids, owner = this job
  analysis: Record<string, ChunkAnalysis>;
  preview: { clipIds: string[]; approved: boolean };
  status: "ingesting" | "analyzing" | "planned" | "previewing" | "rendering" | "assembling" | "done" | "failed";
};

type EditSpec = {
  types: ("lut" | "restyle" | "relight" | "swap" | "wardrobe" | "background" | "remove" | "add" | "dialogue")[];
  targets: { name: string; description: string; segmentPrompt?: string }[];   // what to find and mask
  replacements: { target: string; subject: string }[];                        // target -> Subject with refs
  invariants: string[];                         // the "keep" list, repeated in every chunk
  look?: Partial<LookSpec>;
  instruction: string;                          // master prompt as one concrete instruction
};

type ChunkAnalysis = {
  caption: string;
  shots: { startS: number; description: string; camera: string }[];
  targetsPresent: Record<string, boolean>;
  onScreenText: string[]; transcript: string; speakers: string[]; motionScore: number;
};
```

### 8g. UI for Long Video Edit

```
+----------------------------------------------------------------------------------+
| Source: launch_film.mp4  5:02  24 fps        Clip size: Auto, target 10 s  [edit] |
| What should change?  [ Replace the glass bottle with our can. Keep everything else ]|
| Detected: product swap   Targets: glass bottle   Keep: people, set, lighting, cuts |
| New references: [can_front] [can_sheet]                       [Review edit plan]   |
+----------------------------------------------------------------------------------+
| Chunks  [01 pass][02 mask][03 pass][04 mask][05 mask][06 pass] ... [29 pass]       |
|         preview strip: 02, 05, 17, 29                 Estimate: 3 h 10 min, 1 take |
+------------------------------------------+---------------------------------------+
| Source                                   | Edited                                |
|            (compare slider, synced playback, audio from source)                  |
+------------------------------------------+---------------------------------------+
| Chunk 05: engine [mask v]  brief [view / edit]  [Re-roll]  [Use source instead]    |
+----------------------------------------------------------------------------------+
```

### 8h. API

| Method and path | Purpose |
|---|---|
| `POST /edit-jobs` | Upload a source, master prompt, new references and config |
| `POST /edit-jobs/{id}/analyze` | Ingest, shot detection, chunking, analysis, proposed spec |
| `PATCH /edit-jobs/{id}/spec` | Edit or approve the EditSpec |
| `PATCH /edit-jobs/{id}/chunks/{clipId}` | Override engine or brief, or skip a chunk |
| `POST /edit-jobs/{id}/preview` | Render the preview strip |
| `POST /edit-jobs/{id}/render` | Full run (resumable) |
| `POST /edit-jobs/{id}/chunks/{clipId}/reroll` | Re-roll one chunk |
| `POST /edit-jobs/{id}/assemble` | Stitch, audio, export |

---

## 9. Long Video Create (references only, no source video)

When there is no footage to remake, Long Video Create builds a long video (30 s to several minutes) from a master prompt, a target duration and a set of references: images, short videos and audio. Nothing is copied frame by frame. The references set identity, product, location, style, camera motion and voice, and the story planner invents the shots. It is a guided front door over Scene studio, so the output is an ordinary project whose scenes and clips you can edit afterwards.

### 9a. How it differs from Long Video Edit

| | Long Video Create | Long Video Edit |
|---|---|---|
| Timing comes from | The story planner and tempo, snapped to a music bed's beats if one is given | The source video's cuts |
| Content comes from | The master prompt and references | The source, changed by the master prompt |
| Role of reference video | Short clips for camera move, motion, style or product demo: followed, not copied | The source chunk, fully preserved except the change |
| Audio | H3 per clip, or an external music bed plus H3 effects | The source track by default |
| Checkpoint | ref2va when references attach; fl2va for text-only or keyframe clips | ref2va |
| Main risk | Consistency across many independently generated clips | Remake fidelity to the source |

### 9b. Inputs

- **Master prompt:** what the video is (story, product, message), the tone, and any beats that must appear.
- **Target duration, format and clip config** (section 2).
- **References with roles.** A vision model proposes each role and the user can change it: identity, product, location, style frame, camera move (short video), choreography (short video), product demo (short video), voice (audio), music bed (audio).
- **Optional:** a script or shot list, references pinned to specific beats, a hero end frame.

### 9c. How short reference videos are used

H3 takes at most 3 reference videos per clip, each 2 to 15 s and 15 s in total, so a longer reference is cut into tagged 2 to 15 s spans and only the relevant span is attached.

| Role | Mechanism | How it is briefed |
|---|---|---|
| Camera move ("orbit like this") | Ref2VA reference video, only in clips whose shots use that move | Follow the camera movement of the clip, not its content |
| Exact motion or choreography | Fun ControlNet pose (or depth) extracted from the short clip drives the new subject | Control strength 1, raised only if the output drifts |
| Style or grade | Reference video, or a still frame from it as a style image (much cheaper in tokens) | Palette, light and texture only |
| Product demo (real footage of it opening or in use) | Reference video for mechanism and motion, plus the product hero image for identity | Product geometry and mechanism preserved |
| A clip with useful sound | Its soundtrack wired as an audio reference | Timbre or ambience reference |

The router attaches a reference video only to clips whose shots need it. A source-length reference roughly doubles a clip's tokens, so it never rides along "just in case".

### 9d. Pipeline

```mermaid
flowchart TD
  IN[Master prompt + duration + format<br/>+ images, short videos, audio] --> ING[Ingest references: 24 fps,<br/>2-15 s spans, transcripts, role tags]
  ING --> OUT[Outline: beats with durations<br/>summing to the target]
  OUT -->|user edits| OUT
  OUT --> SH[Scenes and shots per beat<br/>tempo, look, performance, dialogue]
  SH --> CP[Clip Planner with GenConfig]
  CP --> RR[Reference Router per clip]
  RR --> BC[Briefs: identical global header<br/>+ per-clip body]
  BC --> PREV[Preview strip: hook, hero product,<br/>a middle clip, end card]
  PREV -->|approve| RUN[Full render, resumable]
  PREV -->|adjust| OUT
  RUN --> QC[QC: identity, label OCR,<br/>cut count vs tempo, seams]
  QC -->|fail| RUN
  QC --> ASM[Assemble: music bed, crossfades<br/>at in-shot seams, formats]
```

### 9e. Steps

1. **Ingest references.** Conform videos to 24 fps, cut long ones into tagged 2 to 15 s spans, write a canonical description for each subject, and transcribe audio.
2. **Outline.** An LLM turns the master prompt and duration into beats. For an ad that might be hook, reveal, demo, payoff and end card; for a story, acts. Each beat gets a duration and the subjects and references it needs, and the user edits the outline before anything else runs.
3. **Scenes and shots.** Each beat becomes shots with framing, movement, performance and locked dialogue. Auto look fields resolve once for the whole project, so every clip shares one look.
4. **Clips.** The Clip Planner runs over the shot cuts with the job's `GenConfig`.
5. **Briefs.** Every clip's brief opens with the same global header: subject definitions in canonical text, the look line, and invariants such as "the same can in every shot". The clip body holds its timed shots.
6. **Continuity.** Clips meet on hard cuts by default. In-shot seams use `AddGuide`. When a shot must flow and needs no references, the previous clip's last frame can be the next clip's first frame (FL2VA). Identity references are re-attached to every clip.
7. **Preview strip, full render, QC and re-rolls,** as in Long Video Edit.
8. **Assemble** with the music bed. When an external bed is used, clips render with `non_diegetic_music: N/A`, so H3 adds effects and ambience but no competing score. Then loudness, captions and per-platform exports.

### 9f. Worked example (illustrative numbers)

A 2-minute 9:16 product film. References: 4 product photos (packed into 1 or 2 reference sheets), 2 location images, one 5 s orbit camera clip, a voiceover timbre sample and a music bed.

- **Plan:** `auto` clip size at a 10 s target gives about 12 clips; the orbit clip rides only in the 2 clips that have orbit shots.
- **Time (my estimate):** about 5 to 10 minutes per image-reference clip and 10 to 20 minutes per video-reference clip on one H100 at 20 to 25 steps. With 2 takes each, that is roughly 2.5 to 5 hours, plus master passes for the chosen takes.

### 9g. Data model and API

```ts
type RefRole = "identity" | "product" | "location" | "style" | "camera_move"
             | "choreography" | "product_demo" | "voice" | "music";

type CreateJob = {
  id: string; masterPrompt: string; targetDurationS: number; aspect: Aspect;
  config: GenConfig;
  refs: { asset: string; role: RefRole; spans?: { t0: number; t1: number }[] }[];
  script?: string; musicBed?: string; endFrame?: string;
  outline?: { beat: string; durationS: number; subjects: string[]; refs: string[] }[];
  project?: string;                // the generated project (scenes, clips) once planned
  preview: { clipIds: string[]; approved: boolean };
  status: "ingesting" | "outlining" | "planned" | "previewing" | "rendering" | "assembling" | "done" | "failed";
};
```

| Method and path | Purpose |
|---|---|
| `POST /create-jobs` | Master prompt, duration, format, config, references |
| `POST /create-jobs/{id}/outline` | Ingest references and propose the outline |
| `PATCH /create-jobs/{id}/outline` | Edit beats, durations and pinned references |
| `POST /create-jobs/{id}/plan` | Scenes, shots and clips, written into a project |
| `POST /create-jobs/{id}/preview` | Render the preview strip |
| `POST /create-jobs/{id}/render` | Full run (resumable) |
| `POST /create-jobs/{id}/assemble` | Music bed, exports |

### 9h. UI

```
+-------------------------------------------------------------------------------------+
| New long video   Length [2:00]   Format [9:16]   Clip size [Auto, target 10 s]       |
| What is this video?  [ A fast, premium launch film for our sparkling can ...       ] |
| References  [can_front: product] [can_sheet: product] [rooftop: location]            |
|             [orbit.mp4 0:00-0:05: camera move] [vo.wav: voice] [bed.mp3: music]       |
|                                                               [Draft the outline]    |
+-------------------------------------------------------------------------------------+
| Outline  1 Hook 0:00-0:08 | 2 Reveal 0:08-0:20 | 3 Taste 0:20-0:45 | ... | End card   |
|          drag a beat edge to resize it; click a beat to pin references               |
+-------------------------------------------------------------------------------------+
| Plan: 12 clips, 2 use orbit.mp4       Estimate: 3 h 40 min, 2 takes      [Preview]   |
+-------------------------------------------------------------------------------------+
```

---

## 10. Post tools on any take

| Tool | Implementation | Expectation |
|---|---|---|
| Sequel / Prequel | Section 6 | Continues the shot; drift grows with each link |
| Edit region | Paint a mask; regenerate with a latent noise mask at the same seed and brief | The rest of the clip holds |
| Edit by instruction | Ref2VA with the take as `<Video 1>`, everything fully preserved except the change | Close remake |
| Change palette | 3D LUT via FFmpeg, instant preview | Deterministic, no GPU |
| Master | Regenerate-2K-IC with the unchanged brief, to 1080p, 2K or 4K | Faces, lettering and lip sync follow the draft |
| Reframe | Re-render at the new aspect; crop only as a fallback | Cropping 16:9 to 9:16 loses most of the frame |

---

## 11. Studio UI

```
+------------------+-------------------------------------------+-----------------------+
| Library          | [Scene] [Long create] [Long edit]         | Inspector             |
|  Cast   @maya    |  Scenes: [S1 12 s *] [S2 31 s ~] [S3 .]   |  Clip size            |
|  Product @can    |  +-------------------------------------+  |   Auto  target 10 s   |
|  Locations       |  |   Preview: selected take            |  |   min 5.2  max 15.1   |
|  Looks           |  +-------------------------------------+  |  Film setup           |
|  Voices, music   |  Clips: [c1 10.1 s][c2 12.3 s][c3 8.7 s]  |   Genre  Era  Tempo   |
|                  |  Shots: 1 Wide 0.0 | 2 Macro 2.5 | ...    |  Camera (this shot)   |
|                  |                                           |  Light / Palette      |
|                  |                                           |  Audio: soundscape,   |
|                  |                                           |   music, dialogue     |
|                  |                                           |  References used (6)  |
+------------------+-------------------------------------------+-----------------------+
| Timeline: clips | takes | music bed     [Add prequel]   ...   [Add sequel]   Estimate |
+--------------------------------------------------------------------------------------+
```

**Interaction rules**

- **Clip size is visible and editable** at three levels: the project default in settings, a scene override in the inspector, and a per-clip override on the clip card. Changing it re-plans clips (no GPU) and marks affected takes stale. Show section 2c's cost-versus-seams hint beside the control.
- **Overrides are marked.** Any overridden field shows a marker and a "Reset to project" action.
- **Auto shows its answer** after compile, for example "Auto: 3 clips of 10.1 s".
- **Cost before generate.** Show estimated GPU time and queue position.
- **@ tagging** in prompts offers library subjects.
- **Take picker:** a grid of seeds per clip, number keys to pick, then "Use for master".
- **Brief tab:** the compiled brief read-only, with "Edit as text". A hand-edited brief is marked custom, and recompiling warns before overwriting it.
- **Consistent action names:** "Add sequel" produces "Sequel added", and "Change palette" produces "Palette changed".

---

## 12. Backend, ComfyUI and scheduling

**Scene studio endpoints** (Long Video Edit's are in 8h, Long Video Create's in 9g):

| Method and path | Purpose |
|---|---|
| `POST /projects`, `PATCH /projects/{id}/config`, `PATCH /projects/{id}/look` | Project, clip config, look |
| `POST /projects/{id}/assets` | Upload; conform video to 24 fps, trim reference clips to 2 to 15 s, transcribe audio |
| `POST /projects/{id}/subjects` | `@handles` with canonical text |
| `POST /projects/{id}/scenes`, `PATCH /scenes/{id}` | Scene CRUD, with config overrides |
| `POST /scenes/{id}/plan` | Shot plan from prompt, tempo and duration |
| `POST /scenes/{id}/compile` | Clips, briefs, router logs; no GPU |
| `GET /scenes/{id}/estimate` | GPU time and queue position |
| `POST /scenes/{id}/render` | Render the clips' takes |
| `POST /takes/{id}/sequel`, `/prequel`, `/edit`, `/grade`, `/master` | Take tools |
| `POST /projects/{id}/assemble` | Order, music bed, formats |
| `WS /events` | Progress, previews, failures |

**ComfyUI templates** are kept in API format, with a parameter map per template and a version stored on every take:

| Template | Checkpoint | Used for |
|---|---|---|
| `h3_fl2va_clip.json` | fl2va | Text or keyframe clips |
| `h3_ref2va_clip.json` | ref2va | Reference clips |
| `h3_continue_guide.json` | either | In-shot seams, Sequel, Prequel |
| `h3_mask_regen.json` | either | Region edit on a take |
| `h3_ref2va_edit.json` | ref2va | Long Video Edit `edit_ref2va` |
| `h3_fun_control.json` | ref2va + Fun ControlNet patch | `edit_control` |
| `h3_fun_inpaint.json` | ref2va + Fun ControlNet patch | `edit_mask` |
| `h3_ic_master.json` | ref2va + IC LoRA | Master pass |

**Scheduling on one H100:**

- **Group by checkpoint and patch.** A switch reloads about 40 GB at pruned BF16, so drain all queued jobs for the loaded checkpoint first. Most edit work runs on ref2va, which helps.
- **Phase the LLM.** Planning, analysis and brief compiles run as a batch while the LLM (and the vision model) is loaded; stop them before rendering.
- **Interactive first.** Scene previews and preview strips run ahead of long-edit bulk renders at job boundaries; bulk renders and masters run overnight.
- **Resumable.** Each chunk's take is written atomically with its brief hash. A crashed overnight run restarts at the first missing chunk.
- **Estimator.** Tokens = latent frames x (W/32) x (H/32), plus reference tokens (a source chunk roughly doubles them). Fit `time = a x steps x tokens^2 + b x steps x tokens + c` on your own logs and refit as they grow.

**Director mode** (agent): script, then scenes, shots, resolved look, compile, drafts, QC, a human approval interrupt, masters and assembly. Everything it makes is an ordinary project you can edit, so an agent graph with an approval interrupt (LangGraph-style) fits.

---

## 13. Quality checks

| Check | Method | Applies to |
|---|---|---|
| Control reliability | Vision-model judge on a golden set per option | Look compiler (5e) |
| Identity consistency | Image-embedding similarity to the subject's hero references | Scenes, extend chains, swaps |
| Label legibility | OCR on product frames against expected text | Product shots |
| Seam quality | Frame difference and audio level jump at stitched joins | In-shot seams |
| Cut adherence | Shot-boundary detection versus planned or source cut times | All clips; strict for edits |
| Invariant preservation | Similarity to the source outside the mask (SSIM or LPIPS) | Long Video Edit mask and ref2va engines |
| Duration match | Output frames versus source span after trimming | Long Video Edit |
| Style flicker | Color and texture statistics across chunk boundaries | Global restyles |
| Regression | Re-render fixed golden projects on every compiler, template or model change | Everything |

---

## 14. Milestones

Ordered by dependency; each has an exit test.

1. **Clip config, Clip Planner and Brief Compiler** for scene studio.
    - Exit: one scene renders as 1 to 3 clips under each policy, with cut-only seams.
2. **Library, subjects and Reference Router,** with auto reference sheets.
    - Exit: the same product and character hold across three scenes.
3. **In-shot seams, Sequel and Prequel.**
    - Exit: in 8 of 10 test scenes, seams are not noticeable at normal playback.
4. **Long Video Create:** reference ingest with role tagging, outline editor, plan to project, preview strip, music-bed assembly.
    - Exit: a 2-minute 9:16 product film from a master prompt and references renders overnight, with the product consistent in every clip.
5. **Long Video Edit v1:** ingest, shot detection, chunking, analysis, EditSpec review, preview strip, and the `lut_only`, `passthrough` and `edit_ref2va` engines, with source-audio assembly.
    - Exit: a 2-minute relight edit renders overnight unattended, with cuts aligned to the source.
6. **Long Video Edit v2:** `edit_mask` with video segmentation, `edit_control` with depth or Canny, QC-driven re-rolls.
    - Exit: a 5-minute product swap where untouched chunks are bit-identical to the source and swapped chunks pass the invariant check.
7. **Post tools and assembly:** palette LUT, region edit, master pass, multi-format export, estimator.
8. **Director mode.**

---

## 15. Risks and open questions

**Risks**

- **Edits are remakes.** Faces, small text and fine motion get redrawn. Prefer the mask engine when exactness matters, and say so in the UI.
- **Edit resolution.** Reference video is downscaled to the 768 px class, so edited chunks start at draft resolution; the master pass per chunk adds cost.
- **Style flicker** across chunk boundaries in global restyles. Mitigate with the identical global header, fixed seed, continuity tails and a whole-video LUT.
- **Lip sync** on regenerated faces, especially for dialogue rewrites.
- **Time.** Long edits scale roughly linearly with length and with the number of touched chunks. Always show the estimate and run the preview strip first.
- **Untested combinations.** AddGuide with the Ref2VA node, and Fun ControlNet inpainting combined with extra reference videos, need verifying in your build before you depend on them.
- **Rights and licensing.** Edit only footage you own or have rights to. If the app serves other users, the H3 Community License requires commercial products to display "MiniMax H3" in their UI (section IV.2), and the territory rules apply to where outputs are used.

**Open questions**

- Single-user or multi-user? This changes the scheduler, quotas and licensing.
- What is the longest source video you want to support? The design is linear, but past roughly 10 minutes the UI needs chunk paging and a resumable upload.
- For Long Video Edit, should audio ever be regenerated by default, or is the source track always kept unless the edit is a dialogue rewrite?
- What backend stack sits in front of ComfyUI?

---

## Appendix A. Higgsfield Cinema Studio 4.0, as UX reference

From Higgsfield's [Cinema Studio 4.0 guide](https://higgsfield.ai/blog/cinema-studio-4-0-complete-guide) and [help center](https://higgsfield.ai/creator-hub/help-center/tools/how-do-i-use-cinema-studio). These are the controls users will compare against; the H3 version of each is in section 5.

| Group | Cinema Studio 4.0 | H3 Studio equivalent |
|---|---|---|
| Film setup | Genre (7), era (60s to 2020s), tempo (Auto, Chaotic, Dynamic, Calm, Single shot) | Same options, compiled into the brief and the Clip Planner |
| Camera | 4 bodies, 5 lenses, 3 apertures; per shot | Same, compiled per shot, with post fallbacks |
| Movement | 30+ presets, one per shot | Movement preset library |
| Performance | Emotion wheel (8) tagged to `@character` | Performance per subject per shot (5b) |
| Look | 50+ palettes, 6 lighting presets or manual | Same, plus LUT post |
| References | Up to 50 per generation | Library of any size; router picks at most 9/3/3 per clip |
| Length | Up to 30 s per generation | Configurable clips on H3's grid; scenes of any length |
| Extend | Sequel and Prequel | Section 6 |
| Edit | Edit Video, Change Color Palette | Region edit, instruction edit, LUT; plus Long Video Edit |
| Not in Cinema Studio | n/a | Locked dialogue, audio fields, retention markers, frame guides, control video |

## Appendix B. H3 frame grid (24 fps)

| Frames | Seconds | Frames | Seconds | Frames | Seconds |
|---|---|---|---|---|---|
| 124 | 5.167 | 209 | 8.708 | 294 | 12.250 |
| 141 | 5.875 | 226 | 9.417 | 311 | 12.958 |
| 158 | 6.583 | 243 | 10.125 | 328 | 13.667 |
| 175 | 7.292 | 260 | 10.833 | 345 | 14.375 |
| 192 | 8.000 | 277 | 11.542 | 362 | 15.083 |

---

## Sources

- MiniMax, [MiniMax-H3 repository](https://github.com/MiniMax-AI/MiniMax-H3): checkpoints, reference limits, Ref2VA editing example, languages.
- Comfy, [MiniMax H3 overview](https://docs.comfy.org/tutorials/video/minimax/minimax-h3.md): resolution, frame grid, clip length, chaining, steps, attention.
- Comfy, [MiniMax H3 native workflows](https://docs.comfy.org/tutorials/video/minimax/minimax-h3-native.md): R2V wiring, Add Guide, latent noise masks.
- Comfy, [MiniMax H3 prompt guide](https://docs.comfy.org/tutorials/video/minimax/minimax-h3-prompt-guide.md): brief fields, shots and cuts, dialogue, audio fields.
- Comfy, [Fun ControlNet Union](https://docs.comfy.org/tutorials/video/minimax/minimax-h3-fun-controlnet.md): control video and mask inpainting on fl2va and ref2va.
- [OpenH3-IR](https://github.com/ruashots/open-h3-ir): brief compiler, shot-hold floor, reference token cost, edit-as-remake behavior, license summary.
- Higgsfield, [Cinema Studio 4.0 guide](https://higgsfield.ai/blog/cinema-studio-4-0-complete-guide) and [AI Long Video Generator](https://higgsfield.ai/ai-long-video-generator): UX reference.