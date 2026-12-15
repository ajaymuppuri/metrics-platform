#!/usr/bin/env bash
# One git worktree per change, each with its own lake, ports and ClickHouse database.
#
#   scripts/worktree.sh new <branch>      create .claude/worktrees/<branch> from the latest origin/main, then set it up
#   scripts/worktree.sh setup             set up the worktree this is run in (also for ones Claude Code created)
#   scripts/worktree.sh list              list worktrees with their ports
#   scripts/worktree.sh remove <branch>   stop its services and delete the worktree; the branch stays
#
# Called by the Makefile. Setup writes data/worktree.mk, which the Makefile includes.

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
cd "$HERE"
MAIN="$(git worktree list --porcelain | sed -n '1s/^worktree //p')"
WORKTREES="$MAIN/.claude/worktrees"   # where Claude Code puts its worktrees too
MAX_SLOTS=20                          # ports 3101-3120 and 8101-8120, clear of ClickHouse's 8123

die() { echo "$*" >&2; exit 1; }

# Folder names can't contain "/": build/foo lives in build+foo (Claude Code does the same).
folder() { echo "$WORKTREES/${1//\//+}"; }

paths() { git worktree list --porcelain | sed -n 's/^worktree //p'; }

setting() { [[ -f "$1/data/worktree.mk" ]] && sed -n "s/^$2 := //p" "$1/data/worktree.mk"; }

LOCK=""
unlock() { [[ -z "$LOCK" ]] || rmdir "$LOCK" 2>/dev/null || true; }

# Agents may set up several worktrees at once, so slots are handed out under a lock.
lock() {
  local dir i
  dir="$(cd "$(git rev-parse --git-common-dir)" && pwd -P)/worktree-setup.lock"
  for ((i = 0; i < 50; i++)); do
    if mkdir "$dir" 2>/dev/null; then LOCK="$dir"; trap unlock EXIT; return 0; fi
    sleep 0.2
  done
  die "Another worktree setup is holding $dir. If none is running, delete that folder."
}

assign_slot() {
  local used=" " path port slot name
  lock
  while IFS= read -r path; do
    port="$(setting "$path" DAGSTER_PORT || true)"
    [[ -z "$port" ]] || used+="$port "
  done < <(paths)
  for ((slot = 1; slot <= MAX_SLOTS; slot++)); do
    [[ "$used" == *" $((3100 + slot)) "* ]] || break
  done
  ((slot <= MAX_SLOTS)) || die "All $MAX_SLOTS worktree slots are taken. Remove one: make worktrees"
  name="$(basename "$HERE" | tr '[:upper:]' '[:lower:]' | tr -c 'a-z0-9\n' '_')"
  mkdir -p data
  {
    echo "# Written by scripts/worktree.sh: this worktree's own ports and ClickHouse database."
    echo "DAGSTER_PORT := $((3100 + slot))"
    echo "API_PORT := $((8100 + slot))"
    echo "# Off by default. CLICKHOUSE=1 uses the main checkout's server, with this database."
    echo "CLICKHOUSE := 0"
    echo "CLICKHOUSE_DATABASE := core_metrics_wt_$name"
    echo "export CLICKHOUSE_DATABASE"
  } > data/worktree.mk
  unlock
  LOCK=""
}

cmd_setup() {
  [[ "$HERE" != "$MAIN" ]] || die "This is the main checkout. Create a worktree: make worktree NAME=<branch>"
  [[ -f data/worktree.mk ]] || assign_slot
  make --no-print-directory install CLICKHOUSE=0
  echo ""
  echo "Worktree ready: $HERE"
  echo "  Dagster port $(setting . DAGSTER_PORT), Metrics API port $(setting . API_PORT), its own lake in data/"
}

cmd_new() {
  local branch="${1:-}" dir
  [[ -n "$branch" ]] || die "Name the branch, e.g. make worktree NAME=build/currency-rates"
  git check-ref-format --branch "$branch" >/dev/null 2>&1 || die "Not a valid branch name: $branch"
  dir="$(folder "$branch")"
  [[ ! -e "$dir" ]] || die "Already exists: $dir"
  git fetch --quiet origin main   # always start from the latest main
  if git show-ref --verify --quiet "refs/heads/$branch"; then
    git worktree add "$dir" "$branch"
  else
    git worktree add --no-track -b "$branch" "$dir" origin/main
  fi
  "$dir/scripts/worktree.sh" setup
  echo "  Next: cd \"$dir\""
}

cmd_list() {
  local path branch
  while IFS= read -r path; do
    [[ -d "$path" ]] || continue
    branch="$(git -C "$path" branch --show-current)"
    printf "%-32s dagster %-6s api %-6s %s\n" "${branch:-(detached)}" \
      "$(if [[ "$path" == "$MAIN" ]]; then echo 3000; else setting "$path" DAGSTER_PORT || echo "-"; fi)" \
      "$(if [[ "$path" == "$MAIN" ]]; then echo 8000; else setting "$path" API_PORT || echo "-"; fi)" "$path"
  done < <(paths)
}

cmd_remove() {
  local branch="${1:-}" dir
  [[ -n "$branch" ]] || die "Name the worktree, e.g. make worktree-remove NAME=build/currency-rates"
  dir="$(folder "$branch")"
  paths | grep -Fxq "$dir" || die "No worktree at $dir. See: make worktrees"
  [[ "$HERE" != "$dir" ]] || die "You're in that worktree. Run this from $MAIN"
  # Check before stopping anything; git's own check comes after the services are gone.
  [[ -z "$(git -C "$dir" status --porcelain)" ]] || die "Uncommitted changes in $dir. Commit or discard them first."
  "$dir/scripts/services.sh" stop
  # `stop` covers `make run`. Something started by hand (make dagster, make api) is yours to stop.
  if DAGSTER_PORT="$(setting "$dir" DAGSTER_PORT || echo 3000)" \
      API_PORT="$(setting "$dir" API_PORT || echo 8000)" "$dir/scripts/services.sh" running; then
    die "A service is still running from $dir. Stop it (Ctrl-C in its terminal) and try again."
  fi
  git worktree remove "$dir"
  echo "Removed $dir. The branch is still there."
}

case "${1:-}" in
  new) cmd_new "${2:-}" ;;
  setup) cmd_setup ;;
  list) cmd_list ;;
  remove) cmd_remove "${2:-}" ;;
  *) echo "usage: $0 new <branch>|setup|list|remove <branch>" >&2; exit 2 ;;
esac
