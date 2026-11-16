#!/usr/bin/env bash
# Restart the studio API only when no generation is queued or running, so a deploy never kills a render.
#   scripts/safe-restart.sh [service ...]     (default: openhigs-studio)
set -euo pipefail
H3_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PORT="$(sed -n 's/^STUDIO_PORT=//p' "$H3_ROOT/.env" | tail -n1)"
SERVICES=("${@:-openhigs-studio}")

busy() {
  local q
  if q="$(curl -sf "http://127.0.0.1:${PORT:-8001}/api/queue")"; then
    python3 -c 'import json, sys; q = json.loads(sys.argv[1]); print(q["queued"] + q["running"])' "$q"
    return
  fi
  curl -sf "http://127.0.0.1:${PORT:-8001}/api/jobs" | python3 -c '
import json, sys
jobs = json.load(sys.stdin)["jobs"]
active = sum(1 for j in jobs if j["status"] in ("queued", "running"))
active += sum(1 for j in jobs for u in j.get("upscales") or [] if u.get("status") in ("queued", "running"))
print(active)'
}

while true; do
  n="$(busy || echo 0)"
  [ "$n" = "0" ] && break
  echo "$(date +%T) waiting: $n generation(s) queued or running"
  sleep 15
done
echo "$(date +%T) idle; restarting ${SERVICES[*]}"
sudo systemctl restart "${SERVICES[@]}"
for _ in $(seq 1 30); do
  curl -sf -o /dev/null "http://127.0.0.1:${PORT:-8001}/api/health" && { echo "healthy"; exit 0; }
  sleep 2
done
echo "service did not report healthy; check logs/studio.log" >&2
exit 1
