# metrics-platform

A platform to register metrics and expose an API for them. It runs fully on your laptop: a synthetic SaaS data generator, a DuckLake lake on DuckDB, dbt models orchestrated by Dagster, MetricFlow metric definitions, a Metrics API, and an MCP server so Claude can answer questions like "what is my daily NR revenue?".

See [docs/DESIGN.md](docs/DESIGN.md) for the architecture and [docs/ROADMAP.md](docs/ROADMAP.md) for the build plan.

## Prerequisites

These steps are for macOS. You only need to do them once.

### 1. System tools

These aren't Python packages, so they install machine-wide, outside the project's venv.

**Apple command-line tools** (provides `git` and `make`):

```bash
xcode-select --install          # skip if already installed
git --version && make --version
```

**uv** (manages Python and the project venv; you don't need to install Python yourself):

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh   # or: brew install uv
uv --version
```

**GitHub CLI** (optional, for reviewing and merging PRs from the terminal):

```bash
brew install gh && gh auth login
```

### 2. Python environment

Everything Python runs inside the project's venv at `.venv`. From the repo root:

```bash
uv sync --frozen
```

This installs Python 3.12 if needed (from `.python-version`) and the exact package versions in `uv.lock` into `.venv`. Nothing goes into your system Python.

You can then run tools either with `uv run`, which uses the venv without activating it:

```bash
uv run dbt --version
```

or by activating the venv the usual way:

```bash
source .venv/bin/activate
dbt --version
deactivate
```

### 3. Check the installed versions

```bash
uv run python -c "import duckdb; print(duckdb.__version__)"   # 1.5.6
uv run dbt --version                                        # core 1.12.8, duckdb 1.11.1
uv run mf --version
uv run dagster --version                                    # 1.13.32
```

### 4. DuckDB extensions

DuckLake and its SQLite catalog are DuckDB extensions. Download them once; everything runs offline after that:

```bash
uv run python -c "import duckdb; duckdb.sql('INSTALL ducklake; INSTALL sqlite;')"
```

The extensions are stored in `~/.duckdb/extensions/`, not in the venv. DuckDB keeps a separate folder per DuckDB version, so this doesn't clash with any other DuckDB install.

### 5. Smoke-test DuckLake

This creates a partitioned DuckLake table with a SQLite catalog in a temporary folder and reads it back:

```bash
uv run python - <<'PY'
import duckdb, os, tempfile
os.chdir(tempfile.mkdtemp())
c = duckdb.connect()
c.sql("ATTACH 'ducklake:sqlite:catalog.sqlite' AS lake (DATA_PATH 'lake/')")
c.sql("CREATE TABLE lake.t (event_date DATE, v INT)")
c.sql("ALTER TABLE lake.t SET PARTITIONED BY (event_date)")
c.sql("INSERT INTO lake.t VALUES ('2026-12-01', 1), ('2026-12-02', 2)")
print(c.sql("SELECT * FROM lake.t").fetchall())
print("files in", os.getcwd())
PY
```

It should print two rows. The `lake/` folder it names should contain one Parquet folder per date.

### 6. ClickHouse (optional)

Only needed for the ClickHouse analysis copy of the aggregated tables. Skip this until you need it.

```bash
curl -fsSL https://clickhouse.com/cli | sh
echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.zshrc && source ~/.zshrc
clickhousectl local use latest
```

Check that the server starts:

```bash
mkdir -p ~/clickhouse-test && cd ~/clickhouse-test
clickhousectl local init
clickhousectl local clickhouse start
clickhousectl local client -q "SELECT version()"
clickhousectl local clickhouse stop
```

Once the Makefile lands, `make setup` will replace steps 2 and 4, and `make clickhouse` will run ClickHouse from the repo's `data/clickhouse/` folder.
