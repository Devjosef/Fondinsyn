# Operations, Orchestration, and Analytics Runbook

Operational reference for running the Fondinsyn ETL pipeline, building the `dbt` analytics layer (`analytics_dbt`), orchestrating scheduled runs with Apache Airflow, and running PostgreSQL integration tests.

## ETL Pipeline & Loaders

The pipeline processes Finansinspektionen (FI) quarterly fund-holdings archives into PostgreSQL (`raw` and `control` schemas) and records run state and metrics in `control.ingested_files` and `control.etl_log`.

### Processing Steps

1. **Gap & State Check:** Query `control.ingested_files` to identify missing or pending quarters and mark active runs `IN_PROGRESS`[cite: 2].
2. **Fetch & Extract:** Download quarterly ZIP archives with retries and parse raw XML holding lines.
3. **Validate, Register & Stage:** Register funds in `raw.funds` within the transaction, check ISINs and required fields, record skip reasons and row counts, and stage valid records[cite: 2, 4].
4. **Transactional Load:** Load holdings idempotently and record insert-only line history in `raw.holding_lines` using savepoints so batch errors can be isolated without corrupting unrelated data[cite: 2, 4].
5. **Analytics & Optional Sync:** Refresh analytics views / run `dbt build` into `analytics_dbt`. Optional Superset synchronization (`superset_sync`) is skipped unless `ENABLE_SUPERSET_SYNC=true` and Docker socket access is available.

### Loader Strategies by Scale

Different loaders match ingestion strategy to data volume:

- **Allocations / fund metadata:** SQLAlchemy bulk operations for moderate row counts (~60k records)[cite: 3].
- **Assets & ISINs:** Row-by-row validation and mapping (~20k records)[cite: 3].
- **Portfolio holdings (`raw.holdings` / `raw.holding_lines`):** High-throughput bulk loading with in-memory lookups for large quarterly volumes (1.35M+ records).

### Exit Codes & Failure Handling

- **Exit Code `0` (Success):** Completed quarters are marked `COMPLETED`, metrics are written to `control.etl_log`, and analytics refresh runs[cite: 2].
- **Exit Code `1` (Warning / Partial Failure):** A single quarter or network fetch fails; error details and tracebacks are recorded under `FAILED` in `control.ingested_files` while remaining quarters continue[cite: 2].
- **Exit Code `2` (Fatal Error):** Database connectivity or state-store initialization fails; the run stops immediately before network downloads or transforms[cite: 2].

### Running the Pipeline

```bash
# Run the ETL pipeline
python -m app.run_pipeline


# Check exit status
echo $?
```

## Analytics Layer (`dbt`) & Migration Steps

`dbt` (`dbt/`) builds the `analytics_dbt` schema (`ANALYTICS_SCHEMA`, default `analytics_dbt`) from `raw` sources (`funds`, `assets`, `holdings`, `holding_lines`), producing `mv_holdings_by_quarter` and the `v_fondinsyn_*` views alongside unit and data tests.

### Three-Step Upgrade for Existing Databases

Existing databases require three idempotent steps in order before the web UI displays live FI market values:

1. **Ensure schema objects exist:**

   ```bash
   python -m app.etl_cli init_schema
   ```

   Idempotent step that creates or updates the required schemas and tables before loading.

2. **Backfill market values and holding lines from FI data:**

   ```bash
   python -m app.etl_cli load
   ```

   Only quarters present in loaded files receive values; older unloaded quarters display "—" until their FI archives are re-ingested.

3. **Build the dbt analytics models and tests:**

   ```bash
   dbt build --project-dir dbt --profiles-dir dbt
   ```

   Materializes the analytics_dbt schema (mv_holdings_by_quarter and v_fondinsyn_* views) and runs the model unit and data tests.

Until step 3 completes, the app falls back to DEMODATA because analytics_dbt is not yet present. Setting ANALYTICS_SCHEMA=analytics targets the legacy analytics schema instead, where market_value_sek uses a placeholder formula (weight * 1,000,000) and qoq_delta is 0.

### Dedicated `venv-dbt` Virtual Environment

Keep `dbt` in its own dedicated virtual environment (`venv-dbt`) rather than mixing it with your main application environment if your system Python version or `dbt-core` / `dbt-postgres` dependency constraints differ (for example, running `dbt` under Python 3.13 while using another Python version elsewhere). Virtual environments (`venv/`, `.venv/`, `venv-dbt/`) are ignored in `.gitignore` and should never be committed.

```bash
# Check installed interpreters if needed
which -a python3 python3.13 python3.15


# Create and activate venv-dbt
python3.13 -m venv venv-dbt
source venv-dbt/bin/activate
python -m pip install --upgrade pip
python -m pip install -r dbt/requirements.txt


# Build models and run tests
dbt build --project-dir dbt --profiles-dir dbt


# Return to main app environment
deactivate
source .venv/bin/activate
./Fondinsyn
```

Set DBT_HOST, DBT_USER, DBT_PASSWORD, and DBT_DBNAME (plus optional DBT_PORT, DBT_SCHEMA, and DBT_SSLMODE) before running dbt.

## Apache Airflow Orchestration

Airflow (`airflow/`) defines the `fondinsyn_pipeline` DAG in the optional Docker Compose `orchestration` profile (`LocalExecutor`, scheduled weekly on Mondays at `05:00` UTC with `catchup=False` and 2 retries 10 minutes apart). Inside the container image, ETL (`SQLAlchemy < 2`) and `dbt` run in isolated virtual environments to avoid dependency conflicts.

- **DAG flow:** `init_schema` -> `pre_check` -> `fetch` -> `extract_transform` -> `load`, followed by `refresh_analytics` and `dbt_build` in parallel, and a short-circuit gate on `ENABLE_SUPERSET_SYNC` (off by default) before `superset_sync`.
- **Start orchestration:** Add the Airflow variables from `.env.example` to `.env`, then run:

  ```bash
  docker compose --profile orchestration up --build
  ```

- **On-demand trigger:** Use `./trigger.sh` from the repository root to start orchestration services and trigger a run manually (for example, if the host was asleep at 05:00 UTC).
- **UI & credentials:** Available at `http://localhost:8080` (bound to localhost). On first boot, read the generated admin password via:

  ```bash
  docker compose exec airflow-apiserver cat /opt/airflow/simple_auth_manager_passwords.json.generated
  ```

- **Task Execution API:** Keep airflow-apiserver running while airflow-scheduler executes tasks under LocalExecutor so task workers can reach the Task Execution API at http://airflow-apiserver:8080/execution/.

## Container Checks & PostgreSQL Integration Tests

When running container health checks or diagnostics, verify daemon reachability, container state, and service health endpoints before issuing operational commands, and write logs/diagnostics to local ignored log paths (`logs/`)[cite: 6].

To run the full 29-test suite (20 unit/route tests + 9 PostgreSQL integration tests):

```bash
# Unit and route tests only
python -m pytest -q


# Full suite with a throwaway test database (name must contain "test")
docker run -d --name fondinsyn-test-pg \
  -e POSTGRES_USER=fondtest \
  -e POSTGRES_PASSWORD=choose-a-password \
  -e POSTGRES_DB=fondinsyn_test \
  -p 55433:5432 postgres:15


TEST_DATABASE_URL=postgresql+psycopg2://fondtest:choose-a-password@localhost:55433/fondinsyn_test \
  python -m pytest -q
```