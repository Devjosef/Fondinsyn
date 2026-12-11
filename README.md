# Fondinsyn

**A Swedish-language historical quarterly fund-holdings explorer built on public data from Finansinspektionen (FI).**

Fondinsyn presents reported fund holdings as historical quarter-end snapshots for informational and analysis purposes.

## Architecture

- **Application:** Python, FastAPI, Jinja2, HTMX
- **Data store:** PostgreSQL
- **Deployment:** Docker
- **ETL:** FI quarterly XML archives are fetched, parsed, transformed, and loaded to PostgreSQL. Analytics views and materialized views are refreshed after the load.

```text
FI quarterly XML -> ETL -> PostgreSQL -> FastAPI / HTMX Fondinsyn
                                  \-> optional Superset analytics
```

Superset is an optional, analyst-specific layer. The Fondinsyn application remains the primary interface, and ETL synchronization provisions its quarterly dashboard from the refreshed analytics views.

## Data and capabilities

- Automated parsing and ingestion of Finansinspektionen quarterly XML data.
- `/datastatus` lists available quarters, ingestion states, FI source URLs, source filenames, and available publication metadata.
- `/compare` compares two reported quarter-end snapshots, including QoQ market-value and portfolio-weight changes and the labels Ny position, Ökad position, Minskad position, and Avslutad position.
- Holdings search results include FI source URL and filename, plus a publication date derived from the archive filename when present.
- The current control schema does not record distinct download timestamps or PostgreSQL upsert timestamps. The UI explicitly labels these as unrecorded rather than presenting fetch completion as an upsert time.
- Holdings are ingested idempotently using quarter, fund, and instrument identifiers. Records missing an ISIN are excluded by the current loader; FI's source files are never modified.

## Routes

| Route | Purpose |
| --- | --- |
| `/` | Latest available quarterly holdings and HTMX search |
| `/datastatus` | Quarterly release and ingestion status |
| `/compare` | Side-by-side comparison of two historical quarters |
| `/api/search` | Search results as an HTML fragment |
| `/api/diagnostics` | Database connectivity and latest-quarter diagnostics |
| `/api/kpis` | Latest-quarter reported holdings market value and fund count |

## Local development

Requirements: Python 3.10+, PostgreSQL 15+, and (for Docker execution) Docker.

1. Create a local `.env` file containing a `DATABASE_URL` (and database connection settings) for your PostgreSQL instance. `.env` is ignored by Git; do not commit credentials.
2. Create a virtual environment, install dependencies, and start the application via `./Fondinsyn`:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
./Fondinsyn
```

Open <http://localhost:8000>. If `DATABASE_URL` is unset or PostgreSQL is unavailable, the interface falls back to mock data for local UI testing.

Run the layout and comparison checks with:

```bash
python -m pytest -q
```

To run the ETL, set `DATABASE_URL` in the local, Git-ignored `.env` file. Keep any non-secret ETL settings in the local, Git-ignored `config/config.yaml`, then run:

```bash
python -m app.run_pipeline
```

To start the application and PostgreSQL together in Docker:

```bash
cp .env.example .env
# Set a private POSTGRES_PASSWORD in .env before starting
docker compose up --build
```

Open <http://localhost:8000>. To run only the application image, use `docker build -t fondinsyn-web .` followed by `docker run --rm --env-file .env -p 8000:8000 fondinsyn-web`.

## Azure and cloud (work in progress)

Most of the cloud setup is uncommitted and under active development.

The development Azure infrastructure configuration and its setup instructions are in `terraform/`. It is separate from the existing live deployment and is not deployed automatically.

## Analytics with dbt and orchestration with Airflow

**dbt** (`dbt/`) builds the analytics layer from the raw tables into the `analytics_dbt` schema: `mv_holdings_by_quarter` and three `v_fondinsyn_*` views. `dbt build` runs the models, a unit test for the market-value and QoQ logic, and data tests.

**Airflow** (`airflow/`) runs the DAG `fondinsyn_pipeline`: `init_schema` -> `pre_check` -> `fetch` -> `extract_transform` -> `load` -> (`refresh_analytics` -> optional `superset_sync`) and `dbt_build`. It is paused until you enable it and is scheduled weekly (Mondays 05:00 UTC); each step is idempotent.

Airflow is optional and not started by default. Add the Airflow values from `.env.example` to your `.env` (generate each secret as described there), then:

```bash
docker compose --profile orchestration up --build
```

Keep `airflow-apiserver` running whenever `airflow-scheduler` executes tasks under `LocalExecutor`, as task subprocesses communicate with the Task Execution API at `http://airflow-apiserver:8080/execution/`. To start orchestration services and trigger a run on demand (for example, if your machine was off or asleep at `05:00 UTC`), you can also use `./trigger.sh` in the repository root.

The UI is at <http://localhost:8080>, bound to localhost only. Airflow generates the admin password on first start: `docker compose exec airflow-apiserver cat /opt/airflow/simple_auth_manager_passwords.json.generated`.

The Superset sync step is skipped unless `ENABLE_SUPERSET_SYNC=true`, and it also requires Docker socket access that these containers do not have by default.

To run dbt directly, set `DBT_HOST`, `DBT_USER`, `DBT_PASSWORD`, and `DBT_DBNAME` (and optionally `DBT_PORT`, `DBT_SCHEMA`, and `DBT_SSLMODE`), install `dbt/requirements.txt`, and run:

```bash
dbt build --project-dir dbt --profiles-dir dbt
```

## Virtual environments and Python versions (dbt)

Keep `dbt` in its own dedicated virtual environment (such as `venv-dbt`) rather than mixing it with your main application environment if your system Python version or `dbt-core` / `dbt-postgres` dependency constraints differ.

- **Why a separate `dbt` environment helps:** `dbt-core` and adapter packages (`dbt-postgres`) sometimes lag behind the newest minor Python release (for example, running `dbt` under Python 3.13 while using a newer Python such as 3.15 elsewhere, or vice versa). Isolating `dbt` in `venv-dbt` prevents dependency conflicts with `requirements.txt` and avoids reinstalling `dbt` packages when recreating your app `.venv`.
- **Keep virtual environments out of Git:** Virtual environments (`venv/`, `.venv/`, `venv-dbt/`) are ignored in `.gitignore` and should never be committed.

Example setup using a dedicated `venv-dbt` environment:

```bash
# Create and activate a dedicated dbt environment (e.g., with Python 3.13 if required by dbt packages)
python3.13 -m venv venv-dbt
source venv-dbt/bin/activate
python -m pip install --upgrade pip
python -m pip install -r dbt/requirements.txt

# Run dbt commands
dbt build --project-dir dbt --profiles-dir dbt

# Deactivate when returning to the main app environment
deactivate
source .venv/bin/activate
./Fondinsyn
```

If `python3.13` is installed alongside another Python version on macOS or Linux, check available interpreters with `which -a python3 python3.13 python3.15` before creating `venv-dbt`.

## Live data and demo data

The dashboard reads from the `ANALYTICS_SCHEMA` schema (default `analytics_dbt`, built by dbt).

- **Live:** When the database is reachable and the query succeeds, every figure comes from the FI quarterly files. `market_value_sek` is the value reported by FI. `qoq_delta` is the percentage change in market value versus the previous calendar quarter. Anything that was never loaded is shown as "—".
- **Demo:** If `DATABASE_URL` is unset, the database is unreachable, or a query fails, the home page shows five invented example holdings. This is always labelled on screen: a "Demodata" banner, a "DEMODATA" tag on the KPI card, and a banner row in the search results, with the reason. `/datastatus` and `/compare` show an error message instead of demo data.

Existing databases need three steps, in order, before the app shows real market values:

1. Ensure the schema is up to date: `python -m app.etl_cli init_schema` (idempotent; the Airflow DAG also runs this).
2. Backfill values from the FI CSV: `python -m app.etl_cli load`. Only quarters present in the CSV get values; older quarters stay "—" until their FI archives are re-ingested.
3. Build the analytics layer: `dbt build --project-dir dbt --profiles-dir dbt`.

Until step 3 has run, the app reports demo data because `analytics_dbt` does not exist. To keep reading the older analytics schema, set `ANALYTICS_SCHEMA=analytics`, noting that its `market_value_sek` is a placeholder (weight * 1,000,000) and its `qoq_delta` is always 0.

**Fund registration.** Before holdings are loaded, every fund named in the FI file is registered in `raw.funds` in the same transaction, so no holdings are skipped for belonging to a new fund. A fund is identified by its normalized name (case, spacing, and Unicode form ignored) plus source, which is what `raw.funds` enforces and what holdings and quarter comparisons use. Existing funds are matched, never duplicated or renamed. Only blank metadata is filled in (never overwritten or blanked): `fi_fund_id` (FI `Fond_institutnummer`, present in CSVs produced by the current extractor) and `fund_isin`. `created_at` is never changed, and `updated_at` changes only when a value is actually filled in. Funds that predate these columns keep NULL timestamps (meaning unknown). Reloading a file is a no-op.

FI's own identifiers are not used as the key on purpose: in the 2026 data, one ISIN is shared by two distinct funds, six funds change ISIN between quarters, and 11 funds keep their institute number through a rename. Such renamed funds stay separate rows (reported as `funds_renamed_observed`), as before. Merging them would require a one-off migration of existing databases.

What the loader reports (logged, written to `control.etl_log`, and returned as pipeline metrics): funds created, updated, and unchanged; holdings inserted, market values backfilled, and unchanged; and every skipped line with its reason and market value in SEK:

| Reason | Meaning |
| --- | --- |
| `missing_isin` | The instrument line has no ISIN |
| `additional_instrument_line` | A further line for an instrument already loaded for that fund and quarter. Only one row is kept per fund, instrument, and quarter |
| `invalid_weight`, `invalid_quarter_end`, `blank_fund_name`, `unknown_asset` | Unusable value in the line, or an ISIN missing from `raw.assets` |

**Known gaps.** Loaded market value is therefore below FI's reported total by the skipped lines: on the 2026Q1/Q2 files that is about 1.2% (Q1: 32.8 bn SEK without ISIN and 63.4 bn in additional lines; Q2: 39.1 bn and 66.9 bn). Most "additional" lines are genuinely different positions rather than duplicates, so summing them per instrument would close most of that gap; this has not been changed. 85 FI fund files contain no holding lines, so they never reach the CSV and are not registered. Superset still reads the older analytics schema and still shows its placeholder values.

Loader tests that need PostgreSQL run only when `TEST_DATABASE_URL` points at a throwaway database whose name contains `test` (the tests wipe its `raw` and `control` schemas):

```bash
docker run -d --name fondinsyn-test-pg -e POSTGRES_USER=fondtest -e POSTGRES_PASSWORD=choose-a-password -e POSTGRES_DB=fondinsyn_test -p 55433:5432 postgres:15
TEST_DATABASE_URL=postgresql+psycopg2://fondtest:choose-a-password@localhost:55433/fondinsyn_test python -m pytest -q
```

## Repository layout

- `app/`: FastAPI server, database models and SQL, ETL pipeline, and operational tools.
- `templates/`: Jinja2/HTMX pages and fragments.
- `static/`: Static assets, including images.
- `terraform/`: Azure development infrastructure as code.
- `dbt/`: dbt project (models and data tests) for the analytics layer.
- `airflow/`: Airflow image and the `fondinsyn_pipeline` DAG.
- `docs/`: Product, system, and pipeline documentation.
- `tests/`: Automated layout and application checks.
- Root: application configuration, Docker files, dependencies, and this README.

## Compliance and data source

Data source: Finansinspektionen open data.

### Viktig information

Datakälla: Finansinspektionen (FI). Uppgifterna hämtas från FI:s offentligt tillgängliga data.
Källa och hämtningsdatum anges för respektive datamängd.

Fondinsyn är ett oberoende projekt och är inte affilierat med, godkänt av eller utgivet av Finansinspektionen.
Finansinspektionen ansvarar inte för innehåll, beräkningar, tolkningar eller beslut baserade på denna tjänst.

Informationen avser kvartalsvisa innehav och kan vara ofullständig, fördröjd eller innehålla fel.
Tjänsten är endast avsedd för informations- och analysändamål och utgör inte investeringsrådgivning, finansiell rådgivning eller ett rekommendationsunderlag.