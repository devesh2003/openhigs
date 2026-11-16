# H3 Studio API contract (backend :8001, proxied by nginx under the same origin)

All JSON. No auth. Media is served under `/media/...` (relative URLs in responses).

## GET /api/config
```json
{
  "aspect_ratios": ["auto","21:9","16:9","4:3","1:1","3:4","9:16"],
  "draft_sizes": {"21:9":[1504,640],"16:9":[1344,768],"4:3":[1152,864],"1:1":[992,992],"3:4":[864,1152],"9:16":[768,1344]},
  "legal_frames": [124,141,158,175,192,209,226,243,260,277,294,311,328,345,362],
  "fps": 24,
  "duration_range": [5,15],
  "qualities": [{"id":"fast","label":"Fast","steps":8},{"id":"standard","label":"Standard","steps":20},{"id":"high","label":"High","steps":28}],
  "creativity": ["restrained","balanced","bold","extreme"],
  "limits": {"images":9,"videos":3,"audios":3,"total":12,"prompt_chars":7000,"takes":4},
  "upscale_resolutions": ["1080p","2k"],
  "llm_ready": true, "comfy_ready": true, "gpu_ready": true
}
```
Duration snapping rule: requested seconds s -> smallest legal frame count f with f/24 >= s (cap 362). Show "10 s -> 10.125 s (243 frames)".

## POST /api/uploads  (multipart/form-data, field `file`)
Returns an Upload:
```json
{"id":"u_ab12","kind":"image|video|audio","filename":"bottle.png","url":"/media/uploads/u_ab12.png",
 "thumb_url":"/media/uploads/u_ab12_thumb.jpg","width":2048,"height":2048,"duration_s":null}
```

## POST /api/generate
Request:
```json
{
  "prompt": "string (<=7000 chars, may contain @name tags and @speaks(\"...\"))",
  "enhance": true,
  "duration_s": 8,
  "aspect": "auto|21:9|16:9|4:3|1:1|3:4|9:16",
  "quality": "fast|standard|high",
  "takes": 1,
  "seed": null,
  "music": "auto|none",
  "creativity": "restrained|balanced|bold|extreme",
  "shots": "auto",                     // or integer 1..10
  "references": [{"upload_id":"u_ab12","name":"bottle"}],   // images, videos, audios; name is the @name
  "start_frame": null,                 // upload_id of an image, optional
  "end_frame": null                    // upload_id of an image, optional
}
```
Response: `{"jobs":[Job, ...]}` (one job per take).

## Job object
```json
{
  "id":"j_123", "kind":"draft|upscale", "parent_id":null,
  "status":"queued|running|done|error|cancelled",
  "progress":0.42, "stage":"Writing brief|Encoding|Sampling 12/20|Decoding|Upscaling window 1/2|Done",
  "queue_position": 0,
  "params": { ...the generate request... },
  "brief": "compiled Context-IR brief text or null",
  "seed": 123456,
  "width":1344, "height":768, "frames":243, "duration_s":10.125,
  "video_url":"/media/outputs/j_123.mp4", "thumb_url":"/media/outputs/j_123.jpg",
  "resolution":"768p|1080p|2k",
  "error": null,
  "created_at":"2026-11-16T03:00:00Z", "finished_at": null, "elapsed_s": 312.4,
  "upscales": [{"resolution":"2k","job_id":"j_456","status":"running","progress":0.3,"video_url":null}]
}
```

## GET /api/jobs  -> `{"jobs":[Job,...]}` newest first (drafts only; upscales embedded in `upscales`)
## GET /api/jobs/{id} -> Job
## POST /api/jobs/{id}/upscale  body `{"resolution":"1080p|2k"}` -> Job (kind=upscale)
## POST /api/jobs/{id}/cancel -> Job
## DELETE /api/jobs/{id} -> `{"ok":true}`
## GET /api/health -> `{"ok":true,"comfy":true,"llm":true,"gpu":true}`

## WS /ws
Server pushes `{"type":"job","job":Job}` on every change (including upscale jobs, which carry `parent_id`).
Client may send nothing. Reconnect with backoff.

---

# Assets, clipping and styles (v2)

All existing endpoints keep working unchanged. An Asset is an Upload that persists in the library.
Every Upload/Asset id is usable as `references[].upload_id`, `start_frame` and `end_frame` in /api/generate.

## Asset object
```json
{"id":"u_ab12","kind":"image|video|audio","filename":"bottle.png","name":"bottle",
 "url":"/media/uploads/u_ab12.png","thumb_url":"/media/uploads/u_ab12_thumb.jpg",
 "width":2048,"height":2048,"duration_s":null,"size":123456,
 "is_asset":true,"source_id":null,"clip":null,"created_at":"2026-11-16T05:00:00Z"}
```
`clip` is `{"start_s":3.2,"end_s":9.7}` for clipped media, else null. `source_id` is the media the clip was
cut from (its immediate parent, which may itself be a clip) and `clip` times are relative to it.
`styles` in /api/config lists real profiles only; `"none"` is always accepted and the UI shows it as "No style".
`name` defaults to the filename stem, sanitized to `[a-z0-9-_]` (max 40 chars), and is the suggested `@name`.
Upload responses (POST /api/uploads) now also include `name`, `size`, `is_asset:false`, `source_id`, `clip`, `created_at`.

## GET /api/assets?kind=image|video|audio   -> `{"assets":[Asset,...]}` newest first (kind optional)
## POST /api/assets  (multipart: `file`, optional `name`) -> Asset   (same validation as /api/uploads, 500 MB cap)
## PATCH /api/assets/{id}  body `{"name":"hero-bottle"}` -> Asset (400 if the name has no letter or digit)
## DELETE /api/assets/{id} -> `{"ok":true}`; 409 `{"detail":"..."}` if a queued/running job uses it
## POST /api/assets/{id}/save -> Asset    (promote an existing non-asset Upload or clip into the library)
## POST /api/assets/{id}/analyze -> Asset (re-run the video breakdown; 400 unless a 2-15 s video)

Uploads/Assets that are 2-15 s videos carry `"analysis": {"status": "none|pending|running|done|error|stale",
"text": "..."}` (null for other media): a timestamped breakdown written by the LLM after watching the clip.
It is produced in the background after upload/clip and used as brief context when Enhance is on.

## POST /api/clip
Trim a video or audio Upload/Asset to a sub-range. Output is re-encoded for H3: video h264 24 fps
(yuv420p, source resolution capped to 1920 on the long side) with AAC audio if the source has audio;
audio sources become 48 kHz AAC in .m4a.
```json
{"source_id":"u_ab12","start_s":3.2,"end_s":9.7,"save_as_asset":true,"name":"pour-closeup"}
```
-> Upload/Asset of the clip (`is_asset` = save_as_asset). Rules: 2.0 <= end_s - start_s <= 15.0,
0 <= start_s < end_s <= source duration (+0.05 s tolerance). 400 with a clear message otherwise.
Typical latency: 1-10 s.

## Styles (director profiles for the prompt enhancer)
`GET /api/config` gains:
```json
"styles":[{"id":"commercial","label":"Premium commercial","description":"..."}, ...],
"default_style":"commercial",
"shot_modes":["auto","writer"]
```
`POST /api/generate` accepts two new optional fields:
- `"style"`: a style id or `"none"` (default `"commercial"`). Only applies when `enhance` is true.
- `"shots"`: as before (`"auto"` or 1..10) plus `"writer"`. `"auto"` now means a professional
  multi-shot count chosen from the duration (5 s: 3 shots, 8 s: 4, 10 s: 5, 12-15 s: 6; 1 shot when an
  end frame is set). `"writer"` lets the LLM decide freely (the old auto).
Default `creativity` in the UI becomes `"bold"`.

# Cinematic studio (v3), prefix `/api/studio`

Response shapes are defined in [`studio/frontend/src/cine/types.ts`](../studio/frontend/src/cine/types.ts)
(`ProjectBundle`, `Scene`, `Clip`, `Subject`, `Take`, ...). Errors are `{"detail": "..."}` with 400/404;
compile returns 409 `{"detail": {"message", "customClips"}}` when hand-edited briefs would be replaced.
PATCH bodies deep-merge; a `null` leaf resets that setting to the inherited value.

| Method and path | Purpose |
|---|---|
| `GET /options` | Look library (director, genre, era, tempo, camera body, lens, aperture, lighting, palette, movement, framing, emotion), defaults, frame grid, cost table |
| `GET /projects`, `POST /projects {name}` | List, create (returns `ProjectBundle`) |
| `GET/PATCH/DELETE /projects/{pid}` | Bundle; patch `{name, config, look, audio}` |
| `POST /projects/{pid}/subjects`, `PATCH/DELETE /subjects/{sid}` | `@handle`, kind, descriptor, details, assets, voice, pinned |
| `POST /projects/{pid}/scenes`, `PATCH/DELETE /scenes/{sid}` | Title, prompt, durationS, configOverrides, lookOverrides, shots |
| `POST /projects/{pid}/scenes/reorder {ids}` | Scene order |
| `POST /scenes/{sid}/plan {method: llm|heuristic, force}` | Shot plan (then an automatic compile) |
| `POST /scenes/{sid}/compile {overwriteCustom}` | Clips, routed references, briefs (no GPU) |
| `GET /scenes/{sid}/estimate` | GPU seconds for unrendered clips, jobs ahead |
| `POST /scenes/{sid}/render {clipIds?, takes?}` | Queue takes (in-shot clips wait for their predecessor's take) |
| `POST /scenes/{sid}/stitch {resolution: draft|1080p|2k}` | Assemble the selected takes |
| `PATCH /clips/{cid} {configOverrides, brief, selectedTake, retention}` | Clip overrides; `brief: null` reverts a hand edit |
| `POST /clips/{cid}/render`, `DELETE /clips/{cid}` | One clip; delete sequel/prequel clips |
| `POST /takes/{tid}/sequel|prequel {prompt, seconds}` | Extend a take with an AddGuide-anchored clip |
| `POST /takes/{tid}/master {resolution}`, `POST /takes/{tid}/cancel`, `DELETE /takes/{tid}` | Take tools |

Takes are jobs with `kind: "clip"`, `scope: "studio"`, `clip_id` and `take`; they and their masters
arrive on `/ws` as `{"type":"job"}` messages, and any studio change publishes
`{"type":"studio","project_id","scene_id?"}` (refetch the bundle). `GET /api/jobs` lists generator
drafts only. Studio renders run at priority 1: generator jobs always go first, and studio batches are
grouped by checkpoint.
