"""Insert-only storage of every FI instrument line, and the reconciliation of a load against FI's totals."""
import io
import logging
from dataclasses import dataclass, field
from typing import Dict, List, Tuple

import pandas as pd

logger = logging.getLogger(__name__)

# Rounding of NUMERIC(20,2) storage against floating-point sums of the source file.
RECONCILIATION_TOLERANCE_SEK = 1.0

LINES_STAGING_DDL = """
    CREATE TEMP TABLE holding_lines_staging (
        fund_id INTEGER NOT NULL,
        asset_id INTEGER NOT NULL,
        quarter_end DATE NOT NULL,
        line_no INTEGER NOT NULL,
        asset_class VARCHAR(60),
        currency VARCHAR(8),
        shares NUMERIC(24, 6),
        market_value_sek NUMERIC(20, 2),
        weight NUMERIC(10, 6) NOT NULL,
        fund_aum_sek NUMERIC(20, 2)
    ) ON COMMIT DROP
"""

LINE_COLUMNS = [
    'fund_id', 'asset_id', 'quarter_end', 'line_no', 'asset_class', 'currency',
    'shares', 'market_value_sek', 'weight', 'fund_aum_sek',
]


@dataclass
class QuarterReconciliation:
    """FI reported total = loaded lines + skipped lines, for one quarter of one file."""
    quarter: str
    source_rows: int
    source_market_value_sek: float
    loaded_rows: int
    loaded_market_value_sek: float
    skipped_rows: int
    skipped_market_value_sek: float
    skipped_by_reason: Dict[str, Dict[str, float]] = field(default_factory=dict)
    staged_rows: int = 0
    staged_market_value_sek: float = 0.0
    has_staged_lines: bool = False

    @property
    def rows_difference(self) -> int:
        active_rows = self.staged_rows if self.has_staged_lines else self.loaded_rows
        return self.source_rows - active_rows - self.skipped_rows

    @property
    def market_value_difference_sek(self) -> float:
        active_val = self.staged_market_value_sek if self.has_staged_lines else self.loaded_market_value_sek
        return self.source_market_value_sek - active_val - self.skipped_market_value_sek

    @property
    def balanced(self) -> bool:
        return (
            self.rows_difference == 0
            and abs(self.market_value_difference_sek) <= RECONCILIATION_TOLERANCE_SEK
        )

    def as_dict(self) -> dict:
        return {
            'quarter': self.quarter,
            'source_rows': self.source_rows,
            'source_market_value_sek': round(self.source_market_value_sek, 2),
            'loaded_rows': self.loaded_rows,
            'loaded_market_value_sek': round(self.loaded_market_value_sek, 2),
            'skipped_rows': self.skipped_rows,
            'skipped_market_value_sek': round(self.skipped_market_value_sek, 2),
            'skipped_by_reason': {r: int(e['rows']) for r, e in self.skipped_by_reason.items()},
            'balanced': self.balanced,
        }


def quarter_label(value) -> str:
    return 'unknown' if value is None or pd.isna(value) else str(value)[:10]


def store_lines(cur, lines: pd.DataFrame) -> Tuple[int, int, int]:
    """Insert lines that are not stored yet. Returns (inserted, unchanged, conflicting).

    Stored lines are never changed. A line is conflicting when the file's line at the same
    (fund, quarter, line number) differs from the stored one, e.g. after an FI revision.
    """
    if lines.empty:
        return 0, 0, 0

    staged = lines.reindex(columns=LINE_COLUMNS).astype({'fund_id': int, 'asset_id': int, 'line_no': int})
    buffer = io.StringIO()
    staged.to_csv(buffer, index=False, header=False)
    buffer.seek(0)

    cur.execute(LINES_STAGING_DDL)
    cur.copy_expert(
        f"COPY holding_lines_staging ({', '.join(LINE_COLUMNS)}) FROM STDIN WITH CSV", buffer
    )
    cur.execute(f"""
        WITH added AS (
            INSERT INTO raw.holding_lines ({', '.join(LINE_COLUMNS)})
            SELECT {', '.join(LINE_COLUMNS)} FROM holding_lines_staging
            ON CONFLICT (fund_id, quarter_end, line_no) DO NOTHING
            RETURNING 1
        )
        SELECT count(*) FROM added
    """)
    inserted = cur.fetchone()[0]
    cur.execute("""
        SELECT count(*)
        FROM holding_lines_staging s
        JOIN raw.holding_lines l USING (fund_id, quarter_end, line_no)
        WHERE l.asset_id IS DISTINCT FROM s.asset_id
           OR l.market_value_sek IS DISTINCT FROM s.market_value_sek
           OR l.weight IS DISTINCT FROM s.weight
    """)
    conflicting = cur.fetchone()[0]
    return inserted, len(staged) - inserted - conflicting, conflicting


def source_totals(raw: pd.DataFrame) -> Dict[str, Dict[str, float]]:
    """Rows and market value in the file as FI reported them, per quarter."""
    labels = pd.to_datetime(raw['quarter_end'], errors='coerce').dt.strftime('%Y-%m-%d').fillna('unknown')
    value = pd.to_numeric(raw['market_value_sek'], errors='coerce').fillna(0.0)
    grouped = value.groupby(labels).agg(['size', 'sum'])
    return {q: {'rows': int(row['size']), 'market_value_sek': float(row['sum'])} for q, row in grouped.iterrows()}


def reconcile(
    cur,
    source: Dict[str, Dict[str, float]],
    line_skips: dict,
    fund_ids: List[int],
    staged_lines: pd.DataFrame | None = None,
) -> List[QuarterReconciliation]:
    """Compare the file's totals with what is stored plus what was skipped, quarter by quarter.

    'Loaded' is read back from raw.holding_lines for the funds and quarters in the file, so it
    reflects what is actually stored rather than what the loader believes it wrote.
    """
    quarters = [q for q in source if q != 'unknown']
    loaded: Dict[str, Tuple[int, float]] = {}
    if quarters and fund_ids:
        cur.execute("""
            SELECT quarter_end::text, count(*), COALESCE(sum(market_value_sek), 0)
            FROM raw.holding_lines
            WHERE fund_id = ANY(%s) AND quarter_end = ANY(%s::date[])
            GROUP BY 1
        """, (fund_ids, quarters))
        loaded = {q: (int(n), float(v)) for q, n, v in cur.fetchall()}

    staged_by_q: Dict[str, Tuple[int, float]] = {}
    if staged_lines is not None and not staged_lines.empty:
        q_labels = pd.to_datetime(staged_lines['quarter_end'], errors='coerce').dt.strftime('%Y-%m-%d').fillna('unknown')
        m_val = pd.to_numeric(staged_lines['market_value_sek'], errors='coerce').fillna(0.0)
        s_grp = m_val.groupby(q_labels).agg(['size', 'sum'])
        staged_by_q = {q: (int(r['size']), float(r['sum'])) for q, r in s_grp.iterrows()}

    results = []
    for quarter in sorted(source):
        by_reason = {
            reason: {
                'rows': entry['by_quarter'][quarter]['rows'],
                'market_value_sek': entry['by_quarter'][quarter]['market_value_sek'],
            }
            for reason, entry in line_skips.items() if quarter in entry['by_quarter']
        }
        loaded_rows, loaded_value = loaded.get(quarter, (0, 0.0))
        staged_rows, staged_value = staged_by_q.get(quarter, (0, 0.0))
        results.append(QuarterReconciliation(
            quarter=quarter,
            source_rows=source[quarter]['rows'],
            source_market_value_sek=source[quarter]['market_value_sek'],
            loaded_rows=loaded_rows,
            loaded_market_value_sek=loaded_value,
            skipped_rows=int(sum(e['rows'] for e in by_reason.values())),
            skipped_market_value_sek=float(sum(e['market_value_sek'] for e in by_reason.values())),
            skipped_by_reason=by_reason,
            staged_rows=staged_rows,
            staged_market_value_sek=staged_value,
            has_staged_lines=staged_lines is not None,
        ))
    return results
