# OpenHigs

A self-hosted, Higgsfield-style AI video studio on a single NVIDIA GPU. Write a prompt, attach product
images, clips or audio, pick duration, aspect ratio and quality, and get a 768p video with native audio
from **MiniMax H3**. Like the clip? Upscale it to 1080p or 2K.

- **UI**: minimal dark studio, local single-user workflow. Prompt with `@name` reference tags and `@speaks("...")` dialogue
  locks, references tray (9 images, 3 videos, 3 audio), start/end keyframes, duration 5-15 s, aspect
  ratios 21:9 to 9:16 (or auto from your reference), Fast/Standard/High quality, takes, seed, music and
  creativity controls, live progress, gallery, upscale menu.
- **Context-IR (prompt enhancer)**: [OpenH3-IR](https://github.com/ruashots/ComfyUI-OpenH3-IR) compiles
  your request into the structured brief H3 expects, using **Qwen3.8-27B abliterated**
  ([huihui-ai](https://huggingface.co/huihui-ai/Huihui-Qwen3.8-27B-abliterated)), quantized here to AWQ
  4-bit (55.6 GB to 19 GB) and served by vLLM with a 64k context. The endpoint is OpenAI-compatible and
  usable on its own.
- **Base model**: MiniMax H3 Ref2VA / FL2VA (pruned FP8) in ComfyUI.
- **Upscaler**: NVIDIA's [Open-H3-Regenerate-2K-IC](https://huggingface.co/Efficient-Large-Model/Open-H3-Regenerate-2K-IC),
  which keeps the draft in context so faces, lip sync and label text survive. Clips longer than 5.2 s are
  upscaled in 124-frame windows and joined.

```
Browser :8080 (loopback) ──> nginx ──> static UI
                     └──> Studio API (FastAPI :8001) ──> ComfyUI :8188 (localhost)
                                                            ├─ OpenH3-IR ──> vLLM :8000 (loopback, API key)
                                                            ├─ MiniMax H3 768p draft
                                                            └─ Regenerate-2K-IC upscale (1080p / 2K)
```

## Mock demo (no GPU or API keys)

The screenshots show the actual Generator UI with three synthetic examples: **Mist** (product),
**Ember** (lighting study), and **Dusk** (landscape). The sample clips are placeholders, not MiniMax H3 output.

![OpenHigs generator with three synthetic sample jobs](docs/screenshots/generator.jpg)

![Video details showing the sample frame, prompt, seed and duration](docs/screenshots/render-details.jpg)

Run the browser-only demo on Node.js 22.12+:

```sh
cd studio/frontend
npm ci
VITE_DEMO_ONLY=1 npm run build
npm run preview -- --host 127.0.0.1
```

Open the local URL Vite prints. Type a prompt, click **Generate**, then open the result or use the
seeded sample cards. The mock runs in the browser, resets when reloaded and has no GPU, database,
or API keys. The hosted generator preview does not run Cinematic Studio, Director or Inpaint.
For real rendering, use the separate GPU setup below.

## Requirements

| | |
|---|---|
| GPU | 1x NVIDIA H100 80 GB (or another >= 80 GB card; tested on H100 SXM) |
| Driver | NVIDIA >= 580 (CUDA 13 runtime), `nvidia-smi` working |
| OS | Ubuntu 22.04 or 24.04, a user with sudo |
| Disk | ~275 GB free (weights ~195 GB, environments ~40 GB), plus the size of a backup if you restore one |
| RAM | 128 GB+ recommended (quantization and model offload) |
| Network | Outbound access for packages and weights. No inbound UI, model, or API ports needed. |

## Setup from scratch

```bash
git clone https://github.com/devesh2003/openhigs.git
cd openhigs
./setup.sh
```

That's it. The script is idempotent: re-run it any time, or after a failure, and it picks up where it
stopped. On a fresh H100 box it takes roughly 1.5-2 hours, most of it the ~175 GB download and the
~50 minute LLM quantization. Moving from another server? Add `--restore <backup folder>` to bring your
projects, renders and settings along (see [Backup and moving to a new server](#backup-and-moving-to-a-new-server)).
To skip the quantization and use a pinned community AWQ build instead:

```bash
LLM_QUANTIZE=0 ./setup.sh
```

The UI and LLM bind to loopback by default:

```
Studio UI:     http://127.0.0.1:8080/
LLM endpoint:  http://127.0.0.1:8000/v1  (model qwen3.8-27b-abliterated, key in .env)
```

For a remote machine, use SSH forwarding rather than opening the ports:

```sh
ssh -N -L 8080:127.0.0.1:8080 user@your-server
```

Existing installs can keep their configured `HTTP_PORT` but the generated site now binds only to
loopback. The installer no longer removes unrelated nginx sites or opens Studio's data folder for
nginx to read. Review existing filesystem permissions separately; this update does not reset them.
Do not expose vLLM, ComfyUI, or the Studio API directly. If a remote reverse proxy is necessary,
enforce TLS and authentication for the UI, API, media, and WebSocket paths; do not reuse a public
GPU or test VM for production. Review `/etc/nginx/openhigs.d/*.conf` before enabling a custom proxy.

### What `setup.sh` does

| Step | |
|---|---|
| `system` | apt packages (ffmpeg, nginx, build tools), Node.js 22, [uv](https://github.com/astral-sh/uv) |
| `gpu` | Checks the GPU. Single GPUs sliced out of HGX/NVSwitch hosts sometimes sit at *Fabric State: In Progress*, which makes every CUDA call fail with error 802; the script detects this and stops unless a dedicated single-GPU host explicitly opts in with `H3_NVLINK_DISABLE=1`; that workaround reloads the driver with NVLink disabled (`/etc/modprobe.d/nvidia-nvlink-disable.conf`), which a single GPU does not need |
| `env` | Creates `.env` from `.env.example` and generates the LLM API key |
| `models` | Downloads every weight at the revision pinned in [`models.lock`](models.lock), in parallel |
| `comfyui` | ComfyUI and the custom node packs at the commits in [`comfyui/nodes.lock`](comfyui/nodes.lock), PyTorch 2.14 (CUDA 13), model links |
| `llm` | vLLM 0.33 and llm-compressor 0.15 environments |
| `llm-quantize` | AWQ W4A16 quantization of Qwen3.8-27B abliterated ([`llm/quantize_awq.py`](llm/quantize_awq.py)); falls back to the community AWQ build if it fails |
| `studio` | Backend environment, frontend build, workflow unit tests |
| `director` | The Director agent: Codex CLI (pinned), `director-venv` (OpenCV/insightface metrics and faster-whisper speech-to-text workers) with their face and speech models, and the Codex `director` profile |
| `services` | Installs and starts `openhigs-vllm`, `openhigs-comfyui`, `openhigs-studio` (systemd) and the nginx site (with a password if `STUDIO_PASSWORD` is set or `/etc/nginx/.studio_htpasswd` exists, plus any server-specific locations in `/etc/nginx/openhigs.d/*.conf`) |
| `check` | [`scripts/healthcheck.sh`](scripts/healthcheck.sh) |

Run or skip individual steps:

```bash
./setup.sh --only models,comfyui
./setup.sh --skip llm-quantize
```

Everything is installed inside the repo folder (`ComfyUI/`, `weights/`, `llm/`, `logs/`, `studio/data/`,
`director-venv/`, all gitignored; the Director keeps its run logs in `~/director` and its profile in `~/.codex`), so you can clone it anywhere. Put the clone on a large disk.

## Using it

Open `http://127.0.0.1:8080/` (or use the tunnel below), write a prompt, drop references into the tray and press **Generate**.

- Name references and mention them in the prompt: `@bottle rotates on black velvet`.
- Lock exact dialogue with `@speaks("First one's on the house.")`.
- **Enhance prompt** (on by default) runs the Context-IR compiler. If the LLM is down, jobs fall back to
  your raw prompt instead of failing.
- **Upscale** on a finished card renders a 1080p or 2K version beside the 768p draft.

### Assets and clipping

- **Assets** (top bar) is a persistent library of images, videos and audio. Upload once, reuse in any
  generation, rename (the name becomes the suggested `@name`) or delete.
- When attaching references you can **Upload to assets** or **Choose from assets**.
- **Clip** a video or audio file in the preview player: drag the in/out handles (or press `I` / `O`),
  loop the selection, then attach the clip (and optionally save it as a new asset). H3 accepts 2-15 s per
  clip, so anything longer opens the clipper automatically. Clips are re-encoded to H.264 at 24 fps.

### Styles and multi-shot

The prompt enhancer writes a professional, multi-shot brief by default:

- **Style** picks a director profile ([`studio/backend/workflows/styles.json`](studio/backend/workflows/styles.json)):
  Premium commercial (default), Cinematic film, Luxury & beauty, Energetic social, Natural documentary,
  or none. Profiles describe camera, light, pacing, performance and sound habits in H3's own camera
  vocabulary and fill whatever your prompt leaves open; anything you state explicitly still wins.
- **Shots: Auto** pins a multi-shot edit from the length (5 s: 3 shots, 8 s: 4, 10 s: 5, 12-15 s: 6;
  one shot when an end frame is set). **Writer decides** lets the LLM choose, or pin 1-10 yourself.
- **Creativity** defaults to *bold*.

**Reference videos are watched in full.** When Enhance is on, the same Qwen3.8 VL model watches each
reference clip as native video (vLLM video input, 32 sampled frames) and writes a timestamped breakdown:
shots and cuts, subjects, actions, camera moves in H3's vocabulary, setting and light, readable on-screen
text and pace. It runs in the background right after a 2-15 s video is uploaded or clipped (about 5 s
per clip), is cached per asset (`analysis` on the asset), and is handed to the brief writer as context
under your request, so "recreate @ad shot for shot with my product" keeps the original's timing and
camera. Brand names are never guessed from small lettering; audio is not analysed.

Add your own style by appending `{id, label, description, notes}` to `styles.json`; keep `notes` as
habits rather than example shots (no `[Shot N]`, timestamps or quoted lines), under 5,000 characters.

Typical times on an H100: a 5 s draft takes about 2-3 min on Fast and 5 min on Standard; a 5 s 2K
upscale takes several minutes. Jobs run one at a time in a queue.

### Studio (cinematic scenes of any length)

The **Studio** tab (top bar, or `/#studio`) builds whole scenes out of H3 clips. The design is in
[`docs/cinematic-studios.md`](docs/cinematic-studios.md) (milestones 1-3 are implemented).

1. **Project and cast.** Create a project, then add subjects: `@handles` for characters, products,
   props, locations, styles and camera-motion clips, each with a short description, canonical identity
   details (repeated verbatim in every brief), reference images or 2-15 s videos from the asset library,
   and optionally a voice sample (timbre only).
2. **Scene.** Write what happens with `@handles`, put locked dialogue right after the speaker
   (`@maya smiles: @speaks("We only get one shot.")`), and set any length (2-600 s).
3. **Film setup.** Director, genre, era, tempo, camera body, lens, aperture/focal length, lighting and
   palette (or custom hex colours). Anything left on *Auto* is chosen once by the planner and shown as
   "Auto: ...". Options and their phrase templates live in
   [`studio/backend/workflows/look.json`](studio/backend/workflows/look.json).
4. **Plan shots.** The local Qwen model writes a timed shot list (framing, one of ~30 camera moves,
   action, performance, sync sound) respecting the tempo's hold lengths; locked lines are placed
   verbatim exactly once. Shots stay editable.
5. **Compile (no GPU).** The clip planner splits the scene into H3 clips on the 17k+5 frame grid
   (*Auto* minimises seams and cost around a target length; *Fixed* and *Max* are also available, at
   project, scene or clip level). The router picks at most 9 images / 3 videos / 3 audio per clip
   (packing extra angles into reference sheets when tight), and the brief compiler renders each clip's
   H3 brief deterministically with OpenH3-IR's renderer, so subject definitions are identical from clip
   to clip. Briefs can be hand-edited.
6. **Render, pick, extend.** Each clip renders N takes (studio renders queue behind generator jobs);
   pick a take with the number keys. **Add sequel / prequel** continues a take from its last (or into
   its first) 22 frames with `MiniMaxH3AddGuide`. A shot longer than a clip is split with an in-shot
   seam anchored the same way.
7. **Stitch and master.** Stitch trims grid padding and overlaps, crossfades only at in-shot seams and
   cuts hard elsewhere, at the draft or mastered (1080p/2K, Regenerate-2K-IC) resolution.

Rough cost on an H100: about 6 min per 10 s clip at 25 steps with references; the estimate shown before
rendering learns from finished takes.

### Director agent

The **Director** panel in the Studio runs an agent (Codex CLI with the studio's MCP tools; its working
rules are in [`studio/backend/director/AGENTS.md`](studio/backend/director/AGENTS.md)) that takes a
plain-language request ("a 30 s
commercial for our snacks", "clip 1 and 2 don't match at the cut, fix it", "recreate the ad in my library
for our product") and does the studio work itself: subjects and references, scenes, shots, film settings,
briefs, joins, draft renders. It looks at its own frames, hears its own narration (local speech-to-text),
scores scenes, iterates within the run's budget (GPU minutes, renders, review rounds) and asks when only
the user can decide. Native-tier or multi-take renders, mastering and deletions need the user's approval.

- **Models:** GPT-6.1 Sol (sees frames), Kimi K3.1 Pro and DeepSeek V4.1 Flash (frames described by the
  local Qwen VL) need `AZURE_API_KEY` and `AZURE_OPENAI_BASE_URL`; the local Qwen 3.8 works without them.
  Switch models between turns from the panel (e.g. when one is rate limited).
- **Access:** every run gets a token scoped to its project and an allowlist of studio routes; Codex runs
  with a read-only sandbox and no network, so the studio API is the only thing it can change.
- **Reference videos:** it reads a library video's shot list, transcript (any language) and a video
  model's breakdown of picture and sound (`GEMINI_API_KEY`; otherwise the local Qwen plus speech-to-text).
- **QA harnesses:** `studio/backend/tests/qa_director.py` (five briefs) and `tests/qa_ads.py` (real ads
  remade shot for shot, with a side-by-side report) run against the live studio; results go to `~/qa`.

### The LLM endpoint

```bash
KEY=$(grep ^LLM_API_KEY= .env | cut -d= -f2)
curl http://127.0.0.1:8000/v1/chat/completions \
  -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"model":"qwen3.8-27b-abliterated","messages":[{"role":"user","content":"Write a 10 s product reel brief"}],
       "chat_template_kwargs":{"enable_thinking":false}}'
```

It accepts images (`image_url` content parts), up to 64k tokens of context, and fits ~1.6 full-length
64k requests in its KV cache. Run the acceptance tests with `scripts/healthcheck.sh --llm-tests`.

## Operations

```bash
scripts/healthcheck.sh                     # services, endpoints, GPU
scripts/safe-restart.sh                    # restart the studio API once no generation is running
sudo systemctl restart openhigs-studio     # or openhigs-comfyui / openhigs-vllm (interrupts jobs)
tail -f logs/studio.log logs/comfyui.log logs/vllm.log
```

### VRAM budget (80 GB)

| | |
|---|---|
| vLLM (`LLM_GPU_UTIL=0.34`) | ~28 GB: 18 GB weights + 7 GB KV cache (104k tokens) + overhead |
| ComfyUI | the rest: H3 FP8 DiT (21 GB), INT8 text encoder (27 GB, offloaded after encoding), activations |
| 2K upscale | vLLM is put to sleep for the duration (`SLEEP_LLM_DURING_UPSCALE=1`) to free ~28 GB, then woken (~3 s) |

If you need more room for ComfyUI, set `LLM_KV_DTYPE=fp8` and `LLM_GPU_UTIL=0.30` in `.env` and restart
`openhigs-vllm`.

### Configuration (`.env`)

| Key | Default | |
|---|---|---|
| `LLM_API_KEY` | generated | Bearer key for the LLM endpoint |
| `LLM_HOST` / `LLM_PORT` | `0.0.0.0` / `8000` | Set `LLM_HOST=127.0.0.1` to keep the LLM private |
| `LLM_GPU_UTIL`, `LLM_KV_DTYPE` | `0.34`, `auto` | vLLM memory |
| `HTTP_PORT` | `80` | nginx port for the UI |
| `STUDIO_PASSWORD` | empty | Password for the UI (user `studio`), applied by `./setup.sh --only services` |
| `STUDIO_PORT` | `8001` | Studio API (localhost) |
| `SLEEP_LLM_DURING_UPSCALE` | `1` | Free vLLM's VRAM during upscales |
| `HF_TOKEN` | empty | Optional, faster downloads |
| `AZURE_API_KEY`, `AZURE_OPENAI_BASE_URL` | empty | Hosted Director models (GPT-6.1 Sol, Kimi, DeepSeek) |
| `GEMINI_API_KEY` | empty | Optional; video review with sound for the Director and the brief writer |
| `DIRECTOR_MODEL` | `gpt-6.1-sol` | The Director's default model |
| `DIRECTOR_HOME` | `~/director` | Director workspaces and run logs |

Re-run `./setup.sh --only services` after changing ports.

## Backup and moving to a new server

`setup.sh` rebuilds the weights and environments, so a backup only needs the studio's own state
(about 20 GB after a few weeks of use):

```bash
scripts/backup.sh                  # writes ~/backups/openhigs-state-<time>/
```

The backup folder holds `state.tar`, `system/`, `SHA256SUMS` and a `MANIFEST.txt` listing what's inside:

- `studio/data` (projects, scenes, clips, takes, uploads, renders and the database) and `.env`
- the Director's workspaces (`~/director`) and threads (`~/.codex` sessions and databases)
- uncommitted code in this repo and its git worktrees, as a patch plus untracked files
- the UI password (`/etc/nginx/.studio_htpasswd`), server-specific nginx locations
  (`/etc/nginx/openhigs.d/*.conf`) and your own systemd units that run from your home folder
- anything listed in `~/.openhigs-backup-extra`: one path per line, relative to your home folder

It's safe to run while the studio works (databases are copied with SQLite's online backup), but for
the last backup before shutting a server down, stop the services first so nothing changes under it:

```bash
sudo systemctl stop openhigs-studio openhigs-comfyui openhigs-vllm   # and your own units that write there
scripts/backup.sh
```

Copy the folder off the server and check it, from your laptop:

```bash
rsync -avP ubuntu@<old-server>:backups/openhigs-state-<time> ~/openhigs-backups/   # re-run to resume
cd ~/openhigs-backups/openhigs-state-<time> && shasum -a 256 -c SHA256SUMS
```

To restore, use a server with the same user and home folder (`ubuntu` on Lambda), because the
Director's run records hold absolute paths, and clone the repo to `~/openhigs`:

```bash
rsync -avP ~/openhigs-backups/openhigs-state-<time> ubuntu@<new-server>:backups/   # from your laptop
git clone https://github.com/devesh2003/openhigs.git ~/openhigs                    # on the server
cd ~/openhigs && ./setup.sh --restore ~/backups/openhigs-state-<time>
```

`--restore` first verifies the checksums and puts the state back: data, `.env`, the UI password and
nginx locations, the uncommitted code (re-applied on top of the clone, worktrees recreated). Then the
normal install runs against it, so dependencies and the UI build match the restored code and the
services start on your data. Your own systemd units are installed and started last, once vLLM is up.
Anything already in place is kept as `<name>.pre-restore-<time>`, and re-running the same command
(say, after a failed download) skips the restore once it has succeeded.

To try a backup without touching a server, restore it into a scratch folder that has a clone in it:

```bash
git clone https://github.com/devesh2003/openhigs.git ~/restore-test/openhigs
scripts/restore.sh --target ~/restore-test ~/backups/openhigs-state-<time>
```

Not in the backup: the weights (downloaded again at the revisions in `models.lock`), ComfyUI's own
`input/` and `output/` folders (raw copies of studio media), caches, and your GitHub login
(`gh auth login` again on the new server).

## Repository layout

```
setup.sh                  one-shot installer
models.lock               pinned Hugging Face weights
comfyui/nodes.lock        pinned ComfyUI + custom node commits
comfyui/custom_nodes/     h3studio_nodes (exposes the compiled brief to the API)
llm/                      AWQ quantization script, calibration text, endpoint tests
studio/backend/           FastAPI orchestrator, job queue, ComfyUI client, workflow builder + templates
studio/backend/app/cine/  cinematic studio: clip planner, shot planner, router, brief compiler, stitcher
studio/frontend/          React + Vite + Tailwind UI (studio tab in src/cine/)
deploy/                   service launchers, systemd units, nginx site (templated by setup.sh)
scripts/healthcheck.sh    health checks
scripts/backup.sh         back up the studio state
scripts/restore.sh        restore a backup (setup.sh --restore runs it)
docs/API.md               studio API contract
docs/cinematic-studios.md cinematic studio design (scene studio, long video create/edit)
```

## Security notes

The UI has no login of its own. Set `STUDIO_PASSWORD` in `.env` (then `./setup.sh --only services`)
to put nginx basic auth in front of it, or keep it behind a firewall, VPN or auth proxy; otherwise
anyone who can reach port 80 can generate. nginx serves only media files from `studio/data`, never the
database, settings or logs. ComfyUI is bound to localhost only. The LLM endpoint requires the API key
in `.env`.

## Licensing

This repository's code is provided as-is. The models carry their own licenses:

- **MiniMax H3** and community add-ons built on it (Regenerate-2K LoRAs, fast VAE) are under the
  H3 Community License. It excludes use in, and of outputs in, the US, EU, UK and South Korea, requires
  a "Powered by MiniMax H3" credit (shown in the UI footer) and has revenue limits. Read it before
  commercial use.
- **Qwen3.8-27B abliterated** is Apache-2.0; the OpenH3-IR compiler and the H3 latent upscaler are
  Apache-2.0.


## Licensing and release status

This repository does not currently grant an open-source license. Do not redistribute the code until
the rights holder selects and adds one. Third-party software and model weights retain their own
terms and are not relicensed by this repository. See [release checklist and dependency notes](docs/release-readiness.md).

**Backup warning:** a state backup contains private material such as credentials, user uploads and
Director history. Never attach or publish a state backup. Share only independently generated
demo fixtures and screenshots.
