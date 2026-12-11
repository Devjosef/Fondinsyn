import logging
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Dict, List, Optional

import pandas as pd
from psycopg2.extras import execute_batch, execute_values

logger = logging.getLogger(__name__)

SOURCE = "FI"
REGISTRATION_LOCK_ID = 7_265_001

_WHITESPACE = re.compile(r"\s+")


def clean_fund_name(name: object) -> str:
    if name is None or pd.isna(name):
        return ""
    return _WHITESPACE.sub(" ", unicodedata.normalize("NFC", str(name))).strip()


def fund_key(name: object, source: str = SOURCE) -> str:
    cleaned = clean_fund_name(name)
    if not cleaned:
        return ""
    return f"{source}|{unicodedata.normalize('NFKC', cleaned).casefold()}"


def _clean_identifier(value: object) -> Optional[str]:
    if value is None or pd.isna(value):
        return None
    cleaned = str(value).strip()
    # Pandas reads integer IDs as float when NaNs are present, appending ".0".
    if cleaned.endswith(".0") and cleaned[:-2].isdigit():
        cleaned = cleaned[:-2]
    return cleaned or None


@dataclass
class FundRegistration:
    created: int = 0
    updated: int = 0
    unchanged: int = 0
    ids_by_key: Dict[str, int] = field(default_factory=dict)
    renamed_funds: int = 0
    ambiguous_existing_names: List[str] = field(default_factory=list)


def build_incoming_funds(df: pd.DataFrame) -> pd.DataFrame:
    work = pd.DataFrame({
        "fund_key": df["fund_name"].map(fund_key),
        "name": df["fund_name"].map(clean_fund_name),
        "fund_isin": df["fund_isin"].map(_clean_identifier) if "fund_isin" in df else None,
        "fi_fund_id": (
            df["fund_institutnummer"].map(_clean_identifier)
            if "fund_institutnummer" in df else None
        ),
        "quarter_end": df["quarter_end"],
    })
    work = work[work["fund_key"] != ""]
    # Deterministic tie-breaker on name ensures row order does not alter metadata selection.
    work = work.sort_values(["quarter_end", "name"], ascending=[False, True], kind="stable")

    def first_present(series: pd.Series) -> Optional[str]:
        present = series.dropna()
        return present.iloc[0] if len(present) else None

    grouped = work.groupby("fund_key", sort=True).agg(
        name=("name", "first"),
        fund_isin=("fund_isin", first_present),
        fi_fund_id=("fi_fund_id", first_present),
    ).reset_index()
    return grouped


def count_renamed_funds(df: pd.DataFrame) -> int:
    if "fund_institutnummer" not in df:
        return 0
    ids = df["fund_institutnummer"].map(_clean_identifier)
    keys = df["fund_name"].map(fund_key)
    pairs = pd.DataFrame({"id": ids, "key": keys}).dropna().query("key != ''").drop_duplicates()
    return int((pairs.groupby("id")["key"].nunique() > 1).sum())


def register_funds(cur, df: pd.DataFrame) -> FundRegistration:
    result = FundRegistration(renamed_funds=count_renamed_funds(df))
    incoming = build_incoming_funds(df)
    if incoming.empty:
        return result

    # Keying on normalized name rather than FI ISIN or institute number preserves separate rows
    # across renames and ISIN changes; serialize to prevent duplicate inserts or stale reads.
    cur.execute("SELECT pg_advisory_xact_lock(%s)", (REGISTRATION_LOCK_ID,))
    cur.execute("SELECT id, name, provider, fund_isin, fi_fund_id FROM raw.funds ORDER BY id")

    existing: Dict[str, dict] = {}
    for fund_id, name, provider, fund_isin, fi_fund_id in cur.fetchall():
        key = fund_key(name)
        if key in existing:
            result.ambiguous_existing_names.append(name)
            continue
        existing[key] = {
            "id": fund_id, "provider": provider, "fund_isin": fund_isin, "fi_fund_id": fi_fund_id,
        }

    to_fill, to_create = [], []
    for row in incoming.itertuples(index=False):
        incoming_isin = _clean_identifier(row.fund_isin)
        incoming_fi_id = _clean_identifier(row.fi_fund_id)
        current = existing.get(row.fund_key)
        if current is None:
            to_create.append((row.fund_key, row.name, incoming_isin, incoming_fi_id))
            continue
        result.ids_by_key[row.fund_key] = current["id"]
        fill = {
            "provider": SOURCE if not (current["provider"] or "").strip() else None,
            "fund_isin": incoming_isin if incoming_isin and not (current["fund_isin"] or "").strip() else None,
            "fi_fund_id": incoming_fi_id if incoming_fi_id and not (current["fi_fund_id"] or "").strip() else None,
        }
        if any(fill.values()):
            to_fill.append((fill["provider"], fill["fund_isin"], fill["fi_fund_id"], current["id"]))
        else:
            result.unchanged += 1

    if to_fill:
        execute_batch(cur, """
            UPDATE raw.funds
            SET provider = COALESCE(%s, provider),
                fund_isin = COALESCE(%s, fund_isin),
                fi_fund_id = COALESCE(%s, fi_fund_id),
                updated_at = now()
            WHERE id = %s
        """, to_fill)
        result.updated = len(to_fill)

    if to_create:
        created = execute_values(
            cur,
            """
            INSERT INTO raw.funds (name, provider, fund_isin, fi_fund_id, created_at, updated_at)
            VALUES %s
            ON CONFLICT (name) DO NOTHING
            RETURNING id, name
            """,
            [(name, SOURCE, isin, fi_id) for _, name, isin, fi_id in to_create],
            template="(%s, %s, %s, %s, now(), now())",
            fetch=True,
        )
        ids_by_created_name = {name: fund_id for fund_id, name in created}
        result.created = len(created)
        conflicted = [name for _, name, _, _ in to_create if name not in ids_by_created_name]
        ids_by_conflicted_name = {}
        if conflicted:
            cur.execute("SELECT id, name FROM raw.funds WHERE name = ANY(%s)", (conflicted,))
            ids_by_conflicted_name = {name: fund_id for fund_id, name in cur.fetchall()}
        for key, name, _, _ in to_create:
            if name in ids_by_created_name:
                result.ids_by_key[key] = ids_by_created_name[name]
            elif name in ids_by_conflicted_name:
                result.ids_by_key[key] = ids_by_conflicted_name[name]
                result.unchanged += 1

    if result.ambiguous_existing_names:
        logger.warning(
            "raw.funds holds %d name(s) that differ from another fund only by case or spacing; "
            "holdings attach to the lowest id: %s",
            len(result.ambiguous_existing_names), result.ambiguous_existing_names[:5],
        )
    return result