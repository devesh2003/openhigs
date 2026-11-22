#!/usr/bin/env bash
# Back up the studio state into one folder you can copy off the server and restore on a new one with
# `./setup.sh --restore <folder>`. Covers studio projects, renders and uploads (studio/data), .env,
# Director workspaces (~/director) and threads (~/.codex), uncommitted code in this repo and its
# worktrees, the nginx password and extra locations, and your own systemd units. Model weights and
# environments are not included; setup.sh rebuilds them.
#
#   scripts/backup.sh [OUTPUT_PARENT_DIR]      (default ~/backups)
#
# Add your own folders or files (paths relative to your home folder, one per line) to
# ~/.openhigs-backup-extra. Safe to run while the studio is working: nothing is stopped and SQLite
# databases are copied with SQLite's online backup API. For a clean final backup, stop the services first.
set -euo pipefail
umask 077

H3_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ROOT="$(realpath "$HOME")"
[[ "$H3_ROOT" == "$ROOT"/* ]] || { echo "error: the repo must be inside your home folder ($ROOT)" >&2; exit 1; }
REPO="${H3_ROOT#"$ROOT"/}"
OUT="$(realpath -m "${1:-$ROOT/backups}")/openhigs-state-$(date +%Y%m%d-%H%M%S)"
EXTRA_FILE="$ROOT/.openhigs-backup-extra"
DIRECTOR_HOME="$(sed -n 's/^DIRECTOR_HOME=//p' "$H3_ROOT/.env" 2>/dev/null | tail -n1)"
DIRECTOR_HOME="$(realpath -m "${DIRECTOR_HOME:-$ROOT/director}")"

# Relative to the home folder; globs are expanded at backup time and missing paths are skipped.
INCLUDE=(
  "$REPO/studio/data" "$REPO/.env"
  "${DIRECTOR_HOME#"$ROOT"/}"
  .codex/sessions '.codex/*.jsonl' .codex/config.toml '.codex/*.sqlite'
  .openhigs-backup-extra
)
SKIP=('.codex/logs_*')
# Directories never copied: environments and caches that setup.sh or the tools recreate.
PRUNE=(venv node_modules __pycache__ .ipynb_checkpoints)

log() { printf '\n== %s\n' "$*"; }
die() { echo "error: $*" >&2; exit 1; }

if [ -f "$EXTRA_FILE" ]; then
  while IFS= read -r line; do
    line="${line%%#*}"; line="${line%"${line##*[![:space:]]}"}"
    [ -n "$line" ] && INCLUDE+=("$line")
  done < "$EXTRA_FILE"
fi

cd "$ROOT"
STAGE="$OUT/.stage"
META="$STAGE/.openhigs-backup"
mkdir -p "$META/sqlite" "$META/code"
trap 'rm -rf "$STAGE"' EXIT

log "Collecting paths under $ROOT"
shopt -s nullglob
paths=()
for pat in "${INCLUDE[@]}"; do
  found=0
  for p in $pat; do
    # shellcheck disable=SC2053  # $s is a glob pattern
    for s in "${SKIP[@]}"; do [[ $p == $s ]] && continue 2; done
    [ -e "$p" ] || continue
    paths+=("$p")
    found=1
  done
  [ "$found" = 1 ] || echo "  not found, skipped: $pat"
done
shopt -u nullglob
printf '%s\n' "${paths[@]}" > "$META/paths.txt"
echo "repo=$REPO" > "$META/info"

excl=(); for d in "${PRUNE[@]}"; do excl+=("--exclude=$d"); done
need=$(du -scb "${excl[@]}" "${paths[@]}" | tail -1 | cut -f1)
avail=$(df -B1 --output=avail "$OUT" | tail -1)
(( avail > need + (1 << 30) )) || die "not enough space in $OUT: need $(numfmt --to=iec "$need"), have $(numfmt --to=iec "$avail")"
echo "  ${#paths[@]} paths, about $(numfmt --to=iec "$need")"

log "Copying SQLite databases"
prune=(); for d in "${PRUNE[@]}"; do prune+=(-name "$d" -o); done; unset 'prune[-1]'
find "${paths[@]}" \( -type d \( "${prune[@]}" \) \) -prune -o -print0 > "$STAGE/all.list"
python3 - "$STAGE" "$META" <<'EOF'
import os, sqlite3, sys

stage, meta = sys.argv[1:3]
names = [os.fsdecode(n) for n in open(f"{stage}/all.list", "rb").read().split(b"\0")[:-1]]
dbs = []
for p in names:
    if p.endswith((".db", ".sqlite", ".sqlite3")) and os.path.isfile(p) and not os.path.islink(p):
        with open(p, "rb") as f:
            if f.read(16) == b"SQLite format 3\0":
                dbs.append(p)
skip = {s for d in dbs for s in (d, d + "-wal", d + "-shm", d + "-journal")}
with open(f"{stage}/data.list", "wb") as f:
    for p in names:
        if p not in skip:
            f.write(os.fsencode(p) + b"\0")

for d in sorted(dbs):
    dst = os.path.join(meta, "sqlite", d)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    try:
        src = sqlite3.connect(f"file:{d}?mode=ro", uri=True, timeout=60)
        src.execute("select 1 from sqlite_master limit 1")
    except sqlite3.Error:
        src = sqlite3.connect(d, timeout=60)
    out = sqlite3.connect(dst)
    src.backup(out)
    check = out.execute("pragma quick_check").fetchone()[0]
    note = ""
    if os.path.basename(d) == "studio.db":
        busy = out.execute("select count(*) from jobs where status in ('queued', 'running')").fetchone()[0]
        if busy:
            note = f" ({busy} job(s) queued or running: their output may be missing or partial)"
    out.close()
    src.close()
    if check != "ok":
        sys.exit(f"copy of {d} failed its integrity check: {check}")
    print(f"  {d}: {os.path.getsize(dst) / 1e6:.1f} MB{note}")
EOF

log "Saving uncommitted code"
repos=("$REPO")
while IFS= read -r wt; do
  [ "$wt" != "$H3_ROOT" ] && [[ "$wt" == "$ROOT"/* ]] && repos+=("${wt#"$ROOT"/}")
done < <(git -C "$H3_ROOT" worktree list --porcelain | sed -n 's/^worktree //p')
for repo in "${repos[@]}"; do
  d="$META/code/$repo"
  mkdir -p "$d"
  head=$(git -C "$repo" rev-parse HEAD)
  worktree_of=""
  [ "$repo" != "$REPO" ] && worktree_of="$REPO"
  {
    echo "head=$head"
    echo "branch=$(git -C "$repo" branch --show-current)"
    echo "worktree_of=$worktree_of"
    echo "origin=$(git -C "$repo" remote get-url origin 2>/dev/null || true)"
  } > "$d/info"
  git -C "$repo" diff --binary HEAD > "$d/changes.patch"
  (cd "$repo" && git ls-files -z -o --exclude-standard | { grep -zv '\.ipynb_checkpoints/' || true; } \
    | tar --null -T - -cf "$d/untracked.tar")
  unpushed=$(git -C "$repo" rev-list --count HEAD --not --remotes)
  [ "$unpushed" -gt 0 ] && git -C "$repo" bundle create -q "$d/unpushed.bundle" HEAD --not --remotes
  echo "  $repo @ ${head:0:7}: $(git -C "$repo" diff --shortstat HEAD | xargs)," \
    "$(tar -tf "$d/untracked.tar" | grep -vc '/$' || true) untracked file(s), $unpushed unpushed commit(s)"
done

log "Saving server config"
SYS="$OUT/system"
mkdir -p "$SYS/nginx" "$SYS/units"
if sudo -n true 2>/dev/null; then
  if sudo test -f /etc/nginx/.studio_htpasswd; then
    # shellcheck disable=SC2024  # read as root, written as this user
    sudo cat /etc/nginx/.studio_htpasswd > "$SYS/nginx/studio_htpasswd"
    echo "  nginx password file"
  fi
else
  echo "  no passwordless sudo: nginx password file not saved"
fi
for f in /etc/nginx/openhigs.d/*.conf; do
  [ -f "$f" ] && cp "$f" "$SYS/nginx/" && echo "  nginx extra locations: $(basename "$f")"
done
# Units that run something from the backed-up folders or the repo (setup.sh installs the openhigs-* ones).
printf "$ROOT/%s\n" "${paths[@]}" > "$STAGE/unit-paths"
echo "$H3_ROOT/" >> "$STAGE/unit-paths"
for u in /etc/systemd/system/*.service; do
  case "$(basename "$u")" in openhigs-*) continue ;; esac
  grep -qFf "$STAGE/unit-paths" "$u" && cp "$u" "$SYS/units/" && echo "  systemd unit: $(basename "$u")"
done

log "Writing manifest"
{
  echo "OpenHigs state backup taken $(date -R) on $(hostname), from $ROOT"
  echo
  echo "state.tar (paths relative to the home folder):"
  du -sh "${excl[@]}" "${paths[@]}" | sed 's/^/  /'
  echo "  .openhigs-backup/   SQLite copies, uncommitted code (patch + untracked files)"
  echo
  echo "system/: $(cd "$SYS" && find . -type f | sed 's|^\./||' | tr '\n' ' ')"
  echo
  echo "Code at backup time:"
  for f in "$META"/code/*/info; do
    echo "  $(basename "$(dirname "$f")"): $(tr '\n' ' ' < "$f")"
  done
  echo
  echo "Not included: model weights and Python environments (setup.sh rebuilds them), ComfyUI"
  echo "input/output (raw copies of studio media), caches."
  echo
  echo "Restore on a new server (see README, \"Moving to a new server\"):"
  echo "  git clone https://github.com/devesh2003/openhigs.git ~/$REPO"
  echo "  rsync -avP <this folder> ubuntu@<new-ip>:backups/      # from where the backup is kept"
  echo "  cd ~/$REPO && ./setup.sh --restore ~/backups/$(basename "$OUT")"
} > "$OUT/MANIFEST.txt"

log "Writing state.tar"
set +e
nice -n 10 ionice -c2 -n7 tar -cf - --ignore-failed-read --warning=no-file-changed --warning=no-file-removed \
    -C "$STAGE" .openhigs-backup \
    -C "$ROOT" --null --no-recursion -T "$STAGE/data.list" \
  | tee "$OUT/state.tar" | sha256sum > "$STAGE/sum"
st=("${PIPESTATUS[@]}")
set -e
# tar exits 1 when a file changed while it was read (a render in progress); that's expected here.
(( st[0] <= 1 && st[1] == 0 && st[2] == 0 )) || die "writing state.tar failed (exit codes ${st[*]})"
{
  echo "$(cut -d' ' -f1 "$STAGE/sum")  state.tar"
  (cd "$OUT" && find system -type f -print0 | sort -z | xargs -0 -r sha256sum)
} > "$OUT/SHA256SUMS"

ip=$(curl -s --max-time 3 https://api.ipify.org 2>/dev/null || true)
cat <<EOF

Backup ready: $OUT ($(du -sh "$OUT" | cut -f1))

Copy it off the server, e.g. to your laptop (run this there; re-run it to resume if it stops):
  rsync -avP ubuntu@${ip:-<server-ip>}:$OUT ~/openhigs-backups/
Then check the copy:  cd ~/openhigs-backups/$(basename "$OUT") && shasum -a 256 -c SHA256SUMS
EOF
