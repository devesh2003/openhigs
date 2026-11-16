#!/usr/bin/env bash
# Production ComfyUI for H3 Studio (MiniMax H3 on a single H100 80GB, Hopper sm90).
#
#   deploy/comfyui-start.sh [extra ComfyUI args...]
#
# Optional environment:
#   H3_COMFY_TRITON=1   enable comfy-kitchen's Triton backend. Only useful if torch is a pre-CUDA-13 build,
#                       where ComfyUI disables comfy-kitchen's CUDA backend (setup.sh installs torch cu130).
#   H3_COMFY_LOG=path   also append output to this file (default: stdout/stderr only).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
COMFY="$ROOT/ComfyUI"
ENV_FILE="$ROOT/.env"

# OpenH3-IR reads its LLM credential from ComfyUI's user store (user/default/openh3ir/llm/keys.json,
# kept in sync by studio/backend/workflows/builder.py) and falls back to H3IR_LLM_KEY.
env_value() { [ -f "$ENV_FILE" ] && sed -n "s/^\s*\(export \+\)\?$1\s*=\s*//p" "$ENV_FILE" | tail -n1 | sed "s/^[\"']//; s/[\"']\s*$//"; }
H3IR_LLM_KEY="$(env_value LLM_API_KEY || true)"
H3IR_LLM_URL="$(env_value LLM_BASE_URL || true)"
H3IR_LLM_MODEL="$(env_value LLM_MODEL || true)"
export H3IR_LLM_KEY H3IR_LLM_URL="${H3IR_LLM_URL:-http://127.0.0.1:8000/v1}" H3IR_LLM_MODEL="${H3IR_LLM_MODEL:-qwen3.8-27b-abliterated}"

args=(
  --listen 127.0.0.1
  --port 8188
  --reserve-vram 2
  # PyTorch SDPA (FlashAttention-2 kernels on Hopper for bf16); sageattention / flash-attn are not installed.
  --use-pytorch-cross-attention
  --preview-method none
)
if [ "${H3_COMFY_TRITON:-0}" = "1" ]; then
  args+=(--enable-triton-backend)
fi

cd "$COMFY"
if [ -n "${H3_COMFY_LOG:-}" ]; then
  mkdir -p "$(dirname "$H3_COMFY_LOG")"
  exec > >(tee -a "$H3_COMFY_LOG") 2>&1
fi
exec "$COMFY/venv/bin/python" main.py "${args[@]}" "$@"
