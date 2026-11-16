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
