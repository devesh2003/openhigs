# OpenHigs

**A self-hosted video studio for planning scenes and rendering them with MiniMax H3.**

Block a scene around reusable characters, products, and locations. Edit the shot list, choose takes on the timeline, and stitch a master. For a single shot, go straight from a prompt and references to the Generator.

[Try the browser demo](#try-the-browser-demo) · [Explore Cinema Studio](#cinema-studio) · [Install the GPU stack](#install-the-gpu-stack) · [Release status](#license-and-release-status)

![Cinema Studio showing the First Light cut, routed reference, and timeline](docs/screenshots/cinema-studio.jpg)

*First Light is a fictional three-shot film staged in the actual Cinema Studio UI. The reference stills are independently generated images. The preview is a 12-second edit of those stills with simple camera moves. They are neither MiniMax H3 output nor footage from an existing ad.*

## Try the browser demo

**No GPU, model downloads, backend service, or provider keys.** Use Node.js 22.13+ and run from a checkout you can access:

```sh
cd studio/frontend
npm ci
VITE_DEMO_ONLY=1 npm run build
npm run preview -- --host 127.0.0.1
```

Open the local URL that Vite prints. It opens on **Studio**; switch to **Generate** for the single-shot workspace.

- In **Cinema Studio**, open *First Light* and inspect its references, shot plan, takes, and timeline. The sample project is read-only: no planning, render, or Director actions call a backend.
- In **Generator**, open an example or type a new prompt and click **Generate** to simulate a job. The mock runs in your browser and resets on reload. It does not use a real model.

<details>
<summary>Generator and take inspector screenshots</summary>

![Generator composer with seeded example jobs in the gallery](docs/screenshots/generator.jpg)

![Take inspector showing a sample preview, prompt, seed, and duration](docs/screenshots/render-details.jpg)

</details>

## Cinema Studio

A project holds the visual ingredients of a film. A scene turns them into an editable plan and renderable clips.

![The First Light shot list with three clips and their references](docs/screenshots/shot-list.jpg)

### Cinema Studio in motion

**References and shot planning.** Open the vehicle's reference board, then select clips to see their shot and reference details.

![Cinema Studio walkthrough: open the reference board and select shots on the timeline](docs/screenshots/references-and-shots.gif)

<details>
<summary>Watch take selection and the assembled scene cut (8 seconds)</summary>

![Cinema Studio walkthrough: switch from a selected take to the assembled cut and play it](docs/screenshots/takes-and-scene-cut.gif)

</details>

| Step | What you control |
| --- | --- |
| **1. Build the library** | Give characters, products, props, locations, and looks reusable `@handles`. Attach reference images, clips, or a voice sample, and record distinguishing details once. |
| **2. Direct the scene** | Write the action in plain language. Set the pacing, camera, lens, lighting, and palette, or leave individual choices on Auto. Put exact dialogue after a speaker, for example `@maya says @speaks("We leave at first light.")`. |
| **3. Plan and compile** | Edit the timed shot list, then compile it into model-ready clips. The clip planner places continuation seams, routes references, and builds briefs with the same subject descriptions across takes. Compilation itself does not run the video model. |
| **4. Pick takes and finish** | Render and compare takes, extend a chosen take forward or backward, then assemble the timeline. Stitching trims padding and overlaps; mastering can upscale selected takes to 1080p or 2K. |

Start with a short scene to test identity, framing, and motion before committing to a longer render. Longer scenes are assembled from multiple clips; continuity and reference fidelity still need review. See the [Cinema Studio design notes (including planned features)](docs/cinematic-studios.md) for clip boundaries, reference routing, and stitching.

### Generator and Director

- **Generator:** create individual 5–15 s clips from text and image, video, or audio references. Pick aspect ratio, quality, takes, and seed; use start or end keyframes for additional control. Review completed jobs in the gallery, reuse their settings, or queue an upscale.
- **Prompt enhancement:** [OpenH3-IR](https://github.com/ruashots/ComfyUI-OpenH3-IR) turns a prompt into a structured camera, lighting, action, and audio brief. You can disable it and work with the raw prompt. Reference-video analysis can use sampled frames to describe shots and timing.
- **Director:** an optional Codex CLI–based workflow can propose shot plans, build clips, review takes, and iterate within a run budget. It uses project-scoped Studio tools; higher-cost renders, mastering, and destructive actions have approval steps. Hosted model integrations are optional, and their inputs can leave your machine. Director is not required for manual editing or the browser demo.

## Install the GPU stack

The full pipeline is a **single-user Linux workstation or VM install**, not a managed SaaS service.

| Component | Reference configuration |
| --- | --- |
| OS | Ubuntu 22.04 or 24.04 with `sudo` |
| GPU | One NVIDIA H100 80 GB. This is the reference hardware, not a compatibility guarantee for other cards. |
| Node.js | 22.13+ (recommended). The installer checks only the major version; upgrade older Node 20/22 builds before running it. |
| Driver | NVIDIA 580 or newer for the CUDA 13 stack; verify that `nvidia-smi` works. |
| Storage | About 275 GB free for weights, environments, and working space. Allow more for footage and backups. |
| RAM | 128 GB or more recommended for quantization and offload. |
| Network | Outbound package and model downloads. No inbound model or application ports required. |

Review [the installer](setup.sh) and [the pinned model terms](docs/release-readiness.md) before running it on a dedicated host. The script installs system packages, builds Python and Node environments, downloads pinned weights and nodes, and configures nginx and systemd services. It may download optional component dependencies; the browser demo does none of this.

```sh
git clone https://github.com/devesh2003/openhigs.git
cd openhigs
./setup.sh
scripts/healthcheck.sh
```

Open **http://127.0.0.1:8080/**. On a remote GPU host, keep the listener private and forward it over SSH:

```sh
ssh -N -L 8080:127.0.0.1:8080 user@your-gpu-host
```

The default HTTP port is `8080`; if you configured a different `HTTP_PORT`, use it on the remote side of the tunnel. Do not expose the raw Studio API, vLLM or ComfyUI ports to the Internet.

To use the pinned community AWQ build instead of quantizing locally:

```sh
LLM_QUANTIZE=0 ./setup.sh
```

A partial reinstall can target individual steps, for example `./setup.sh --only models,comfyui`. For a manual workflow without installing the Director components, use `./setup.sh --skip director,check`. The default installer runs the healthcheck as its final step. If nginx Basic Auth is enabled for this install, also skip the automatic check (`./setup.sh --skip check` if keeping Director). In either case, verify the core services and open the Studio and `/api/health` using the private URL, signing in as `studio` when prompted. If NVIDIA fabric reports **In Progress**, investigate with the host operator. The driver-reload workaround requires explicit `H3_NVLINK_DISABLE=1` and is intended only for a dedicated single-GPU host.

## How it fits together

```text
Browser → nginx (127.0.0.1:8080)
          ├─ React UI
          └─ FastAPI Studio (127.0.0.1:8001)
             ├─ SQLite + local uploads, projects and outputs
             ├─ ComfyUI (127.0.0.1:8188) → MiniMax H3 / Regenerate-2K-IC
             └─ OpenH3-IR prompt flow → vLLM (127.0.0.1:8000)
```

ComfyUI runs the H3 draft workflow and the Regenerate-2K-IC upscale workflow. The local vLLM service provides an OpenAI-compatible endpoint for prompt enhancement; it is separate from the video renderer. Versions for the [model weights](models.lock) and [ComfyUI nodes](comfyui/nodes.lock) are pinned. The browser-only demo bypasses these services entirely.

## Configuration and operations

Use [`.env.example`](.env.example) as the reference. Keep the generated `.env` private.

| Setting | What it controls |
| --- | --- |
| `HTTP_PORT`, `STUDIO_PORT`, `LLM_PORT` | Local ports; default `8080`, `8001`, and `8000`. The bundled vLLM launcher binds to loopback. |
| `LLM_API_KEY` | Generated bearer key for the local OpenAI-compatible LLM endpoint. |
| `LLM_GPU_UTIL`, `LLM_KV_DTYPE` | vLLM memory allocation and KV cache format; changing these affects the headroom available to rendering. |
| `SLEEP_LLM_DURING_UPSCALE` | Allows vLLM to release GPU memory during an upscale; enabled by default. |
| `STUDIO_PASSWORD` | Optional nginx Basic Auth for user `studio`. It is not a substitute for TLS or a private access boundary. |
| `AZURE_API_KEY`, `AZURE_OPENAI_BASE_URL`, `GEMINI_API_KEY` | Optional hosted integrations. Review what data is sent before using them with private media. |

```sh
scripts/healthcheck.sh
scripts/safe-restart.sh
tail -f logs/studio.log logs/comfyui.log logs/vllm.log
```

- **Healthcheck caveats:** With `STUDIO_PASSWORD` set, the current script's unauthenticated nginx probes can report failures even when the Studio is healthy; verify the UI and its requests through the authenticated browser session. If you skipped Director, the script still checks for Codex and its evaluation dependencies; those failures are expected. Investigate other failures normally.
- **UI unreachable:** verify the port, SSH tunnel, and nginx service. For an intentional remote reverse proxy, require TLS and authentication across UI, API, media, and WebSocket routes.
- **Render stalls or runs out of memory:** inspect Studio and ComfyUI logs; start with a shorter clip, fewer takes, or a faster quality preset. Check vLLM allocation before tuning memory settings.
- **Restoring a previous install:** run [`scripts/backup.sh`](scripts/backup.sh), copy the complete backup privately, and verify its checksums before using `./setup.sh --restore /path/to/backup` on a prepared host. A backup may contain credentials, uploads, projects, and Director history. Do not publish or attach it to an issue; model weights are fetched separately. Only restore a backup you trust, since it can also contain code and service configuration.

## Development

```sh
cd studio/frontend
npm ci
npm run dev -- --host 127.0.0.1
```

For frontend-only work, add `?mock=1` to the local URL to enable the Generator mock. Use the packaged demo build above for the full seeded showcase. From the repository root, syntax-check the deploy scripts without starting services:

```sh
bash -n setup.sh
bash -n deploy/vllm-start.sh
bash -n scripts/healthcheck.sh
```

The [API contract](docs/API.md) covers integration points. Start changes in the corresponding layer:

| Path | Responsibility |
| --- | --- |
| `studio/frontend/` | React/Vite UI, Generator, Cinema Studio |
| `studio/backend/app/` | FastAPI, storage, queue, asset and render orchestration |
| `studio/backend/app/cine/` | Scene planning, clip routing, continuity and stitching |
| `studio/backend/workflows/` | ComfyUI workflow templates and builder |
| `deploy/`, `setup.sh`, `scripts/` | Installation, services, and operations |

For a bug report, include the commit, mode (mock or GPU), minimal reproduction, and redacted logs. Share only media you have permission to disclose. Record which workflow tests or smoke checks you ran when proposing changes.

## License and release status

**No open-source code license has been granted for this repository.** Public distribution has not been cleared. See the [release checklist](docs/release-readiness.md) before publishing the code, Git history, or bundled assets.

Upstream projects, weights, LoRAs, and optional assets have separate terms. Read the [MiniMax H3 Community License linked by MiniMax](https://github.com/MiniMax-AI/MiniMax-H3#license) and the terms at the exact revisions in the lockfiles before downloading, deploying, distributing, or using outputs commercially. OpenHigs is independent and is not endorsed by MiniMax, Higgsfield, or the makers of the visual references.

*First Light* draws on automotive film photography for composition and mood: [Volvo Cars × Airpixels](https://www.airpixelsmedia.com/volvo-cars-x-airpixels) and [Volvo EX30: Little Things](https://www.badland.tv/work/volvo-ex30-little-things). These are look references only; no footage or production stills from either campaign are bundled.
