#!/usr/bin/env bash
# vLLM OpenAI-compatible server for the Context-IR LLM (Qwen3.8-27B abliterated, AWQ W4A16, 64k context).
set -euo pipefail
H3_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
set -a; source "$H3_ROOT/.env"; set +a

MODEL_DIR="${LLM_MODEL_DIR:-$H3_ROOT/llm/Huihui-Qwen3.8-27B-abliterated-AWQ}"
GPU_UTIL="${LLM_GPU_UTIL:-0.34}"
KV_DTYPE="${LLM_KV_DTYPE:-auto}"
PORT="${LLM_PORT:-8000}"
# vLLM also exposes developer endpoints for local GPU sleep/wake. Never bind it publicly.
HOST=127.0.0.1
# Native video input lets the studio have the model watch reference clips in full.
MM_LIMIT="${LLM_MM_LIMIT:-{\"image\":12,\"video\":1\}}"
VIDEO_FRAMES="${LLM_VIDEO_FRAMES:-32}"

# Exposes /sleep and /wake_up, used to free VRAM during 2K upscales.
export VLLM_SERVER_DEV_MODE=1
export PATH="$H3_ROOT/llm/vllm-venv/bin:$PATH"
# FlashInfer's sampler JIT-compiles CUDA code on first use; the native sampler needs no toolchain.
export VLLM_USE_FLASHINFER_SAMPLER=0

exec "$H3_ROOT/llm/vllm-venv/bin/vllm" serve "$MODEL_DIR" \
  --host "$HOST" --port "$PORT" \
  --api-key "$LLM_API_KEY" \
  --served-model-name "$LLM_MODEL" \
  --max-model-len 65536 \
  --gpu-memory-utilization "$GPU_UTIL" \
  --kv-cache-dtype "$KV_DTYPE" \
  --enable-chunked-prefill --max-num-batched-tokens 8192 \
  --max-num-seqs 16 \
  --enable-sleep-mode \
  --limit-mm-per-prompt "$MM_LIMIT" \
  --media-io-kwargs "{\"video\":{\"num_frames\":$VIDEO_FRAMES}}" \
  --reasoning-parser qwen3 \
  --enable-auto-tool-choice \
  --tool-call-parser qwen3_coder \
  --enable-prefix-caching
