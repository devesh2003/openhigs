#!/usr/bin/env bash
# Checks services, endpoints and GPU. Usage: scripts/healthcheck.sh [--llm-tests]
set -uo pipefail
H3_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
envval() { sed -n "s/^$1=//p" "$H3_ROOT/.env" | tail -n1; }
ok=0
pass() { printf '  \033[32mok\033[0m    %s\n' "$*"; }
fail() { printf '  \033[31mFAIL\033[0m  %s\n' "$*"; ok=1; }

for s in openhigs-vllm openhigs-comfyui openhigs-studio nginx; do
  systemctl is-active --quiet "$s" && pass "service $s" || fail "service $s ($(systemctl is-active "$s"))"
done

KEY="$(envval LLM_API_KEY)"; LLM_PORT="$(envval LLM_PORT)"; HTTP_PORT="$(envval HTTP_PORT)"
curl -sf -o /dev/null -H "Authorization: Bearer $KEY" "http://127.0.0.1:${LLM_PORT:-8000}/v1/models" \
  && pass "LLM endpoint :${LLM_PORT:-8000}" || fail "LLM endpoint :${LLM_PORT:-8000}"
curl -sf -o /dev/null http://127.0.0.1:8188/system_stats && pass "ComfyUI :8188" || fail "ComfyUI :8188"
health="$(curl -sf "http://127.0.0.1:${HTTP_PORT:-8080}/api/health")"
[ -n "$health" ] && pass "studio via nginx :${HTTP_PORT:-8080} $health" || fail "studio via nginx :${HTTP_PORT:-8080}"
curl -sf "http://127.0.0.1:${HTTP_PORT:-8080}/" | grep -q "<title>" && pass "UI served" || fail "UI served"
"$H3_ROOT/ComfyUI/venv/bin/python" -c "import torch,sys; sys.exit(0 if torch.cuda.is_available() else 1)" 2>/dev/null \
  && pass "CUDA available" || fail "CUDA available"
command -v codex >/dev/null && pass "Director: codex $(codex --version 2>/dev/null | awk '{print $2}')" \
  || fail "Director: codex CLI missing (./setup.sh --only director)"
"$H3_ROOT/director-venv/bin/python" -c "import faster_whisper, insightface, cv2" 2>/dev/null \
  && pass "Director: evaluation workers" || fail "Director: evaluation workers (./setup.sh --only director)"
models="$(curl -sf "http://127.0.0.1:${HTTP_PORT:-8080}/api/studio/director/models")"
[ -n "$models" ] && pass "Director: models $(echo "$models" | jq -r '[.models[] | select(.available) | .id] | join(", ")' 2>/dev/null)" \
  || fail "Director: /api/studio/director/models"
nvidia-smi --query-gpu=memory.used,memory.total --format=csv,noheader | sed 's/^/  gpu   /'

if [ "${1:-}" = "--llm-tests" ]; then
  echo "LLM acceptance tests:"
  "$H3_ROOT/tools-venv/bin/python" "$H3_ROOT/llm/test_llm.py" | cut -c1-200
fi
exit $ok
