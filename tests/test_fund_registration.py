import os
from decimal import Decimal

import pandas as pd
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

os.environ.setdefault("DATABASE_URL", "")

from app import create_schema
from app.etl_scripts import fund_registry
from app.etl_scripts.fund_registry import clean_fund_name, fund_key
from app.etl_scripts.load_assets import load_assets_from_csv
from app.etl_scripts.load_holdings import load_holdings, validate_holdings

COLUMNS = [
    "quarter", "fund_name", "fund_isin", "fund_institutnummer", "quarter_end",
    "isin", "name", "country", "currency", "shares", "market_value_sek", "weight_pct",
]


def line(fund, isin="SE0000000001", value=1000.0, weight=1.5, quarter_end="2026-06-30",
         fund_isin="SE1000000001", institute="50001", **overrides):
    row = dict(
        quarter="raw", fund_name=fund, fund_isin=fund_isin, fund_institutnummer=institute,
        quarter_end=quarter_end, isin=isin, name=f"Instrument {isin}", country="SE",
        currency="SEK", shares=1.0, market_value_sek=value, weight_pct=weight,
    )
    row.update(overrides)
    return row


def write_csv(tmp_path, rows, name="fi.csv"):
    path = tmp_path / name
    pd.DataFrame(rows, columns=COLUMNS).to_csv(path, index=False)
    return path


# Just logic no database.

def test_fund_key_ignores_case_spacing_and_unicode_form():
    assert fund_key("  Swedbank   Robur\tBas 50 ") == fund_key("swedbank robur bas 50")
    assert fund_key("Räntefond") == fund_key("Ra\u0308ntefond")
    assert fund_key("Fund A") != fund_key("Fund B")
    assert fund_key("   ") == "" and fund_key(None) == "" and fund_key(float("nan")) == ""
    assert clean_fund_name("  Fund   A ") == "Fund A"


def test_blank_identifiers_are_treated_as_missing_not_as_text():
    from app.etl_scripts.fund_registry import _clean_identifier

    assert _clean_identifier(pd.NA) is None
    assert _clean_identifier(float("nan")) is None
    assert _clean_identifier("  ") is None
    assert _clean_identifier("50767.0") == "50767"
    assert _clean_identifier(" SE0012853836 ") == "SE0012853836"


def test_incoming_fund_values_come_from_the_latest_quarter_regardless_of_row_order():
    df = pd.DataFrame([
        line("FUND a", quarter_end="2026-03-31", fund_isin="SE0000000OLD"),
        line("Fund A", quarter_end="2026-06-30", fund_isin="SE0000000NEW"),
    ])
    for ordered in (df, df.iloc[::-1]):
        funds = fund_registry.build_incoming_funds(ordered)
        assert funds.to_dict("records") == [{
            "fund_key": fund_key("Fund A"), "name": "Fund A",
            "fund_isin": "SE0000000NEW", "fi_fund_id": "50001",
        }]


def test_validation_counts_every_skipped_line_once_with_its_reason():
    df = pd.DataFrame([
        line("Fund A", isin="SE0000000001", value=100),
        line("Fund A", isin="SE0000000001", value=40),                  # additional line
        line("Fund A", isin=None, value=7),                             # missing isin
        line("Fund A", isin="SE0000000002", weight=None, value=5),      # invalid weight
        line("   ", isin="SE0000000003", value=3),                      # blank fund
        line("Fund A", isin="SE0000000004", quarter_end="not-a-date", value=2),
    ])

    valid, skipped = validate_holdings(df)

    assert list(valid["isin"]) == ["SE0000000001"]
    assert {reason: entry["rows"] for reason, entry in skipped.items()} == {
        "invalid_quarter_end": 1, "blank_fund_name": 1, "missing_isin": 1,
        "invalid_weight": 1, "additional_instrument_line": 1,
    }
    assert skipped["additional_instrument_line"]["market_value_sek"] == 40
    assert skipped["missing_isin"]["market_value_sek"] == 7


# Loader vs PGSQL

@pytest.fixture
def db(monkeypatch):
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to a throwaway PostgreSQL database to run loader tests")
    parsed = make_url(url)
    if "test" not in (parsed.database or "").lower():
        pytest.fail("TEST_DATABASE_URL must name a database containing 'test'; it is wiped by these tests")

    monkeypatch.setenv("DATABASE_URL", url)
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA IF EXISTS raw CASCADE"))
        conn.execute(text("DROP SCHEMA IF EXISTS control CASCADE"))
    create_schema.main()

    config = {"database": {
        "host": parsed.host, "port": parsed.port or 5432, "user": parsed.username,
        "password": parsed.password, "db_name": parsed.database,
    }}
    yield config, engine
    engine.dispose()


def load(config, csv_path, with_assets=True):
    if with_assets:
        load_assets_from_csv(str(csv_path), config)
    return load_holdings(csv_path, config)


def scalar(engine, sql, **params):
    with engine.connect() as conn:
        return conn.execute(text(sql), params).scalar()


def rows(engine, sql, **params):
    with engine.connect() as conn:
        return [tuple(r) for r in conn.execute(text(sql), params)]


def test_new_funds_are_registered_with_metadata(db, tmp_path):
    config, engine = db
    csv = write_csv(tmp_path, [
        line("Fund A", institute="50001", fund_isin="SE1000000001"),
        line("Fund B", isin="SE0000000002", institute="50002", fund_isin="SE1000000002"),
    ])

    report = load(config, csv)

    assert (report.funds_created, report.funds_updated, report.funds_unchanged) == (2, 0, 0)
    stored = rows(engine, "SELECT name, provider, fi_fund_id, fund_isin, created_at IS NOT NULL, "
                          "updated_at IS NOT NULL FROM raw.funds ORDER BY name")
    assert stored == [
        ("Fund A", "FI", "50001", "SE1000000001", True, True),
        ("Fund B", "FI", "50002", "SE1000000002", True, True),
    ]


def test_existing_funds_keep_their_metadata_and_are_matched_despite_name_formatting(db, tmp_path):
    config, engine = db
    with engine.begin() as conn:
        conn.execute(text("""
            INSERT INTO raw.funds (name, provider, fund_isin, fi_fund_id, created_at, updated_at) VALUES
              ('Fund A', 'Custom source', 'SE0000KEEPME', '777', '2020-01-02T03:04:05+00', '2021-02-03T04:05:06+00'),
              ('Legacy Fund', 'FI', NULL, NULL, NULL, NULL)
        """))
    csv = write_csv(tmp_path, [
        line("  fund   a ", fund_isin="SE1000000001", institute="50001"),
        line("Legacy Fund", isin="SE0000000002", fund_isin="", institute=""),
    ])

    report = load(config, csv)

    assert report.funds_created == 0 and report.funds_updated == 0 and report.funds_unchanged == 2
    assert scalar(engine, "SELECT count(*) FROM raw.funds") == 2
    assert rows(engine, "SELECT name, provider, fund_isin, fi_fund_id, created_at, updated_at "
                        "FROM raw.funds WHERE name = 'Fund A'")[0][:4] == (
        "Fund A", "Custom source", "SE0000KEEPME", "777")
    fund_a = rows(engine, "SELECT created_at::text, updated_at::text FROM raw.funds WHERE name = 'Fund A'")[0]
    assert fund_a == ("2020-01-02 03:04:05+00", "2021-02-03 04:05:06+00")
    # Blank incoming values never replace anything, and an untouched legacy row keeps NULL timestamps.
    assert rows(engine, "SELECT fund_isin, fi_fund_id, created_at, updated_at FROM raw.funds "
                        "WHERE name = 'Legacy Fund'") == [(None, None, None, None)]


def test_blank_metadata_on_existing_funds_is_filled_once_and_created_at_is_never_touched(db, tmp_path):
    config, engine = db
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO raw.funds (name, provider, created_at, updated_at) "
                          "VALUES ('Fund A', 'FI', '2020-01-02T03:04:05+00', NULL)"))
    csv = write_csv(tmp_path, [line("Fund A", fund_isin="SE1000000001", institute="50001")])

    first = load(config, csv)
    after_first = rows(engine, "SELECT fund_isin, fi_fund_id, created_at::text, updated_at FROM raw.funds")[0]
    second = load(config, csv, with_assets=False)
    after_second = rows(engine, "SELECT fund_isin, fi_fund_id, created_at::text, updated_at FROM raw.funds")[0]

    assert (first.funds_updated, second.funds_updated, second.funds_unchanged) == (1, 0, 1)
    assert after_first[:3] == ("SE1000000001", "50001", "2020-01-02 03:04:05+00")
    assert after_first[3] is not None
    assert after_second == after_first  # a no-op reload leaves updated_at alone


def test_holdings_of_unregistered_funds_are_no_longer_skipped(db, tmp_path):
    config, engine = db
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO raw.funds (name, provider) VALUES ('Known Fund', 'FI')"))
    csv = write_csv(tmp_path, [
        line("Known Fund", isin="SE0000000001", value=100, weight=1.0),
        line("Brand New Fund", isin="SE0000000001", value=200, weight=2.0, institute="50009"),
        line("Brand New Fund", isin="SE0000000002", value=300, weight=3.0, institute="50009"),
    ])

    report = load(config, csv)

    assert report.holdings_inserted == 3 and report.holdings_skipped == 0
    assert scalar(engine, "SELECT count(*) FROM raw.holdings") == 3
    assert scalar(engine, "SELECT sum(market_value_sek) FROM raw.holdings") == Decimal("600.00")
    assert scalar(engine, "SELECT count(*) FROM raw.holdings h JOIN raw.funds f ON f.id = h.fund_id "
                          "WHERE f.name = 'Brand New Fund'") == 2


def test_funds_whose_lines_are_all_skipped_are_still_registered(db, tmp_path):
    config, engine = db
    csv = write_csv(tmp_path, [line("Only Bad Lines", isin=None)])

    report = load(config, csv)

    assert report.funds_created == 1 and report.holdings_inserted == 0
    assert report.skipped["missing_isin"]["rows"] == 1
    assert scalar(engine, "SELECT count(*) FROM raw.funds WHERE name = 'Only Bad Lines'") == 1


def test_reloading_the_same_file_changes_nothing(db, tmp_path):
    config, engine = db
    csv = write_csv(tmp_path, [
        line("Fund A", isin="SE0000000001"),
        line("Fund A", isin="SE0000000002", value=50, weight=0.5),
        line("Fund B", isin="SE0000000001", institute="50002"),
    ])

    first = load(config, csv)
    snapshot = (
        rows(engine, "SELECT id, name, fi_fund_id, fund_isin, created_at, updated_at FROM raw.funds ORDER BY id"),
        rows(engine, "SELECT id, fund_id, asset_id, weight, market_value_sek, date FROM raw.holdings ORDER BY id"),
    )
    second = load(config, csv)
    third = load(config, csv)

    assert (first.funds_created, first.holdings_inserted) == (2, 3)
    for rerun in (second, third):
        assert (rerun.funds_created, rerun.funds_updated, rerun.funds_unchanged) == (0, 0, 2)
        assert (rerun.holdings_inserted, rerun.holdings_value_backfilled, rerun.holdings_unchanged) == (0, 0, 3)
    assert snapshot == (
        rows(engine, "SELECT id, name, fi_fund_id, fund_isin, created_at, updated_at FROM raw.funds ORDER BY id"),
        rows(engine, "SELECT id, fund_id, asset_id, weight, market_value_sek, date FROM raw.holdings ORDER BY id"),
    )
    assert scalar(engine, "SELECT count(*) FROM (SELECT 1 FROM raw.holdings "
                          "GROUP BY fund_id, asset_id, date HAVING count(*) > 1) d") == 0


def test_market_value_backfill_is_idempotent_and_never_blanks_or_reweights(db, tmp_path):
    config, engine = db
    csv = write_csv(tmp_path, [
        line("Fund A", isin="SE0000000001", value=100, weight=1.0),
        line("Fund A", isin="SE0000000002", value=200, weight=2.0),
    ])
    load(config, csv)
    with engine.begin() as conn:  # state of a database loaded before market values were stored
        conn.execute(text("UPDATE raw.holdings SET market_value_sek = NULL, weight = weight + 10"))

    backfill = load(config, csv)
    again = load(config, csv)

    assert (backfill.holdings_inserted, backfill.holdings_value_backfilled) == (0, 2)
    assert (again.holdings_value_backfilled, again.holdings_unchanged) == (0, 2)
    assert rows(engine, "SELECT market_value_sek, weight FROM raw.holdings ORDER BY market_value_sek") == [
        (Decimal("100.00"), Decimal("11.000000")), (Decimal("200.00"), Decimal("12.000000"))]

    missing_values = write_csv(tmp_path, [
        line("Fund A", isin="SE0000000001", value=None, weight=1.0),
        line("Fund A", isin="SE0000000002", value=None, weight=2.0),
    ], name="no_values.csv")
    assert load(config, missing_values).holdings_value_backfilled == 0
    assert scalar(engine, "SELECT count(*) FROM raw.holdings WHERE market_value_sek IS NULL") == 0


def test_skipped_holdings_are_reported_with_reason_and_value(db, tmp_path):
    config, _ = db
    base = write_csv(tmp_path, [line("Fund A", isin="SE0000000001")], name="assets.csv")
    load_assets_from_csv(str(base), config)  # only SE0000000001 becomes a known asset
    csv = write_csv(tmp_path, [
        line("Fund A", isin="SE0000000001", value=100),
        line("Fund A", isin="SE0000000001", value=25),    # additional line
        line("Fund A", isin=None, value=10),              # missing isin
        line("Fund A", isin="SE0000000009", value=500),   # not in raw.assets
    ], name="fi.csv")

    report = load_holdings(csv, config)

    assert report.holdings_inserted == 1 and report.holdings_skipped == 3
    assert {r: (e["rows"], e["market_value_sek"]) for r, e in report.skipped.items()} == {
        "additional_instrument_line": (1, 25.0),
        "missing_isin": (1, 10.0),
        "unknown_asset": (1, 500.0),
    }
    metrics = report.as_metrics()
    assert metrics["holdings_skipped_by_reason"]["unknown_asset"] == 1
    assert metrics["funds_created"] == 1


def test_renamed_fund_keeps_separate_rows_and_is_reported(db, tmp_path):
    config, engine = db
    csv = write_csv(tmp_path, [
        line("Swedbank Robur Bas 50", institute="56085", quarter_end="2026-03-31"),
        line("Swedbank Robur Selection 50", institute="56085", quarter_end="2026-06-30"),
    ])

    report = load(config, csv)

    assert report.funds_created == 2 and report.funds_renamed_observed == 1
    assert scalar(engine, "SELECT count(*) FROM raw.holdings") == 2
