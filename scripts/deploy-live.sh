#!/usr/bin/env bash
# Deploy the current main to the running install without interrupting renders:
#   1. install backend deps and build the frontend into dist.next (the live dist keeps serving)
#   2. wait until no job is queued or running, restart the studio API (scripts/safe-restart.sh)
#   3. swap dist.next into place
# Usage: scripts/deploy-live.sh   (run from the install, after `git pull` / merge)
set -euo pipefail
H3_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
FE="$H3_ROOT/studio/frontend"
BE="$H3_ROOT/studio/backend"

echo "$(date +%T) backend deps"
uv pip install --python "$BE/venv/bin/python" -q -r "$BE/requirements.txt"

echo "$(date +%T) frontend build -> dist.next"
(cd "$FE" && npm ci --no-audit --no-fund --loglevel=error && npx tsc -b && npx vite build --outDir dist.next --emptyOutDir)

services=(openhigs-studio)
cpy="$H3_ROOT/ComfyUI/venv/bin/python"
if [ -x "$cpy" ]; then
  # ComfyUI imports the OpenH3-IR backend once, so a newly applied patch needs its restart too.
  hb="$("$cpy" -c 'import h3ir, os; print(os.path.dirname(h3ir.__file__))')/backend.py"
  if ! out="$("$cpy" "$H3_ROOT/deploy/patch_h3ir.py" "$hb" 2>&1)"; then
    # an older patch with no pristine copy beside it: start again from the released file
    uv pip install --python "$cpy" -q --reinstall --no-deps "open-h3-ir==0.4.1"
    out="$("$cpy" "$H3_ROOT/deploy/patch_h3ir.py" "$hb")"
  fi
  echo "$out"
  if echo "$out" | grep -q ': patched$'; then
    services+=(openhigs-comfyui)
  fi
fi

"$H3_ROOT/scripts/safe-restart.sh" "${services[@]}"

echo "$(date +%T) swapping frontend"
rm -rf "$FE/dist.prev"
[ -d "$FE/dist" ] && mv "$FE/dist" "$FE/dist.prev"
mv "$FE/dist.next" "$FE/dist"
echo "$(date +%T) deployed"
