# Fondinsyn

**An independent explorer for historical Swedish fund holdings published by Finansinspektionen (FI), built around auditable quarterly ingestion, `dbt` transformations, and a FastAPI + PostgreSQL + HTMX interface.**

Fondinsyn (stored locally in the `index-funds-etl` project directory) ingests FI's quarterly ZIP/XML fund-holdings disclosures into PostgreSQL, models quarter-over-quarter analytics marts in `analytics_dbt`, and serves server-rendered pages for inspecting and comparing historical quarter-end snapshots.

## Architecture

```text
FI quarterly ZIP/XML ──▶ Python ETL ──▶ PostgreSQL (raw / control)
                                              │
                                       dbt (analytics_dbt)
                                        │               │
                                        ▼               ▼
                          FastAPI / HTMX UI      Superset (optional)
```

- **Application:** Python, FastAPI, Jinja2, HTMX (`/`, `/datastatus`, `/compare`, `/api/*`)
- **Data & Analytics:** PostgreSQL 15+, `dbt` (`analytics_dbt` materialized view/table `mv_holdings_by_quarter` and `v_fondinsyn_*` views)
- **Orchestration & BI:** Docker Compose, optional Apache Airflow DAG (`fondinsyn_pipeline`), optional Apache Superset provisioning (`ENABLE_SUPERSET_SYNC`, off by default)
- **Cloud Infrastructure (In Progress):** Terraform provisioning targeting an Oracle Cloud Infrastructure (OCI) `VM.Standard.A1.Flex` instance in `eu-stockholm-1` (awaiting host capacity via retry loop; separate Azure dev Terraform files in `terraform/` remain unapplied)

## Data and Capabilities

- **Auditable Quarterly Ingestion:** Parses FI quarterly ZIP/XML archives into PostgreSQL (`raw.holdings`, insert-only `raw.holding_lines`, and `control.ingested_files`) idempotently by quarter, fund, and instrument. Records missing an ISIN are excluded pre-upsert; FI's source files are never modified.
- **`dbt` Analytics Layer (`analytics_dbt`):** Stages stored lines in `stg_holdings`—aggregating `portfolio_weight` and non-null `market_value_sek` per `(fund_id, asset_id, quarter_end)`—and builds `mv_holdings_by_quarter` plus `v_fondinsyn_*` views with unit and data tests.
- **Reconciled Known Gaps:** Registers every fund named in the archive by normalized name + source in the same transaction before loading holdings. On 2026Q1/Q2 files, loaded + skipped values reconcile against FI's reported total with **0.00 SEK** difference (~1.20% Q1 / 1.15% Q2 excluded due to lines missing an ISIN).
- **Searchable Quarter-over-Quarter Comparison (`/compare`):** Compares two reported quarter-end snapshots by market value change (SEK) and portfolio weight change (percentage points) using `Ny position`, `Ökad position`, `Minskad position`, `Avslutad position`, and `Oförändrad position` statuses—reflecting snapshot differences rather than executed trades. Supports fund-name search (`Sök fond`) across the comparison set before pagination (`Föregående` / `Nästa`, 100 items per page) so users can jump straight to a fund without paging through thousands of unrelated rows.
- **Provenance & Unrecorded Timestamps (`/datastatus`):** Surfaces ingestion states, FI source URLs, archive filenames, and filename-derived export/publication dates. Because the control schema does not record distinct download or PostgreSQL upsert timestamps, the UI explicitly labels them as `"unrecorded"` rather than backfilling estimates.
- **Explicit Live vs. Demo Fallback:** Reads live figures from `analytics_dbt` when PostgreSQL is reachable; falls back to clearly badged `DEMODATA` on `/` (and explicit error states on `/datastatus` and `/compare`) when `DATABASE_URL` is unset or unreachable.

## Routes

| Route | Purpose |
| --- | --- |
| `/` | Latest available quarterly holdings and HTMX search |
| `/datastatus` | Quarterly release and ingestion status |
| `/compare` | Searchable, paginated comparison of two historical quarters |
| `/api/search` | Search results as an HTML fragment |
| `/api/diagnostics` | Database connectivity and latest-quarter diagnostics |
| `/api/kpis` | Latest-quarter reported holdings market value and fund count |

## Local Development

Requirements: Python 3.10+, PostgreSQL 15+, and (for Docker execution) Docker.

### Docker Compose (Application + PostgreSQL)

```bash
cp .env.example .env
# Set a private POSTGRES_PASSWORD in .env before starting
docker compose up --build
```

Open <http://localhost:8000>. To build and run only the application container, use `docker build -t fondinsyn-web .` followed by `docker run --rm --env-file .env -p 8000:8000 fondinsyn-web`.

### Local Python

1. Copy `.env.example` to `.env` and set `DATABASE_URL` (and database connection settings) if connecting to PostgreSQL. `.env` is ignored by Git; never commit credentials. If `DATABASE_URL` is unset or PostgreSQL is unreachable, `/` falls back to clearly badged `DEMODATA` for local UI testing.
2. Create a virtual environment, install dependencies, and start the application:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
./Fondinsyn
```

Open <http://localhost:8000>.

### Running Tests

The Python test suite contains **29 tests** (`20` unit/route tests and `9` PostgreSQL loader integration tests that run only when `TEST_DATABASE_URL` points to a throwaway database whose name contains `test`; GitHub Actions CI is not configured yet):

```bash
# Unit and route tests (skips 9 DB integration tests)
python -m pytest -q

# Full suite including PostgreSQL integration tests
docker run -d --name fondinsyn-test-pg -e POSTGRES_USER=fondtest -e POSTGRES_PASSWORD=choose-a-password -e POSTGRES_DB=fondinsyn_test -p 55433:5432 postgres:15
TEST_DATABASE_URL=postgresql+psycopg2://fondtest:choose-a-password@localhost:55433/fondinsyn_test python -m pytest -q
```

### Running the ETL Pipeline

Set `DATABASE_URL` in your local, Git-ignored `.env` file and keep non-secret ETL settings in the local, Git-ignored `config/config.yaml`, then run:

```bash
python -m app.run_pipeline
```

For step-by-step `dbt` builds (`dbt build --project-dir dbt --profiles-dir dbt`), `venv-dbt` Python isolation, Airflow orchestration (`docker compose --profile orchestration up --build` / `./trigger.sh`), and Superset provisioning (`ENABLE_SUPERSET_SYNC`), see [`docs/operations.md`](docs/operations.md).

## Analytics, Orchestration, and Cloud

- **`dbt` (`dbt/`):** Reads declared `raw` sources (`funds`, `assets`, `holdings`, `holding_lines`) into `analytics_dbt` (`mv_holdings_by_quarter` plus `v_fondinsyn_quarter_summary`, `v_fondinsyn_latest_fund_values`, and `v_fondinsyn_latest_security_values`), backed by a unit test for market-value/QoQ delta logic and schema, relationship, and singular data tests.
- **Apache Airflow (`airflow/`):** Optional Docker Compose `orchestration` profile running `fondinsyn_pipeline` (`LocalExecutor`, Mondays 05:00, catch-up off, 2 retries 10 min apart): `init_schema` -> `pre_check` -> `fetch` -> `extract_transform` -> `load`, followed by `refresh_analytics` and `dbt_build` in parallel, then a short-circuit check on `ENABLE_SUPERSET_SYNC` (default `off`) before optional `superset_sync`. Both ETL (`SQLAlchemy < 2`) and `dbt` run in isolated virtualenvs in the image to avoid dependency conflicts. See [`docs/operations.md`](docs/operations.md) for startup commands, `./trigger.sh`, and local `venv-dbt` setup.
- **OCI Target & Terraform (`eu-stockholm-1`):** Provisioning a `VM.Standard.A1.Flex` instance in `eu-stockholm-1` via Terraform retry loop to host Fondinsyn and its ETL pipeline (currently retrying `Out of host capacity`). Separate Azure dev Terraform files in `terraform/` remain unapplied (`deploy_app` defaults to `false`).

## Live Data, Demo Fallback, and Data Model

The dashboard reads from `ANALYTICS_SCHEMA` (default `analytics_dbt`, built by `dbt`).

- **Live:** When PostgreSQL is reachable, figures come from FI quarterly files (`market_value_sek` reported by FI; `qoq_delta` as percentage change vs. the previous calendar quarter). Quarters never loaded display as `"—"`.
- **Demo:** When `DATABASE_URL` is unset or the database is unreachable, `/` displays five invented holdings clearly labeled with a `"Demodata"` banner, a `"DEMODATA"` KPI badge, and a banner row in search results. `/datastatus` and `/compare` display explicit error states instead of demo data.
- **Fund Identity & Line-Level Reconciliation:** Funds are registered in `raw.funds` before holdings load in the same transaction, keyed on normalized name + source (handling FI ISIN reuse and institute-number renames without duplicate rows). `raw.holding_lines` stores insert-only line records, and `stg_holdings` sums `portfolio_weight` and non-null `market_value_sek` per `(fund_id, asset_id, quarter_end)`. Lines missing an ISIN remain excluded (~1.20% in 2026Q1 and ~1.15% in 2026Q2), with loaded + skipped values reconciling to FI's reported totals with **0.00 SEK** difference.

For the 3-step legacy-to-`analytics_dbt` migration, `control.etl_log` skip reasons, and full 2026Q1/Q2 reconciliation notes, see [`docs/data-model.md`](docs/data-model.md).

## Repository Layout

- `app/`: FastAPI server, SQL queries, ETL pipeline (extract, load, fund registry, holding lines), and CLI tools.
- `dbt/`: `dbt` project (sources, staging/mart models, unit tests, and data quality tests for `analytics_dbt`).
- `airflow/`: Airflow image and the `fondinsyn_pipeline` DAG.
- `templates/`: Jinja2 and HTMX pages and fragments.
- `static/`: Static assets, including CSS and images.
- `docs/`: System, operational, and data-model documentation (`docs/operations.md`, `docs/data-model.md`).
- `tests/`: Automated layout, route, and PostgreSQL loader integration tests (29 total).
- `terraform/`: Terraform configuration files (separate Azure dev setup WIP/unapplied; OCI `eu-stockholm-1` `VM.Standard.A1.Flex` provisioning in progress).
- Root: Application configuration, Docker files, dependencies, `./Fondinsyn`, `./trigger.sh`, and this README.

## Compliance and Data Source

Data source: Finansinspektionen (FI) open data (`FFFS 2013:9` and `Lag (2013:561)` included as regulatory context only).

## Documentation

- [Operations, Orchestration, and Analytics Runbook](docs/operations.md): ETL execution, exit codes, `dbt` migration and `venv-dbt` setup, Airflow orchestration (`fondinsyn_pipeline`), and PostgreSQL integration tests.
- [Data Model, Line Aggregation, and Reconciliation](docs/data-model.md): Schema conventions, repeated FI holding lines, `stg_holdings` aggregation rules, 2026Q1/Q2 reconciliation metrics, and provenance/fallback semantics.

## Viktig information

Datakälla: Finansinspektionen (FI). Uppgifterna hämtas från FI:s offentligt tillgängliga data.
Källa och hämtningsdatum anges för respektive datamängd.

Fondinsyn är ett oberoende projekt och är inte affilierat med, godkänt av eller utgivet av Finansinspektionen.
Finansinspektionen ansvarar inte för innehåll, beräkningar, tolkningar eller beslut baserade på denna tjänst.

Informationen avser kvartalsvisa innehav och kan vara ofullständig, fördröjd eller innehålla fel.
Tjänsten är endast avsedd för informations- och analysändamål och utgör inte investeringsrådgivning, finansiell rådgivning eller ett rekommendationsunderlag.