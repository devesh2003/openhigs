#!/usr/bin/env bash
# OpenHigs one-shot installer: MiniMax H3 (ComfyUI) + Context-IR LLM (vLLM) + Higgsfield-style studio UI.
#
#   ./setup.sh                    # everything, idempotent (safe to re-run)
#   ./setup.sh --only models      # a subset: comma-separated step names
#   ./setup.sh --skip llm-quantize
#
# Steps: system gpu env models comfyui llm llm-quantize studio director services check
#
# Environment:
#   LLM_QUANTIZE=0   skip self-quantization (~1 h on an H100) and use the pinned community AWQ build
#   HF_TOKEN=...     optional, faster Hugging Face downloads (can also live in .env)
#   H3_USER=...      service user (default: the invoking user)
set -euo pipefail

H3_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
H3_USER="${H3_USER:-${SUDO_USER:-$(id -un)}}"
ALL_STEPS="system gpu env models comfyui llm llm-quantize studio director services check"
ONLY=""; SKIP=""
while [ $# -gt 0 ]; do
  case "$1" in
    --only) ONLY="${2//,/ }"; shift 2 ;;
    --skip) SKIP="${2//,/ }"; shift 2 ;;
    -h|--help) sed -n '2,14p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1"; exit 2 ;;
  esac
done

export PATH="$HOME/.local/bin:$PATH"
LOGS="$H3_ROOT/logs"; mkdir -p "$LOGS"
COMFY="$H3_ROOT/ComfyUI"
AWQ_DIR="$H3_ROOT/llm/Huihui-Qwen3.8-27B-abliterated-AWQ"
COMMUNITY_AWQ_REPO="shawnw3i/Huihui-Qwen3.8-27B-abliterated-AWQ-MTP"
COMMUNITY_AWQ_REV="2ed4fd44ddc181a74659737e6189cc95bd7945c9"
TORCH_INDEX="https://download.pytorch.org/whl/cu130"
TORCH_PKGS="torch==2.14.1 torchvision==0.29.1 torchaudio==2.11.0"
VLLM_PKGS="vllm==0.33.0"
CODEX_VERSION="0.169.0"
DIRECTOR_PKGS="faster-whisper==1.2.1 insightface==2.1 opencv-python-headless==5.0.0.93 onnxruntime==1.32.0"
QUANT_PKGS="llmcompressor==0.15.0 compressed-tensors==0.20.1 transformers==5.21.0 accelerate==1.15.0 datasets==5.2.0 pillow torchvision"

log()  { printf '\n\033[1;32m==> %s\033[0m\n' "$*"; }
warn() { printf '\033[1;33m[warn] %s\033[0m\n' "$*"; }
die()  { printf '\033[1;31m[error] %s\033[0m\n' "$*" >&2; exit 1; }
want() { local s="$1"; { [ -z "$ONLY" ] || [[ " $ONLY " == *" $s "* ]]; } && [[ " $SKIP " != *" $s "* ]]; }
envval() { [ -f "$H3_ROOT/.env" ] && sed -n "s/^$1=//p" "$H3_ROOT/.env" | tail -n1; }
envdef() { local v; v="$(envval "$1" || true)"; echo "${v:-$2}"; }
wait_http() {  # url seconds [auth header]
  local url="$1" secs="$2" hdr="${3:-}" i
  for ((i = 0; i < secs; i += 5)); do
    if [ -n "$hdr" ]; then curl -sf -o /dev/null -H "$hdr" "$url" && return 0
    else curl -sf -o /dev/null "$url" && return 0; fi
    sleep 5
  done
  return 1
}

[ "$(id -u)" -eq 0 ] && [ -z "${SUDO_USER:-}" ] && warn "running as root; services will run as root"
sudo -n true 2>/dev/null || sudo true || die "this script needs sudo"

# ---------------------------------------------------------------------------------------------------
step_system() {
  log "System packages"
  sudo apt-get update -qq
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq \
    git curl ca-certificates ffmpeg nginx build-essential jq rsync openssl fonts-dejavu-core lsof >/dev/null
  if ! command -v node >/dev/null || [ "$(node -p 'process.versions.node.split(".")[0]')" -lt 20 ]; then
    log "Node.js 22"
    curl -fsSL https://deb.nodesource.com/setup_22.x | sudo -E bash - >/dev/null
    sudo apt-get install -y -qq nodejs >/dev/null
  fi
  if ! command -v uv >/dev/null; then
    log "uv"
    curl -LsSf https://astral.sh/uv/install.sh | sh >/dev/null
  fi
  echo "node $(node -v), uv $(uv --version | cut -d' ' -f2), ffmpeg $(ffmpeg -version | head -1 | cut -d' ' -f3)"
}

# ---------------------------------------------------------------------------------------------------
fabric_state() { nvidia-smi -q 2>/dev/null | grep -A1 "^    Fabric" | tail -1 | awk -F: '{gsub(/^ +| +$/,"",$2); print $2}'; }

step_gpu() {
  log "GPU"
  command -v nvidia-smi >/dev/null || die "nvidia-smi not found: install the NVIDIA driver (>= 580 for CUDA 13) first"
  nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader
  local n state; n=$(nvidia-smi -L | wc -l); state=$(fabric_state)
  # Single GPUs carved out of HGX/NVSwitch hosts can sit at Fabric State "In Progress" forever, which
  # makes every CUDA call fail with error 802. One GPU does not need NVLink, so load the driver without it.
  if [ "$state" = "In Progress" ] && { [ "$n" -eq 1 ] || [ "${H3_NVLINK_DISABLE:-0}" = "1" ]; }; then
    warn "GPU fabric stuck at 'In Progress' (CUDA error 802); reloading the driver with NVLink disabled"
    echo "options nvidia NVreg_NvLinkDisable=1" | sudo tee /etc/modprobe.d/nvidia-nvlink-disable.conf >/dev/null
    for s in openhigs-vllm openhigs-comfyui; do sudo systemctl stop "$s" 2>/dev/null || true; done
    sudo systemctl stop nvidia-persistenced 2>/dev/null || true
    sudo modprobe -r nvidia_drm nvidia_modeset nvidia_uvm nvidia_peermem nvidia 2>/dev/null || true
    sudo modprobe nvidia && sudo modprobe nvidia_uvm && { sudo modprobe nvidia_modeset; sudo modprobe nvidia_drm; sudo modprobe nvidia_peermem; } 2>/dev/null || true
    sudo systemctl start nvidia-persistenced 2>/dev/null || true
    sudo update-initramfs -u >/dev/null 2>&1 || true
    state=$(fabric_state)
    [ "$state" = "In Progress" ] && die "fabric still 'In Progress' after the NVLink fix; reboot and re-run ./setup.sh"
  fi
  echo "fabric state: ${state:-N/A}"
}

# ---------------------------------------------------------------------------------------------------
step_env() {
  log ".env"
  if [ ! -f "$H3_ROOT/.env" ]; then
    cp "$H3_ROOT/.env.example" "$H3_ROOT/.env"
    echo "created .env from .env.example"
  fi
  if [ -z "$(envval LLM_API_KEY)" ]; then
    sed -i "s|^LLM_API_KEY=.*|LLM_API_KEY=sk-h3-$(openssl rand -hex 20)|" "$H3_ROOT/.env"
    echo "generated LLM_API_KEY"
  fi
  chmod 600 "$H3_ROOT/.env"
}

# ---------------------------------------------------------------------------------------------------
tools_venv() {
  if [ ! -x "$H3_ROOT/tools-venv/bin/hf" ]; then
    uv venv --python 3.12 -q "$H3_ROOT/tools-venv"
    uv pip install --python "$H3_ROOT/tools-venv/bin/python" -q "huggingface_hub[cli]>=1.0" hf_xet
  fi
}

hf_get() {  # dir repo rev files...
  local dir="$1" repo="$2" rev="$3"; shift 3
  local token; token="${HF_TOKEN:-$(envval HF_TOKEN)}"
  local args=(download "$repo" --revision "$rev" --local-dir "$H3_ROOT/$dir")
  [ "$1" != "*" ] && args+=("$@")
  HF_TOKEN="$token" HF_XET_HIGH_PERFORMANCE=1 "$H3_ROOT/tools-venv/bin/hf" "${args[@]}"
}

step_models() {
  log "Model weights (~150 GB; resumable, already-downloaded files are skipped)"
  tools_venv
  local pids=() names=() dir repo rev files
  while read -r dir repo rev files; do
    [ -z "$dir" ] || [[ "$dir" == \#* ]] && continue
    local -a flist; read -ra flist <<< "$files"
    hf_get "$dir" "$repo" "$rev" "${flist[@]}" > "$LOGS/download_$(echo "$dir" | tr / _).log" 2>&1 &
    pids+=($!); names+=("$repo")
  done < "$H3_ROOT/models.lock"
  local i failed=0
  for i in "${!pids[@]}"; do
    if wait "${pids[$i]}"; then echo "ok    ${names[$i]}"; else echo "FAIL  ${names[$i]} (see logs/download_*.log)"; failed=1; fi
  done
  [ "$failed" -eq 0 ] || die "some downloads failed; re-run ./setup.sh --only models"
}

# ---------------------------------------------------------------------------------------------------
git_pin() {  # dir url commit
  local dir="$1" url="$2" commit="$3"
  [ -d "$dir/.git" ] || git clone -q "$url" "$dir"
  git -C "$dir" fetch -q origin "$commit" 2>/dev/null || git -C "$dir" fetch -q origin
  git -C "$dir" checkout -q "$commit"
}

link_model() {  # comfy subdir, weight path relative to repo root
  local src="$H3_ROOT/$2"
  [ -f "$src" ] || die "missing weight $2 (run ./setup.sh --only models)"
  mkdir -p "$COMFY/models/$1"
  ln -sfn "$src" "$COMFY/models/$1/$(basename "$src")"
}

step_comfyui() {
  log "ComfyUI + MiniMax H3 nodes"
  local dir url commit
  while read -r dir url commit; do
    [ -z "$dir" ] || [[ "$dir" == \#* ]] && continue
    if [ "$dir" = "ComfyUI" ]; then git_pin "$COMFY" "$url" "$commit"
    else git_pin "$COMFY/custom_nodes/$dir" "$url" "$commit"; fi
    echo "pinned $dir @ ${commit:0:10}"
  done < "$H3_ROOT/comfyui/nodes.lock"
  ln -sfn "$H3_ROOT/comfyui/custom_nodes/h3studio_nodes" "$COMFY/custom_nodes/h3studio_nodes"

  local py="$COMFY/venv/bin/python"
  [ -x "$py" ] || uv venv --python 3.12 -q "$COMFY/venv"
  uv pip install --python "$py" -q $TORCH_PKGS --index-url "$TORCH_INDEX"
  uv pip install --python "$py" -q -r "$COMFY/requirements.txt"
  for req in "$COMFY"/custom_nodes/*/requirements.txt; do uv pip install --python "$py" -q -r "$req"; done
  uv pip install --python "$py" -q "open-h3-ir==0.4.1"
  # Gemini support (reasoning_effort, busy retries, local fallback) for the brief writer.
  "$py" "$H3_ROOT/deploy/patch_h3ir.py" "$("$py" -c 'import h3ir, os; print(os.path.dirname(h3ir.__file__))')/backend.py"
  # Keep the CUDA 13 torch build (needed for comfy-kitchen's fp8/int8 CUDA kernels).
  uv pip install --python "$py" -q $TORCH_PKGS --index-url "$TORCH_INDEX"

  link_model diffusion_models      weights/comfy-h3/diffusion_models/minimax_h3_ref2va_pruned_fp8_scaled.safetensors
  link_model diffusion_models      weights/comfy-h3/diffusion_models/minimax_h3_fl2va_pruned_fp8_scaled.safetensors
  link_model text_encoders         weights/comfy-h3/text_encoders/qwen3vl_32b_minimax_h3_int8_convrot.safetensors
  link_model vae                   weights/comfy-h3/vae/minimax_h3_video_vae_fp16.safetensors
  link_model vae                   weights/comfy-h3/vae/minimax_h3_audio_vae_fp32.safetensors
  link_model vae                   weights/regen-ic/vae_fast/fast_h3_vae_v2_24l.safetensors
  link_model loras                 weights/comfy-h3/loras/minimax_h3_ref2v_turbo_4step_v0.1_comfyui_bf16.safetensors
  link_model loras                 weights/hyperflow-comfy/minimax_h3_hyperflow_8step_v1.0_comfyui_pruned_bf16.safetensors
  link_model loras                 weights/regen-ic/lora/minimax_h3_lms_v1.0_r64.safetensors
  link_model loras                 weights/regen-ic-comfy/minimax_h3_open_regenerate_2k_ic_comfy_bf16.safetensors
  link_model latent_upscale_models weights/regen-ic/latent_upsampler/minimax_h3_latent_upscaler_3d_conv_v1_bf16.safetensors

  "$py" -c "import torch; assert torch.cuda.is_available(), 'CUDA not available'; print('torch', torch.__version__, torch.cuda.get_device_name(0))" \
    || die "PyTorch cannot use the GPU (run ./setup.sh --only gpu, or reboot)"
}

# ---------------------------------------------------------------------------------------------------
step_llm() {
  log "LLM runtimes (vLLM + llm-compressor)"
  local v="$H3_ROOT/llm/vllm-venv" q="$H3_ROOT/llm/quant-venv"
  [ -x "$v/bin/python" ] || uv venv --python 3.12 -q "$v"
  uv pip install --python "$v/bin/python" -q $VLLM_PKGS ninja
  [ -x "$q/bin/python" ] || uv venv --python 3.12 -q "$q"
  uv pip install --python "$q/bin/python" -q $QUANT_PKGS
  "$v/bin/python" -c "import vllm; print('vllm', vllm.__version__)"
  "$q/bin/python" -c "import llmcompressor; print('llmcompressor', llmcompressor.__version__)" 2>/dev/null | tail -1
}

use_community_awq() {
  tools_venv
  log "Downloading pinned community AWQ build ($COMMUNITY_AWQ_REPO)"
  hf_get llm/community-awq "$COMMUNITY_AWQ_REPO" "$COMMUNITY_AWQ_REV" "*" > "$LOGS/download_community_awq.log" 2>&1 \
    || die "community AWQ download failed (logs/download_community_awq.log)"
  rm -rf "$AWQ_DIR"; ln -sfn "$H3_ROOT/llm/community-awq" "$AWQ_DIR"
}

step_llm_quantize() {
  log "Quantize Qwen3.8-27B abliterated to AWQ W4A16"
  if [ -f "$AWQ_DIR/config.json" ] && ls "$AWQ_DIR"/*.safetensors >/dev/null 2>&1; then
    echo "already present: $AWQ_DIR"; return
  fi
  if [ "${LLM_QUANTIZE:-1}" = "0" ]; then use_community_awq; return; fi
  [ -f "$H3_ROOT/llm/src/config.json" ] || die "source model missing (run ./setup.sh --only models)"
  sudo systemctl stop openhigs-vllm 2>/dev/null || true
  echo "this takes ~45-60 min on an H100; progress in logs/quantize.log"
  if ! "$H3_ROOT/llm/quant-venv/bin/python" "$H3_ROOT/llm/quantize_awq.py" > "$LOGS/quantize.log" 2>&1; then
    warn "quantization failed (logs/quantize.log); falling back to the community AWQ build"
    use_community_awq
  fi
  du -sh "$AWQ_DIR/" | cut -f1 | xargs echo "AWQ model size:"
}

# ---------------------------------------------------------------------------------------------------
step_studio() {
  log "Studio backend + frontend"
  local b="$H3_ROOT/studio/backend"
  [ -x "$b/venv/bin/python" ] || uv venv --python 3.12 -q "$b/venv"
  uv pip install --python "$b/venv/bin/python" -q -r "$b/requirements.txt"
  (cd "$H3_ROOT/studio/frontend" && npm ci --no-audit --no-fund --loglevel=error && npm run build --silent)
  mkdir -p "$H3_ROOT/studio/data"/{uploads,outputs,work}
  (cd "$b" && venv/bin/python -m unittest discover -s workflows/tests -p "test_*.py" 2>&1 | tail -1)
  (cd "$b" && STUDIO_DATA_DIR="$(mktemp -d)" venv/bin/python -m unittest discover -s tests -p "test_*.py" 2>&1 | tail -1)
}

# ---------------------------------------------------------------------------------------------------
step_director() {
  log "Director agent (Codex CLI $CODEX_VERSION, evaluation workers)"
  if [ "$(codex --version 2>/dev/null | awk '{print $2}')" != "$CODEX_VERSION" ]; then
    sudo npm install -g --no-audit --no-fund --loglevel=error "@openai/codex@$CODEX_VERSION" >/dev/null
  fi
  local v="$H3_ROOT/director-venv"
  [ -x "$v/bin/python" ] || uv venv --python 3.12 -q "$v"
  uv pip install --python "$v/bin/python" -q $DIRECTOR_PKGS
  # Face (ArcFace) and speech-to-text models the evaluators load, fetched now so the first evaluation does not wait.
  "$v/bin/python" -c "
from insightface.app import FaceAnalysis
FaceAnalysis(name='buffalo_l', providers=['CPUExecutionProvider'], allowed_modules=['detection', 'recognition']).prepare(ctx_id=-1)
from faster_whisper.utils import download_model
for m in ('small.en', 'small'):
    download_model(m)
" > "$LOGS/director_models.log" 2>&1 || die "Director model download failed (logs/director_models.log)"
  (cd "$H3_ROOT/studio/backend" && venv/bin/python -m app.director_profile install)
  echo "codex $(codex --version | awk '{print $2}'), workers $("$v/bin/python" -c 'import faster_whisper, insightface; print("faster-whisper", faster_whisper.__version__, "insightface", insightface.__version__)')"
}

# ---------------------------------------------------------------------------------------------------
render() {  # template -> stdout
  sed -e "s|@H3_ROOT@|$H3_ROOT|g" -e "s|@H3_USER@|$H3_USER|g" \
      -e "s|@HTTP_PORT@|$(envdef HTTP_PORT 80)|g" -e "s|@STUDIO_PORT@|$(envdef STUDIO_PORT 8001)|g" "$1"
}

step_services() {
  log "systemd services + nginx"
  [ -f "$H3_ROOT/.env" ] || die ".env missing (run ./setup.sh --only env)"
  chmod +x "$H3_ROOT"/deploy/*.sh
  for unit in "$H3_ROOT"/deploy/systemd/*.service; do
    render "$unit" | sudo tee "/etc/systemd/system/$(basename "$unit")" >/dev/null
  done
  render "$H3_ROOT/deploy/nginx/openhigs.conf" | sudo tee /etc/nginx/sites-available/openhigs >/dev/null
  sudo ln -sfn /etc/nginx/sites-available/openhigs /etc/nginx/sites-enabled/openhigs
  sudo rm -f /etc/nginx/sites-enabled/default

  # nginx (www-data) serves the built UI and media straight from the repo.
  local d="$H3_ROOT"
  while [ "$d" != "/" ]; do sudo chmod o+x "$d"; d="$(dirname "$d")"; done
  chmod -R o+rX "$H3_ROOT/studio/frontend/dist" "$H3_ROOT/studio/data"

  sudo systemctl daemon-reload
  sudo systemctl enable -q openhigs-vllm openhigs-comfyui openhigs-studio nginx

  local key; key="$(envval LLM_API_KEY)"
  echo "starting vLLM (loads in ~1-2 min)"
  sudo systemctl restart openhigs-vllm
  wait_http "http://127.0.0.1:$(envdef LLM_PORT 8000)/v1/models" 900 "Authorization: Bearer $key" \
    || die "vLLM did not come up (logs/vllm.log)"
  echo "starting ComfyUI"
  sudo systemctl restart openhigs-comfyui
  wait_http "http://127.0.0.1:8188/system_stats" 300 || die "ComfyUI did not come up (logs/comfyui.log)"
  echo "starting studio"
  sudo systemctl restart openhigs-studio
  wait_http "http://127.0.0.1:$(envdef STUDIO_PORT 8001)/api/health" 60 || die "studio did not come up (logs/studio.log)"
  sudo nginx -t -q && sudo systemctl reload nginx
}

# ---------------------------------------------------------------------------------------------------
step_check() {
  log "Health check"
  "$H3_ROOT/scripts/healthcheck.sh"
}

for s in $ALL_STEPS; do
  if want "$s"; then "step_${s//-/_}"; fi
done

if want services || want check; then
  ip=$(curl -s -m 5 ifconfig.me || hostname -I | awk '{print $1}')
  log "Done"
  echo "Studio UI:     http://$ip:$(envdef HTTP_PORT 80)/"
  echo "LLM endpoint:  http://$ip:$(envdef LLM_PORT 8000)/v1  (model $(envval LLM_MODEL), key in .env)"
fi
