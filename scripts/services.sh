#!/usr/bin/env bash
# Start, stop and check the local services, ending with a ✓ / ✗ summary.
#
#   scripts/services.sh run       (FRESH=1: wipe and rebuild the data first) start ClickHouse, Dagster and the Metrics API, print the summary, wait for Ctrl-C
#   scripts/services.sh status    print the summary for whatever is running now
#   scripts/services.sh stop      stop everything started by `run`, plus any of our own processes still holding a service port
#   scripts/services.sh installed print the summary of what `make install` installed
#   scripts/services.sh running   exit 0 if any service is running, naming each (used by make reset)
#   scripts/services.sh writers-running   exit 0 if Dagster or the API is running (used by make lake-build)
#
# Called by the Makefile, which sets the variables below.

set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DATA="$ROOT/data"
LOGS="$DATA/logs"
UV="${UV:-uv}"
CLICKHOUSECTL="${CLICKHOUSECTL:-clickhousectl}"
CLICKHOUSE="${CLICKHOUSE:-1}"
CLICKHOUSE_DIR="$DATA/clickhouse"
CLICKHOUSE_HTTP_PORT="${CLICKHOUSE_HTTP_PORT:-8123}"
DAGSTER_DEFS="${DAGSTER_DEFS:-packages/orchestration/definitions.py}"
DAGSTER_PORT="${DAGSTER_PORT:-3000}"
DAGSTER_PID_FILE="$LOGS/dagster.pid"
API_PORT="${API_PORT:-8000}"
API_PID_FILE="$LOGS/api.pid"
export DAGSTER_HOME="${DAGSTER_HOME:-$DATA/dagster_home}"
export DO_NOT_TRACK=1   # opt clickhousectl out of telemetry
cd "$ROOT"

if [[ -t 1 && -z "${NO_COLOR:-}" ]]; then
  GREEN=$'\033[32m' RED=$'\033[31m' GREY=$'\033[90m' BOLD=$'\033[1m' RESET=$'\033[0m'
else
  GREEN="" RED="" GREY="" BOLD="" RESET=""
fi

FRESH="${FRESH:-1}"
FAILED=0
ok()   { printf "  %s✓%s %-12s %s\n" "$GREEN" "$RESET" "$1" "$2"; }
fail() { printf "  %s✗%s %-12s %s\n" "$RED" "$RESET" "$1" "$2"; FAILED=1; }
skip() { printf "  %s–%s %-12s %s\n" "$GREY" "$RESET" "$1" "$2"; }
heading() { printf "\n%s%s%s\n" "$BOLD" "$1" "$RESET"; }

# Show the end of a log after a failure, indented under the summary line.
show_log() {
  [[ -f "$1" ]] || return 0
  printf "%s" "$GREY"; tail -n "${2:-8}" "$1" | sed 's/^/      /'; printf "%s" "$RESET"
}

clickhouse_up() { curl -fs --max-time 2 "http://localhost:$CLICKHOUSE_HTTP_PORT/ping" >/dev/null 2>&1; }
dagster_up()    { curl -fs --max-time 2 "http://localhost:$DAGSTER_PORT/server_info" >/dev/null 2>&1; }
dagster_pid()   { [[ -f "$DAGSTER_PID_FILE" ]] && cat "$DAGSTER_PID_FILE"; }
api_up()        { curl -fs --max-time 2 "http://localhost:$API_PORT/health" >/dev/null 2>&1; }
api_pid()       { [[ -f "$API_PID_FILE" ]] && cat "$API_PID_FILE"; }

# Which services answer, by name. `running` and `writers-running` print one line per answering service.
report_up() {  # report_up <check> <name> <port>
  "$1" || return 1
  echo "$2 is answering on port $3."
}
running_services() {
  local any=1
  # With CLICKHOUSE=0 a ClickHouse on the port isn't ours (worktrees share the main checkout's), so it isn't reported.
  if [[ "$CLICKHOUSE" == "1" ]]; then
    report_up clickhouse_up "ClickHouse" "$CLICKHOUSE_HTTP_PORT" && any=0
  fi
  report_up dagster_up "Dagster" "$DAGSTER_PORT" && any=0
  report_up api_up "Metrics API" "$API_PORT" && any=0
  return $any
}
writers_running() {
  local any=1
  report_up dagster_up "Dagster" "$DAGSTER_PORT" && any=0
  report_up api_up "Metrics API" "$API_PORT" && any=0
  return $any
}

# wait_for <check> <seconds> [pid]: poll until the check passes; stop early if pid dies.
wait_for() {
  local check=$1 seconds=$2 pid=${3:-} i
  for ((i = 0; i < seconds; i++)); do
    "$check" && return 0
    [[ -n "$pid" ]] && ! kill -0 "$pid" 2>/dev/null && return 1
    sleep 1
  done
  "$check"
}

duckdb_line() {
  local version
  if version=$("$UV" run --frozen python -c \
      "import duckdb; duckdb.sql('LOAD ducklake; LOAD sqlite'); print(duckdb.__version__)" 2>"$LOGS/duckdb.log"); then
    ok "DuckDB" "$version with DuckLake (embedded, nothing to start)"
  else
    fail "DuckDB" "couldn't load DuckDB or its extensions; run: make install"
    show_log "$LOGS/duckdb.log" 4
  fi
}

clickhouse_line() {
  if [[ "$CLICKHOUSE" != "1" ]]; then
    skip "ClickHouse" "skipped (CLICKHOUSE=0)"
  elif clickhouse_up; then
    ok "ClickHouse" "http://localhost:$CLICKHOUSE_HTTP_PORT   (SQL shell: make ch-client)"
  else
    fail "ClickHouse" "not responding on port $CLICKHOUSE_HTTP_PORT"
    show_log "$LOGS/clickhouse.log"
  fi
}

dagster_line() {
  if dagster_up; then
    ok "Dagster" "http://localhost:$DAGSTER_PORT"
  else
    fail "Dagster" "not responding on port $DAGSTER_PORT"
    show_log "$LOGS/dagster.log"
  fi
}

api_line() {
  if api_up; then
    ok "Metrics API" "http://localhost:$API_PORT   (docs: /docs)"
  else
    fail "Metrics API" "not responding on port $API_PORT"
    show_log "$LOGS/api.log"
  fi
}

summary() {
  heading "Services"
  duckdb_line
  clickhouse_line
  dagster_line
  api_line
}

start_clickhouse() {
  [[ "$CLICKHOUSE" == "1" ]] || return 0
  if [[ ! -f "$CLICKHOUSE_DIR/.initialised" ]]; then
    echo "ClickHouse isn't installed." > "$LOGS/clickhouse.log"
    echo "Run: make install-clickhouse (or make run CLICKHOUSE=0)" >> "$LOGS/clickhouse.log"
    return 0
  fi
  clickhouse_up && return 0
  echo "Starting ClickHouse..."
  (cd "$CLICKHOUSE_DIR" && "$CLICKHOUSECTL" local clickhouse start) > "$LOGS/clickhouse.log" 2>&1
  wait_for clickhouse_up 30
}

stop_clickhouse() {
  [[ "$CLICKHOUSE" == "1" ]] || return 0
  [[ -f "$CLICKHOUSE_DIR/.initialised" ]] || return 0
  # A failure is not fatal here: stop_all checks the port afterwards and stops our own
  # ClickHouse directly. The output goes to the log, so say where.
  (cd "$CLICKHOUSE_DIR" && "$CLICKHOUSECTL" local clickhouse stop) >> "$LOGS/clickhouse.log" 2>&1 \
    || echo "clickhousectl couldn't stop ClickHouse (see data/logs/clickhouse.log)."
}

start_dagster() {
  if dagster_up; then
    echo "Dagster is already running on port $DAGSTER_PORT."
    return 0
  fi
  echo "Starting Dagster (this takes about 15 seconds)..."
  # Job control gives Dagster its own process group, so stop_dagster can stop the
  # webserver, daemon and code server together. Logs go to a file so the summary
  # stays the last thing on screen; `make logs` follows them.
  # CLICKHOUSE_ENABLED loads the ClickHouse copy assets (DESIGN.md §7a). It's set here,
  # not exported by the Makefile, so `make test` sees the same assets with or without it.
  set -m
  CLICKHOUSE_ENABLED="$CLICKHOUSE" "$ROOT/.venv/bin/dagster" dev -f "$DAGSTER_DEFS" -p "$DAGSTER_PORT" \
    > "$LOGS/dagster.log" 2>&1 &
  local pid=$!
  set +m
  echo "$pid" > "$DAGSTER_PID_FILE"
  wait_for dagster_up 90 "$pid"
}

stop_dagster() {
  local pid
  pid=$(dagster_pid) || return 0
  if kill -0 -- "-$pid" 2>/dev/null || kill -0 "$pid" 2>/dev/null; then
    # Signal the whole process group (negative pid), then wait up to 15 seconds. The group
    # is tested, not just the leader: a dead leader can leave the daemon running.
    kill -TERM -- "-$pid" 2>/dev/null || kill -TERM "$pid" 2>/dev/null
    for _ in {1..30}; do kill -0 -- "-$pid" 2>/dev/null || break; sleep 0.5; done
    kill -KILL -- "-$pid" 2>/dev/null || true
  fi
  rm -f "$DAGSTER_PID_FILE"
}

# The API reads dbt/target/{semantic_manifest,manifest}.json; parse once if they're missing.
# It opens the lake read-only, so it can run while Dagster writes (and before the lake exists:
# /health then reports "degraded" and queries return lake_missing).
start_api() {
  if api_up; then
    echo "Metrics API is already running on port $API_PORT."
    return 0
  fi
  echo "Starting the Metrics API..."
  if [[ ! -f "$ROOT/dbt/target/semantic_manifest.json" ]]; then
    (cd "$ROOT/dbt" && "$UV" run --frozen dbt parse) > "$LOGS/api.log" 2>&1 || return 0
  fi
  set -m
  "$ROOT/.venv/bin/uvicorn" --app-dir packages metrics_api.app:app --port "$API_PORT" \
    >> "$LOGS/api.log" 2>&1 &
  local pid=$!
  set +m
  echo "$pid" > "$API_PID_FILE"
  wait_for api_up 30 "$pid"
}

stop_api() {
  local pid
  pid=$(api_pid) || return 0
  if kill -0 "$pid" 2>/dev/null; then
    kill -TERM -- "-$pid" 2>/dev/null || kill -TERM "$pid" 2>/dev/null
    for _ in {1..20}; do kill -0 "$pid" 2>/dev/null || break; sleep 0.5; done
    kill -KILL -- "-$pid" 2>/dev/null || true
  fi
  rm -f "$API_PID_FILE"
}

# --- Stopping processes that have no PID file ------------------------------------------------
# A Dagster or API from `make dagster` / `make api`, or one whose PID file was lost, still
# answers on its port. stop_all finds the listener and stops it only if it is ours.

ROOT_REAL="$(cd "$ROOT" && pwd -P)"

listening_pids() { lsof -nP -iTCP:"$1" -sTCP:LISTEN -t 2>/dev/null | sort -u; }
pid_command()    { ps -ww -o command= -p "$1" 2>/dev/null; }
pid_cwd()        { lsof -a -p "$1" -d cwd -Fn 2>/dev/null | sed -n 's/^n//p' | head -1; }

# under <dir> <command> <cwd>: the command line or the working directory is inside <dir>.
under() {
  # A worktree under .claude/worktrees is another checkout's services, not ours.
  if [[ "$1" == "$ROOT" && ( "$2" == *"$ROOT/.claude/worktrees/"* || "$3/" == "$ROOT/.claude/worktrees/"* \
      || "$2" == *"$ROOT_REAL/.claude/worktrees/"* || "$3/" == "$ROOT_REAL/.claude/worktrees/"* ) ]]; then
    return 1
  fi
  [[ "$2" == *"$1/"* || "$3/" == "$1/"* ]] && return 0
  [[ "$1" == "$ROOT" && ( "$2" == *"$ROOT_REAL/"* || "$3/" == "$ROOT_REAL/"* ) ]]
}

# is_ours <kind> <pid>: the process is the service this repo starts.
#   dagster:    command contains "dagster"; command line or cwd under this repo
#   api:        command contains "uvicorn" and "metrics_api"; command line or cwd under this repo
#   clickhouse: command contains "clickhouse"; command line or cwd under data/clickhouse
is_ours() {
  local cmd cwd
  cmd=$(pid_command "$2") || return 1
  [[ -n "$cmd" ]] || return 1
  cwd=$(pid_cwd "$2")
  case "$1" in
    dagster)    [[ "$cmd" == *dagster* ]] && under "$ROOT" "$cmd" "$cwd" ;;
    api)        [[ "$cmd" == *uvicorn* && "$cmd" == *metrics_api* ]] && under "$ROOT" "$cmd" "$cwd" ;;
    clickhouse) [[ "$cmd" == *clickhouse* ]] && under "$CLICKHOUSE_DIR" "$cmd" "$cwd" ;;
  esac
}

# stop_stray <name> <port> <port variable> <kind> <check>: if something still answers, stop it
# when it is ours; otherwise say who holds the port. Returns 1 if the service is still up.
stop_stray() {
  local name=$1 port=$2 var=$3 kind=$4 check=$5 pid pids pgid
  "$check" || return 0
  if ! command -v lsof >/dev/null 2>&1; then
    echo "$name is still answering on port $port, and lsof isn't installed to find out what holds it. Stop it yourself, or use $var=..."
    return 1
  fi
  pids=$(listening_pids "$port")
  if [[ -z "$pids" ]]; then
    echo "$name is still answering on port $port, but no process listening there could be found (it may belong to another user). Stop it yourself, or use $var=..."
    return 1
  fi
  for pid in $pids; do
    kill -0 "$pid" 2>/dev/null || continue   # exited since lsof
    if is_ours "$kind" "$pid"; then
      echo "Stopping $name (pid $pid), which has no PID file."
      pgid=$(ps -o pgid= -p "$pid" 2>/dev/null | tr -d ' ')
      # Dagster is a tree (webserver, daemon, code server): stop its whole group if the
      # group leader is ours too. Never signal our own group.
      if [[ "$kind" == dagster && -n "$pgid" && "$pgid" != "$(ps -o pgid= -p $$ | tr -d ' ')" ]] \
          && is_ours dagster "$pgid"; then
        kill -TERM -- "-$pgid" 2>/dev/null
        for _ in {1..30}; do kill -0 -- "-$pgid" 2>/dev/null || break; sleep 0.5; done
        kill -KILL -- "-$pgid" 2>/dev/null || true
      else
        kill -TERM "$pid" 2>/dev/null
        for _ in {1..30}; do kill -0 "$pid" 2>/dev/null || break; sleep 0.5; done
        kill -KILL "$pid" 2>/dev/null || true
      fi
    else
      echo "Port $port is held by $(pid_command "$pid") (pid $pid), which make run didn't start; stop it or use $var=..."
    fi
  done
  sleep 0.5
  if "$check"; then
    echo "$name is still answering on port $port."
    return 1
  fi
}

# Ctrl-C of `make run` ends here: it stops what run started, by PID file.
stop_all() {
  echo ""
  echo "Stopping..."
  stop_api
  stop_dagster
  stop_clickhouse
  echo "Stopped."
}

# FRESH=1: replace the data with a newly generated history (scripts/fresh.py wipes the
# derived data; installed tools stay). Same steps as make lake, so make lake and make run agree.
# Dagster starts afterwards, so its sensor's first tick finds raw already loaded.
fresh_data() {
  local step=0 total=2
  [[ "$CLICKHOUSE" == "1" ]] && total=4
  progress() { step=$((step + 1)); printf "[%d/%d] %s\n" "$step" "$total" "$1"; }
  progress "Deleting the old data (landing files, lake, catalog, Dagster history)"
  "$UV" run --frozen python scripts/fresh.py wipe || return 1
  if [[ "$CLICKHOUSE" == "1" ]]; then
    progress "Starting ClickHouse and dropping its database"
    start_clickhouse
    clickhouse_up || { echo "ClickHouse didn't start."; show_log "$LOGS/clickhouse.log"; return 1; }
    "$UV" run --frozen python scripts/fresh.py drop-clickhouse || return 1
  fi
  progress "Generating the history, loading raw and building every layer (a few minutes)"
  make --no-print-directory lake-build EXPERIMENTS= > "$LOGS/fresh.log" 2>&1 \
    || { echo "Building the data failed:"; show_log "$LOGS/fresh.log" 15; return 1; }
  # Dagster didn't run the build, so its history is empty: record what exists, or the
  # automation would treat every asset as missing and never rebuild a changed day.
  "$UV" run --frozen python scripts/fresh.py record-build >> "$LOGS/fresh.log" 2>&1 \
    || { echo "Recording the build in Dagster failed:"; show_log "$LOGS/fresh.log" 15; return 1; }
  if [[ "$CLICKHOUSE" == "1" ]]; then
    progress "Copying the data into ClickHouse"
    "$UV" run --frozen python packages/orchestration/clickhouse_sink.py load-all > "$LOGS/clickhouse-load.log" 2>&1 \
      && "$UV" run --frozen python scripts/fresh.py record-build --clickhouse >> "$LOGS/clickhouse-load.log" 2>&1 \
      || { echo "The ClickHouse copy failed:"; show_log "$LOGS/clickhouse-load.log" 8; return 1; }
  fi
}

data_line() {
  local line
  if line=$("$UV" run --frozen python scripts/fresh.py summary 2>"$LOGS/data.log"); then
    ok "Data" "$line"
  else
    skip "Data" "no generated data in data/landing; make run FRESH=1 builds it"
  fi
}

cmd_run() {
  mkdir -p "$LOGS" "$DAGSTER_HOME"
  if [[ "$FRESH" == "1" ]]; then
    # Refuse before the traps below exist: stopping the services that are running is not ours to do here.
    if "$ROOT/scripts/services.sh" running; then
      echo "Services are running. Stop them first (make stop), or use FRESH=0."
      exit 1
    fi
  fi
  trap 'trap - EXIT INT TERM; stop_all; exit 0' INT TERM
  trap 'trap - EXIT INT TERM; stop_all' EXIT
  if [[ "$FRESH" == "1" ]]; then fresh_data || exit 1; fi

  start_clickhouse
  start_dagster
  start_api
  summary
  data_line

  if [[ $FAILED -ne 0 ]]; then
    printf "\n%sSomething failed to start; see above. Stopping the rest.%s\n" "$RED" "$RESET"
    exit 1
  fi

  printf "\n  Logs: make logs        Stop: Ctrl-C\n"
  local pid api
  pid=$(dagster_pid)
  api=$(api_pid)
  while kill -0 "$pid" 2>/dev/null && kill -0 "$api" 2>/dev/null; do sleep 1; done
  if kill -0 "$pid" 2>/dev/null; then
    printf "\n%sThe Metrics API exited unexpectedly.%s\n" "$RED" "$RESET"
    show_log "$LOGS/api.log"
  else
    printf "\n%sDagster exited unexpectedly.%s\n" "$RED" "$RESET"
    show_log "$LOGS/dagster.log"
  fi
  exit 1
}

cmd_status() {
  mkdir -p "$LOGS"
  summary
  [[ $FAILED -eq 0 ]]
}

# `make stop`: stop by PID file, then anything of ours still answering on a service port.
cmd_stop() {
  mkdir -p "$LOGS"
  echo ""
  echo "Stopping..."
  stop_api
  stop_dagster
  local left=0
  # CLICKHOUSE=0: leave ClickHouse alone; a worktree shares the main checkout's.
  stop_clickhouse
  if [[ "$CLICKHOUSE" == "1" ]]; then
    stop_stray "ClickHouse" "$CLICKHOUSE_HTTP_PORT" CLICKHOUSE_HTTP_PORT clickhouse clickhouse_up || left=1
  fi
  stop_stray "Dagster" "$DAGSTER_PORT" DAGSTER_PORT dagster dagster_up || left=1
  stop_stray "Metrics API" "$API_PORT" API_PORT api api_up || left=1
  if [[ $left -ne 0 ]]; then
    echo "Not everything is stopped; see above."
    return 1
  fi
  echo "Stopped."
}

cmd_installed() {
  mkdir -p "$LOGS"
  heading "Installed"
  if "$UV" --version >/dev/null 2>&1; then ok "uv" "$("$UV" --version)"; else fail "uv" "not found"; fi

  local packages
  if packages=$("$UV" pip list --format freeze --python "$ROOT/.venv/bin/python" 2>/dev/null | wc -l | tr -d ' ') \
      && [[ $packages -gt 0 ]]; then
    ok "Python" "$("$ROOT/.venv/bin/python" --version 2>&1), $packages packages in .venv"
  else
    fail "Python" ".venv is missing or empty; run: make install-python"
  fi

  duckdb_line

  if [[ "$CLICKHOUSE" != "1" ]]; then
    skip "ClickHouse" "skipped (CLICKHOUSE=0)"
  elif [[ -f "$CLICKHOUSE_DIR/.initialised" ]] && "$CLICKHOUSECTL" --version >/dev/null 2>&1; then
    ok "ClickHouse" "installed in data/clickhouse"
  else
    fail "ClickHouse" "not installed; run: make install-clickhouse"
  fi

  if "$ROOT/.venv/bin/dagster" --version >/dev/null 2>&1; then
    ok "Dagster" "$("$ROOT/.venv/bin/dagster" --version 2>&1 | head -1), telemetry off"
  else
    fail "Dagster" "not installed; run: make install-python"
  fi

  if [[ $FAILED -eq 0 ]]; then
    printf "\n  Start everything with: make run\n"
  else
    printf "\n%sSome parts failed to install; see above.%s\n" "$RED" "$RESET"
  fi
  [[ $FAILED -eq 0 ]]
}

case "${1:-}" in
  run) cmd_run ;;
  status) cmd_status ;;
  stop) cmd_stop ;;
  installed) cmd_installed ;;
  running) running_services ;;
  writers-running) writers_running ;;
  *) echo "usage: $0 run|status|stop|installed|running|writers-running" >&2; exit 2 ;;
esac
