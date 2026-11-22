#!/usr/bin/env bash
# Restore a studio backup made by scripts/backup.sh. Normally run through setup.sh on a fresh clone:
#
#   git clone https://github.com/devesh2003/openhigs.git ~/openhigs
#   cd ~/openhigs && ./setup.sh --restore ~/backups/openhigs-state-<time>
#
# setup.sh calls it twice: first, before installing anything (studio state, uncommitted code, .env,
# nginx password and extra locations), so the install builds the restored code and starts the
# services on the restored data; then with --units at the end, to install and start your own systemd
# units. Anything the restore replaces is kept next to it as <name>.pre-restore-<time>.
#
#   scripts/restore.sh [--target DIR] [--units] [--force] [--yes] BACKUP_DIR
#     --target DIR   restore the files into DIR instead of your home folder, to try a backup without
#                    touching this server (no services, nginx or systemd changes)
#     --units        only install and start the systemd units saved in the backup
#     --force        restore again even if this backup was already restored here
set -euo pipefail

HOME_DIR="$(realpath "$HOME")"
TARGET="$HOME_DIR" UNITS=0 YES=0 FORCE=0 BACKUP=""

log() { printf '\n== %s\n' "$*"; }
die() { echo "error: $*" >&2; exit 1; }

while [ $# -gt 0 ]; do
  case "$1" in
    --target) TARGET="$(realpath -m "${2:?--target needs a directory}")"; shift 2 ;;
    --units) UNITS=1; shift ;;
    --force) FORCE=1; shift ;;
    -y|--yes) YES=1; shift ;;
    -h|--help) sed -n '2,/^set -e/{/^set -e/d;s/^# \{0,1\}//;p}' "$0"; exit 0 ;;
    -*) die "unknown option: $1 (see --help)" ;;
    *) BACKUP="$1"; shift ;;
  esac
done
[ -n "$BACKUP" ] || die "usage: $0 [--target DIR] [--units] [--force] [--yes] BACKUP_DIR"
BACKUP="$(realpath "$BACKUP")"
REAL=0; [ "$TARGET" = "$HOME_DIR" ] && REAL=1
STAMP="$(date +%Y%m%d-%H%M%S)"
TAR="$BACKUP/state.tar"
shopt -s nullglob
SAVED_UNITS=("$BACKUP"/system/units/*.service)
shopt -u nullglob

if [ "$UNITS" = 1 ]; then
  [ "$REAL" = 1 ] || exit 0
  names=()
  for u in "${SAVED_UNITS[@]}"; do
    sudo install -m 644 "$u" /etc/systemd/system/
    names+=("$(basename "$u")")
  done
  if [ ${#names[@]} -eq 0 ]; then echo "no extra systemd units in the backup"; exit 0; fi
  sudo systemctl daemon-reload
  sudo systemctl enable -q --now "${names[@]}"
  echo "installed and started ${names[*]}"
  exit 0
fi

log "Checking the backup"
[ -f "$TAR" ] && [ -f "$BACKUP/SHA256SUMS" ] || die "no state.tar and SHA256SUMS in $BACKUP"
REPO="$(tar -xOf "$TAR" --occurrence=1 .openhigs-backup/info | sed -n 's/^repo=//p')"
[ -d "$TARGET/$REPO/.git" ] || die "$TARGET/$REPO is not a git checkout: clone the repo there first"
MARKER="$TARGET/$REPO/logs/restored-from"
SUM="$(head -n1 "$BACKUP/SHA256SUMS" | cut -d' ' -f1)"
if [ "$FORCE" != 1 ] && [ -f "$MARKER" ] && grep -q "^$SUM " "$MARKER"; then
  echo "  already restored from this backup ($(sed -n "s/^$SUM //p" "$MARKER")); skipping (--force restores again)"
  exit 0
fi
(cd "$BACKUP" && sha256sum -c --quiet SHA256SUMS) || die "checksum mismatch: the copy of the backup is incomplete or damaged"
echo "  checksums ok"
mkdir -p "$TARGET"
need=$(stat -c %s "$TAR")
avail=$(df -B1 --output=avail "$TARGET" | tail -1)
(( avail > need + (1 << 30) )) || die "not enough space in $TARGET: need $(numfmt --to=iec "$need"), have $(numfmt --to=iec "$avail")"

mapfile -t PATHS < <(tar -xOf "$TAR" --occurrence=1 .openhigs-backup/paths.txt)
echo
echo "This restores into $TARGET:"
printf '  %s\n' "${PATHS[@]}"
existing=()
for p in "${PATHS[@]}"; do [ -e "$TARGET/$p" ] && existing+=("$p"); done
if [ ${#existing[@]} -gt 0 ]; then
  echo "Already present, will be kept as <name>.pre-restore-$STAMP:"
  printf '  %s\n' "${existing[@]}"
fi
if [ "$YES" != 1 ]; then
  [ -t 0 ] || die "not interactive: re-run with --yes to confirm"
  read -r -p "Continue? [y/N] " answer
  [[ $answer == [yY]* ]] || die "cancelled"
fi

stopped=()
if [ "$REAL" = 1 ]; then
  for u in openhigs-studio "${SAVED_UNITS[@]##*/}"; do
    if systemctl is-active -q "$u" 2>/dev/null; then sudo systemctl stop "$u"; stopped+=("$u"); fi
  done
  [ ${#stopped[@]} -eq 0 ] || echo "  stopped ${stopped[*]} while restoring"
fi

log "Extracting state.tar"
STG="$TARGET/.openhigs-restore-$STAMP"
mkdir -p "$STG"
tar -xpf "$TAR" -C "$STG"
B="$STG/.openhigs-backup"
SAVED_CODE="$TARGET/openhigs-restore-code-$STAMP"

log "Restoring uncommitted code"
keep_code() { mkdir -p "$SAVED_CODE"; cp -a "$1" "$SAVED_CODE/"; echo "    saved in $SAVED_CODE/$(basename "$1")"; }
for d in "$B"/code/*/; do
  [ -d "$d" ] || continue
  d="${d%/}"
  repo="$(basename "$d")"
  dst="$TARGET/$repo"
  info() { sed -n "s/^$1=//p" "$d/info"; }
  head="$(info head)" branch="$(info branch)" wt="$(info worktree_of)"

  if [ ! -e "$dst" ] && [ -n "$wt" ] && [ -d "$TARGET/$wt/.git" ]; then
    main="$TARGET/$wt"
    [ -f "$d/unpushed.bundle" ] && git -C "$main" fetch -q "$d/unpushed.bundle" HEAD
    git -C "$main" cat-file -e "$head^{commit}" 2>/dev/null || git -C "$main" fetch -q origin || true
    if [ -z "$branch" ]; then git -C "$main" worktree add -q --detach "$dst" "$head"
    elif git -C "$main" show-ref -q --verify "refs/heads/$branch"; then git -C "$main" worktree add -q "$dst" "$branch"
    else git -C "$main" worktree add -q -b "$branch" "$dst" "$head"; fi
    echo "  $repo: created as a worktree of $wt on ${branch:-$head}"
  fi
  if ! git -C "$dst" rev-parse -q --verify HEAD >/dev/null 2>&1; then
    echo "  $repo: no checkout at $dst"; keep_code "$d"; continue
  fi
  [ -f "$d/unpushed.bundle" ] && git -C "$dst" fetch -q "$d/unpushed.bundle" HEAD
  if [ -n "$(git -C "$dst" status --porcelain --untracked-files=no)" ]; then
    echo "  $repo: checkout has local changes, left as is"; keep_code "$d"; continue
  fi
  cur="$(git -C "$dst" rev-parse HEAD)"
  [ "$cur" = "$head" ] || echo "  $repo: checkout is at ${cur:0:7}, backup was taken at ${head:0:7}"
  if [ ! -s "$d/changes.patch" ]; then
    echo "  $repo: no uncommitted changes in the backup"
  elif git -C "$dst" apply --check --binary "$d/changes.patch" 2>/dev/null; then
    git -C "$dst" apply --binary "$d/changes.patch"
    echo "  $repo: re-applied $(git -C "$dst" diff --shortstat HEAD | xargs)"
  elif git -C "$dst" apply --check --reverse --binary "$d/changes.patch" 2>/dev/null; then
    echo "  $repo: the backed-up changes are already in this checkout"
  else
    echo "  $repo: the backed-up changes don't apply cleanly to ${cur:0:7}"; keep_code "$d"
  fi
  tar -xf "$d/untracked.tar" -C "$dst" --skip-old-files
done

log "Moving data into place"
for p in "${PATHS[@]}"; do
  src="$STG/$p" dst="$TARGET/$p"
  [ -e "$src" ] || [ -e "$B/sqlite/$p" ] || continue
  for f in "$dst" "$dst-wal" "$dst-shm" "$dst-journal"; do
    if [ -e "$f" ] || [ -L "$f" ]; then mv "$f" "$f.pre-restore-$STAMP"; fi
  done
  mkdir -p "$(dirname "$dst")"
  if [ -e "$src" ]; then mv "$src" "$dst"; fi
done
dbs=()
while IFS= read -r -d '' f; do
  f="${f#./}"
  dst="$TARGET/$f"
  rm -f "$dst-wal" "$dst-shm" "$dst-journal"
  mkdir -p "$(dirname "$dst")"
  mv "$B/sqlite/$f" "$dst"
  dbs+=("$f")
done < <(cd "$B/sqlite" && find . -type f -print0)
echo "  done"

log "Checking restored databases"
python3 - "$TARGET" "${dbs[@]}" <<'EOF'
import os, sqlite3, sys

target, dbs = sys.argv[1], sys.argv[2:]
bad = 0
for rel in dbs:
    path = os.path.join(target, rel)
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    check = con.execute("pragma quick_check").fetchone()[0]
    bad += check != "ok"
    line = f"  {rel}: {check}"
    if os.path.basename(rel) == "studio.db":
        data = os.path.dirname(path)
        tables = {r[0] for r in con.execute("select name from sqlite_master where type='table'")}
        cols = {t: {r[1] for r in con.execute(f"pragma table_info('{t}')")} for t in tables}
        counts = [f"{con.execute(f'select count(*) from {t}').fetchone()[0]} {t.removeprefix('cine_')}"
                  for t in ("cine_projects", "cine_scenes", "cine_clips", "jobs", "uploads") if t in tables]
        missing = 0
        if {"status", "video_url"} <= cols.get("jobs", set()):
            for (url,) in con.execute("select video_url from jobs where status = 'done' and video_url like '/media/outputs/%'"):
                missing += not os.path.exists(os.path.join(data, "outputs", url.removeprefix("/media/outputs/")))
        if {"id", "ext"} <= cols.get("uploads", set()):
            live = " where deleted_at is null" if "deleted_at" in cols["uploads"] else ""
            for uid, ext in con.execute(f"select id, ext from uploads{live}"):
                missing += not os.path.exists(os.path.join(data, "uploads", f"{uid}.{ext}"))
        line += f", {', '.join(counts)}; {missing} referenced media file(s) missing"
    con.close()
    print(line)
sys.exit(1 if bad else 0)
EOF
rm -rf "$STG"

if [ "$REAL" = 1 ] && [ -d "$BACKUP/system/nginx" ]; then
  log "Restoring the nginx password and extra locations"
  group=root; getent group www-data >/dev/null && group=www-data
  if [ -f "$BACKUP/system/nginx/studio_htpasswd" ]; then
    sudo install -m 640 -o root -g "$group" "$BACKUP/system/nginx/studio_htpasswd" /etc/nginx/.studio_htpasswd
    echo "  /etc/nginx/.studio_htpasswd"
  fi
  for f in "$BACKUP"/system/nginx/*.conf; do
    [ -f "$f" ] || continue
    sudo install -D -m 644 "$f" "/etc/nginx/openhigs.d/$(basename "$f")"
    echo "  /etc/nginx/openhigs.d/$(basename "$f")"
  done
fi

mkdir -p "$(dirname "$MARKER")"
echo "$SUM $(basename "$BACKUP"), restored $(date -R)" >> "$MARKER"

echo
echo "Restore finished."
replaced=$(for p in "${PATHS[@]}"; do ls -d "$TARGET/$p.pre-restore-$STAMP" 2>/dev/null || true; done)
if [ -n "$replaced" ]; then
  echo "What was there before is kept here; delete it once you're happy with the restore:"
  echo "$replaced" | sed 's/^/  /'
fi
if [ "$REAL" = 1 ] && [ -z "${OPENHIGS_SETUP:-}" ]; then
  echo
  echo "Next, install what the restored code needs and start everything:"
  echo "  cd $TARGET/$REPO && ./setup.sh && scripts/restore.sh --units $BACKUP"
fi
