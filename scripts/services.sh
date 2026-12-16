#!/usr/bin/env bash
# Start, stop and check the local services, ending with a ✓ / ✗ summary.
#
#   scripts/services.sh run       (FRESH=1: wipe and rebuild the data first) start ClickHouse, Dagster and the Metrics API, print the summary, wait for Ctrl-C
#   scripts/services.sh status    print the summary for whatever is running now
#   scripts/services.sh stop      stop everything started by `run`
#   scripts/services.sh installed print the summary of what `make install` installed
#   scripts/services.sh running   exit 0 if any service is running (used by make reset)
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
  [[ -f "$CLICKHOUSE_DIR/.initialised" ]] || return 0
  (cd "$CLICKHOUSE_DIR" && "$CLICKHOUSECTL" local clickhouse stop) >> "$LOGS/clickhouse.log" 2>&1 || true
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
  if kill -0 "$pid" 2>/dev/null; then
    # Signal the whole process group (negative pid), then wait up to 15 seconds.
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
  make --no-print-directory lake-build > "$LOGS/fresh.log" 2>&1 \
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

cmd_stop() {
  mkdir -p "$LOGS"
  stop_all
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
  running) clickhouse_up || dagster_up || api_up ;;
  writers-running) dagster_up || api_up ;;
  *) echo "usage: $0 run|status|stop|installed|running|writers-running" >&2; exit 2 ;;
esac
