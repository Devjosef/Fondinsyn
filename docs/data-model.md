# Data Model, Line Aggregation, and Reconciliation

Reference for how Finansinspektionen (FI) quarterly holding lines are stored, aggregated, reconciled, and served across `raw`, `control`, and `analytics_dbt` (`ANALYTICS_SCHEMA`, default `analytics_dbt`).

## Schemas and Core Tables

- **`raw.funds`:** Registers every fund appearing in an FI archive in the same transaction before holdings load, keyed on normalized name + source so FI ISIN reuse and institute-number renames do not create duplicate rows.
- **`raw.assets`:** Stores instrument metadata keyed by ISIN.
- **`raw.holdings`:** Stores holdings at the `(fund, instrument, quarter)` level.
- **`raw.holding_lines`:** Stores every raw FI holding line in an insert-only table protected by a trigger that rejects `UPDATE` and `DELETE`. A line is identified by `(fund, quarter, line number in the FI file)`. Reloading an unchanged file inserts nothing; if FI revises a file so a stored line would differ, the stored line is kept, the difference is counted as `lines_conflicting`, and reconciliation fails so revisions are never silently absorbed or double-counted.
- **`control.ingested_files` & `control.etl_log`:** Track archive ingestion states, source URLs, archive filenames, filename-derived export/publication dates, row counts, and skip/load metrics.

## FI Instrument Lines and Aggregation Rule

An FI holdings file can report the same instrument more than once for a single fund and quarter. You can reproduce the empirical checks from raw XML files (`data/raw/**/*.xml`) with:

```bash
python -m app.tools.verify_fi_lines
```

**Rule:** A fund's position in an instrument is the sum of all lines FI reports for that fund, instrument (ISIN), and quarter. Both market value (SEK) and share of net assets are additive across those lines.

### Why Lines Repeat in FI Data

- **Partitioned positions:** FI's reporting instructions (Innehavsrapportering, "Utlånade positioner") specify splitting a position across lines when part of it is lent out (for example, 900 + 100 out of 1,000 shares). Repeated lines represent parts of one position rather than duplicates.
- **Valuation & weights:** Marknadsvärde is reported in SEK per line (antal × kurs × valutakurs, or nominellt belopp × kurs / 100 × valutakurs), and AndelFondförmögenhet (Andel_av_fondförmögenhet_instrument) is the instrument's percentage share of fund net assets (Fondförmögenhet).
- **ISIN requirement:** Where no ISIN applies, the FI schema uses ISINKodSaknas instead, leaving no ISIN identity to aggregate on.
- **Lent flag & revisions:** Optional Värdepapperslån flags do not appear in FI's published XML, and FI publishes only the latest revision for a fund (Om uppgifterna om en fond revideras visas enbart den senaste versionen).

## Staging & Mart Layer (`analytics_dbt`)

`stg_holdings` stages stored holding lines by aggregating `portfolio_weight` and non-null `market_value_sek` per `(fund_id, asset_id, quarter_end)`, feeding `mv_holdings_by_quarter` and the `v_fondinsyn_*` views in `analytics_dbt`.

| Column / Metric | Rule |
| --- | --- |
| `market_value_sek` | Sum of line market values (SEK); `NULL` only when no line has a market value |
| `portfolio_weight` | Sum of reported line weights (MV / Fondförmögenhet × 100) |
| `weight_from_market_value` | Cross-check computed as ΣMV / Fondförmögenhet × 100 (when net assets and market values are present) |
| `line_count` | Number of holding lines in the group |

Weights are validated against `weight_from_market_value` within a tolerance of `0.05 + 0.005 × (line_count − 1)` percentage points.

### What Is Not Aggregated

- **Lines missing an ISIN (`missing_isin`):** Excluded before upsert into holdings/aggregates because they lack an ISIN key (predominantly currency forwards and index futures, plus a smaller count of unkeyed security lines).
- **Derivative valuation quirks:** Some derivative lines do not follow antal × kurs × valutakurs and use their reported market value and weight directly.
- **Funds with no holdings:** FI fund files containing no instrument lines produce no holding rows.

## Reconciliation and 2026Q1 / 2026Q2 Evidence

For every quarter in an ingested file, reconciliation checks that reported values balance after loading:

```text
FI reported total = loaded lines + skipped lines
```

Every skipped line is accounted for under a single reason (`missing_isin`, `invalid_weight`, `invalid_quarter_end`, `blank_fund_name`, `unknown_asset`). Both market value and line counts are checked per quarter, and the LOAD phase fails if a quarter does not balance or if `lines_conflicting > 0`.

Across the 2026Q1 and 2026Q2 files (1,437 fund files, 238,968 lines, and 17,223,468,761,785 SEK in instrument market value):

- **0.00 SEK reconciliation gap:** Loaded plus skipped values match FI's reported total with 0.00 SEK difference, with ~1.20% (2026Q1) and ~1.15% (2026Q2) excluded due to lines missing an ISIN (9,663 lines / 71,929,430,996 SEK across the dataset).
- **Net-asset balance (Fondförmögenhet):** Across the 303 fund-quarters with repeated lines, summing all lines keeps net assets within 1 SEK for 192 fund-quarters (and within 0.2% of unexplained variance overall, ~304,959,015 SEK), whereas dropping repeated lines leaves ~130,217,526,655 SEK unexplained.
- **Mixed listings & currencies:** Different listings of the same instrument in SEK and foreign currencies (such as AstraZeneca across SEK and GBP listings) sum cleanly in SEK (`market_value_sek`) and weight (`portfolio_weight`), which is why raw price or quantity is not averaged or summed across mixed lines.

## Serving, Provenance, and Fallback Semantics

- **Live quarters:** When PostgreSQL and `ANALYTICS_SCHEMA` (`analytics_dbt`) are available, `/` and `/compare` render live FI market values (`market_value_sek`) and quarter-over-quarter percentage changes (`qoq_delta`) vs. the prior calendar quarter; quarters never loaded show "—".
- **Provenance & timestamps (`/datastatus`):** Shows ingestion states, FI source URLs, archive filenames, and filename-derived publication/export dates. Because distinct download and PostgreSQL upsert timestamps are not stored in the `control` schema, those fields explicitly display "unrecorded".
- **Fallback behavior:** When `DATABASE_URL` is unset or PostgreSQL is unreachable, `/` falls back to clearly badged DEMODATA (5 sample holdings, banner, KPI badge, and search banner row), while `/datastatus` and `/compare` display explicit error states.