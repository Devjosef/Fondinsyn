import copy
import io
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Tuple

import pandas as pd
import psycopg2
import yaml
from sqlalchemy.exc import OperationalError, ProgrammingError
from tenacity import retry, stop_after_attempt, wait_exponential, retry_if_exception_type

from app.etl_scripts.fund_registry import _clean_identifier, fund_key, register_funds
from app.etl_scripts.holding_lines import (
    QuarterReconciliation, quarter_label, reconcile, source_totals, store_lines,
)

logger = logging.getLogger(__name__)

SKIP_REASONS = {
    'invalid_quarter_end': 'quarter_end is missing or not a date',
    'blank_fund_name': 'fund name is blank',
    'missing_isin': 'instrument line has no ISIN',
    'invalid_weight': 'weight is missing or not a number',
    'invalid_line_no': 'line number is not a number',
    'additional_instrument_line': (
        'another line for an instrument already loaded for the same fund and quarter '
        '(one row is kept per fund, instrument and quarter)'
    ),
    'unknown_asset': 'instrument ISIN is not in raw.assets',
    'duplicate_holding_line': (
        'duplicate line number for a fund and quarter already seen in the file or raw.holding_lines'
    ),
}

STAGING_DDL = """
    CREATE TEMP TABLE holdings_staging (
        fund_id INTEGER NOT NULL,
        asset_id INTEGER NOT NULL,
        weight_pct NUMERIC(10, 6) NOT NULL,
        market_value_sek NUMERIC(20, 2),
        quarter_end DATE NOT NULL
    ) ON COMMIT DROP
"""

# Weights are never rewritten; market values backfill existing rows but never become NULL.
UPSERT_SQL = """
    WITH changed AS (
        INSERT INTO raw.holdings (fund_id, asset_id, weight, market_value_sek, date)
        SELECT fund_id, asset_id, weight_pct, market_value_sek, quarter_end
        FROM holdings_staging
        ON CONFLICT (fund_id, asset_id, date) DO UPDATE
        SET market_value_sek = EXCLUDED.market_value_sek
        WHERE EXCLUDED.market_value_sek IS NOT NULL
          AND raw.holdings.market_value_sek IS DISTINCT FROM EXCLUDED.market_value_sek
        RETURNING (xmax = 0) AS inserted
    )
    SELECT count(*) FILTER (WHERE inserted), count(*) FILTER (WHERE NOT inserted) FROM changed
"""


@dataclass
class HoldingsLoadReport:
    source_rows: int = 0
    funds_created: int = 0
    funds_updated: int = 0
    funds_unchanged: int = 0
    funds_renamed_observed: int = 0
    # raw.holdings: one row per fund, instrument and quarter.
    holdings_inserted: int = 0
    holdings_value_backfilled: int = 0
    holdings_unchanged: int = 0
    skipped: Dict[str, Dict[str, float]] = field(default_factory=dict)
    # raw.holding_lines: every line FI reported, insert-only.
    lines_inserted: int = 0
    lines_unchanged: int = 0
    lines_conflicting: int = 0
    lines_skipped: Dict[str, Dict[str, float]] = field(default_factory=dict)
    reconciliation: List[QuarterReconciliation] = field(default_factory=list)

    @property
    def holdings_loaded(self) -> int:
        return self.holdings_inserted + self.holdings_value_backfilled

    @property
    def holdings_skipped(self) -> int:
        return int(sum(entry['rows'] for entry in self.skipped.values()))

    @property
    def lines_skipped_total(self) -> int:
        return int(sum(entry['rows'] for entry in self.lines_skipped.values()))

    @property
    def reconciled(self) -> bool:
        """FI reported total = loaded lines + skipped lines in every quarter, and no line conflicts."""
        return self.lines_conflicting == 0 and all(q.balanced for q in self.reconciliation)

    def as_metrics(self) -> dict:
        return {
            'funds_created': self.funds_created,
            'funds_updated': self.funds_updated,
            'funds_unchanged': self.funds_unchanged,
            'funds_renamed_observed': self.funds_renamed_observed,
            'holdings_inserted': self.holdings_inserted,
            'holdings_value_backfilled': self.holdings_value_backfilled,
            'holdings_unchanged': self.holdings_unchanged,
            'holdings_loaded': self.holdings_loaded,
            'holdings_skipped': self.holdings_skipped,
            'holdings_skipped_by_reason': {
                reason: int(entry['rows']) for reason, entry in self.skipped.items()
            },
            'lines_inserted': self.lines_inserted,
            'lines_unchanged': self.lines_unchanged,
            'lines_conflicting': self.lines_conflicting,
            'lines_skipped': self.lines_skipped_total,
            'lines_skipped_by_reason': {
                reason: int(entry['rows']) for reason, entry in self.lines_skipped.items()
            },
            'reconciled': self.reconciled,
            'reconciliation': [q.as_dict() for q in self.reconciliation],
        }

    def log_summary(self) -> None:
        logger.info(
            "Funds: %d created, %d updated, %d unchanged (%d renamed funds observed, kept as separate rows)",
            self.funds_created, self.funds_updated, self.funds_unchanged, self.funds_renamed_observed,
        )
        logger.info(
            "Holdings (one row per instrument): %d inserted, %d market values backfilled, %d unchanged, "
            "%d skipped of %d source rows",
            self.holdings_inserted, self.holdings_value_backfilled, self.holdings_unchanged,
            self.holdings_skipped, self.source_rows,
        )
        for reason, entry in self.skipped.items():
            logger.warning(
                "Skipped %d holdings (%s SEK): %s",
                entry['rows'], f"{entry['market_value_sek']:,.0f}", SKIP_REASONS[reason],
            )
        logger.info(
            "Lines (every FI line): %d inserted, %d unchanged, %d conflicting with stored lines, %d skipped",
            self.lines_inserted, self.lines_unchanged, self.lines_conflicting, self.lines_skipped_total,
        )
        for reason, entry in self.lines_skipped.items():
            logger.warning(
                "Skipped %d lines (%s SEK): %s",
                entry['rows'], f"{entry['market_value_sek']:,.0f}", SKIP_REASONS[reason],
            )
        for q in self.reconciliation:
            logger.log(
                logging.INFO if q.balanced else logging.ERROR,
                "Reconciliation %s: FI reported %s SEK (%d lines) = loaded %s (%d) + skipped %s (%d); "
                "difference %s SEK, %d lines %s",
                q.quarter, f"{q.source_market_value_sek:,.2f}", q.source_rows,
                f"{q.loaded_market_value_sek:,.2f}", q.loaded_rows,
                f"{q.skipped_market_value_sek:,.2f}", q.skipped_rows,
                f"{q.market_value_difference_sek:,.2f}", q.rows_difference,
                "OK" if q.balanced else "DOES NOT BALANCE",
            )


def create_staging_table(cur, schema_ddl: str) -> None:
    try:
        cur.execute(schema_ddl)
        logger.debug("Staging table created successfully")
    except psycopg2.Error as e:
        logger.error(f"DDL error: {e}")
        raise


def read_holdings_csv(csv_path) -> pd.DataFrame:
    if not Path(csv_path).exists():
        raise FileNotFoundError(f"CSV not found: {csv_path}")

    logger.info(f"Loading CSV: {csv_path}")
    df = pd.read_csv(csv_path, dtype={'fund_isin': 'string', 'fund_institutnummer': 'string'})

    required_cols = ['fund_name', 'isin', 'weight_pct', 'market_value_sek', 'quarter_end']
    missing = [c for c in required_cols if c not in df.columns]
    if missing:
        raise KeyError(f"Missing required columns: {missing}")
    logger.info(f"Total records from CSV: {len(df)}")
    return df


def _record_skip(skipped: dict, reason: str, rows: pd.DataFrame) -> None:
    if rows.empty:
        return
    values = rows['market_value_sek'].fillna(0)
    entry = skipped.setdefault(reason, {'rows': 0, 'market_value_sek': 0.0, 'by_quarter': {}})
    entry['rows'] += len(rows)
    entry['market_value_sek'] += float(values.sum())
    for quarter, group in values.groupby(rows['quarter_end'].map(quarter_label)):
        per_quarter = entry['by_quarter'].setdefault(quarter, {'rows': 0, 'market_value_sek': 0.0})
        per_quarter['rows'] += len(group)
        per_quarter['market_value_sek'] += float(group.sum())


def validate_lines(raw: pd.DataFrame) -> Tuple[pd.DataFrame, Dict[str, Dict[str, float]]]:
    """Keep every loadable FI line. Each dropped line is counted under the first reason that applies."""
    df = raw.copy()
    df['fund_key'] = df['fund_name'].map(fund_key)
    df['isin'] = df['isin'].map(_clean_identifier)
    df['weight_pct'] = pd.to_numeric(df['weight_pct'], errors='coerce')
    # Unparseable market values become NULL rather than dropping the holding.
    df['market_value_sek'] = pd.to_numeric(df['market_value_sek'], errors='coerce')
    quarter_end = pd.to_datetime(df['quarter_end'], errors='coerce')
    df['quarter_end'] = quarter_end.dt.date.where(quarter_end.notna(), None)
    # Position within the fund's lines for the quarter, counted before any line is dropped.
    if 'line_no' in df.columns:
        df['line_no'] = pd.to_numeric(df['line_no'], errors='coerce')
    else:
        df['line_no'] = df.groupby(['fund_key', 'quarter_end'], dropna=False).cumcount() + 1

    skipped: Dict[str, Dict[str, float]] = {}
    remaining = pd.Series(True, index=df.index)
    for reason, failed in (
        ('invalid_quarter_end', df['quarter_end'].isna()),
        ('blank_fund_name', df['fund_key'] == ''),
        ('missing_isin', df['isin'].isna()),
        ('invalid_weight', df['weight_pct'].isna()),
        ('invalid_line_no', df['line_no'].isna()),
    ):
        _record_skip(skipped, reason, df[failed & remaining])
        remaining &= ~failed

    return df[remaining], skipped


def validate_holdings(raw: pd.DataFrame) -> Tuple[pd.DataFrame, Dict[str, Dict[str, float]]]:
    """Lines for raw.holdings: one per fund, instrument and quarter (the first), the rest skipped."""
    lines, skipped = validate_lines(raw)
    extra_lines = lines.duplicated(subset=['fund_key', 'isin', 'quarter_end'])
    _record_skip(skipped, 'additional_instrument_line', lines[extra_lines])
    return lines[~extra_lines], skipped


@retry(
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=2, max=10),
    retry=retry_if_exception_type((OperationalError, ProgrammingError, psycopg2.OperationalError))
)
def load_holdings(csv_path, config: dict) -> HoldingsLoadReport:
    """Register the funds in the file, then load holdings and every line, in one transaction."""
    db_config = config['database']

    raw = read_holdings_csv(csv_path)
    lines, line_skips = validate_lines(raw)
    # raw.holdings keeps one row per fund, instrument and quarter; the other lines live in raw.holding_lines.
    extra = lines.duplicated(subset=['fund_key', 'isin', 'quarter_end'])
    holdings_skips = copy.deepcopy(line_skips)
    _record_skip(holdings_skips, 'additional_instrument_line', lines[extra])
    holdings = lines[~extra]
    report = HoldingsLoadReport(source_rows=len(raw), skipped=holdings_skips, lines_skipped=line_skips)

    with psycopg2.connect(
        host=db_config['host'],
        port=db_config['port'],
        database=db_config['db_name'],
        user=db_config['user'],
        password=db_config['password'],
    ) as conn:
        with conn.cursor() as cur:
            # Every fund the file names is registered, including funds whose lines are all skipped.
            registration = register_funds(cur, raw[raw['fund_name'].map(fund_key) != ''])
            report.funds_created = registration.created
            report.funds_updated = registration.updated
            report.funds_unchanged = registration.unchanged
            report.funds_renamed_observed = registration.renamed_funds

            cur.execute("SELECT id, ticker FROM raw.assets")
            asset_map = {ticker: asset_id for asset_id, ticker in cur.fetchall()}

            def resolve(frame: pd.DataFrame, skips: dict) -> pd.DataFrame:
                frame = frame.assign(
                    fund_id=frame['fund_key'].map(registration.ids_by_key),
                    asset_id=frame['isin'].map(asset_map),
                )
                if frame['fund_id'].isna().any():
                    raise RuntimeError("A fund referenced by the file was not registered")
                _record_skip(skips, 'unknown_asset', frame[frame['asset_id'].isna()])
                return frame.dropna(subset=['asset_id'])

            holdings = resolve(holdings, report.skipped)
            lines = resolve(lines, report.lines_skipped)

            if holdings.empty:
                logger.warning("No loadable holdings after validation")
            else:
                staged = holdings[['fund_id', 'asset_id', 'weight_pct', 'market_value_sek', 'quarter_end']].astype(
                    {'fund_id': int, 'asset_id': int}
                )
                buffer = io.StringIO()
                staged.to_csv(buffer, index=False, header=False)
                buffer.seek(0)

                create_staging_table(cur, STAGING_DDL)
                cur.copy_expert(
                    "COPY holdings_staging (fund_id, asset_id, weight_pct, market_value_sek, quarter_end) "
                    "FROM STDIN WITH CSV",
                    buffer,
                )
                cur.execute(UPSERT_SQL)
                report.holdings_inserted, report.holdings_value_backfilled = cur.fetchone()
                report.holdings_unchanged = len(staged) - report.holdings_loaded

            if lines.empty:
                lines_to_store = lines
            else:
                line_keys = lines.assign(
                    _fund_id=lines['fund_id'].astype(int),
                    _line_no=lines['line_no'].astype(int),
                )
                dup_mask = line_keys.duplicated(
                    subset=['_fund_id', 'quarter_end', '_line_no'], keep='first'
                )

                fund_ids_for_lines = sorted(set(line_keys['_fund_id']))
                quarter_ends_for_lines = sorted(set(line_keys['quarter_end']))
                cur.execute(
                    """
                    SELECT fund_id, quarter_end, line_no
                    FROM raw.holding_lines
                    WHERE fund_id = ANY(%s) AND quarter_end = ANY(%s::date[])
                    """,
                    (fund_ids_for_lines, quarter_ends_for_lines),
                )
                existing_keys = set(cur.fetchall())
                existing_mask = pd.Series(
                    [
                        (int(fid), q_end, int(l_no)) in existing_keys
                        for fid, q_end, l_no in zip(
                            line_keys["_fund_id"], line_keys["quarter_end"], line_keys["_line_no"]
                        )
                    ],
                    index=lines.index,
                )

                all_dup_mask = dup_mask | existing_mask
                _record_skip(report.lines_skipped, 'duplicate_holding_line', lines[all_dup_mask])
                lines_to_store = lines[~all_dup_mask]

            report.lines_inserted, report.lines_unchanged, report.lines_conflicting = store_lines(
                cur, lines_to_store.assign(weight=lines_to_store['weight_pct'])
            )
            report.reconciliation = reconcile(
                cur,
                source_totals(raw),
                report.lines_skipped,
                sorted(set(registration.ids_by_key.values())),
                staged_lines=lines_to_store,
            )

    report.log_summary()
    return report


def load_holdings_from_csv(csv_path, config: dict) -> int:
    """Load holdings and return how many rows were inserted or had their market value backfilled."""
    return load_holdings(csv_path, config).holdings_loaded


if __name__ == "__main__":
    project_root = Path(__file__).resolve().parents[2]
    config = yaml.safe_load(open(project_root / 'config' / 'config.yaml'))
    load_holdings(project_root / 'swedish_funds_complete.csv', config)
