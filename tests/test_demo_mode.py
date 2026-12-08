import os
from decimal import Decimal
from types import SimpleNamespace

os.environ.setdefault("DATABASE_URL", "")

from app import dashboard_main


class FakeConnection:
    def __init__(self, result=None, error=None):
        self._result = result
        self._error = error

    def __enter__(self):
        if self._error:
            raise self._error
        return self

    def __exit__(self, *_):
        return False

    def execute(self, *_args, **_kwargs):
        return self._result


def use_engine(monkeypatch, connection):
    monkeypatch.setattr(dashboard_main, "DB_CONNECTED", True)
    monkeypatch.setattr(dashboard_main, "engine", SimpleNamespace(connect=lambda: connection))


def test_kpis_are_labelled_demo_when_database_is_unavailable(monkeypatch):
    monkeypatch.setattr(dashboard_main, "DB_CONNECTED", False)

    kpis = dashboard_main.get_kpi_metrics()

    assert kpis["is_demo"] is True
    assert kpis["demo_reason"] == dashboard_main.DEMO_DB_UNAVAILABLE


def test_kpis_are_labelled_demo_when_query_fails(monkeypatch):
    use_engine(monkeypatch, FakeConnection(error=RuntimeError("relation does not exist")))

    kpis = dashboard_main.get_kpi_metrics()

    assert kpis["is_demo"] is True
    assert kpis["demo_reason"] == dashboard_main.DEMO_QUERY_FAILED


def test_live_kpis_report_missing_market_values_instead_of_inventing_them(monkeypatch):
    result = SimpleNamespace(fetchone=lambda: (None, 12, 340))
    use_engine(monkeypatch, FakeConnection(result))

    kpis = dashboard_main.get_kpi_metrics()

    assert kpis["is_demo"] is False
    assert kpis["demo_reason"] is None
    assert kpis["total_aum_sek"] is None
    assert kpis["missing_market_values"] == 340


def test_search_reports_why_demo_data_was_used(monkeypatch):
    monkeypatch.setattr(dashboard_main, "DB_CONNECTED", False)
    holdings, reason = dashboard_main.search_holdings("volvo")
    assert reason == dashboard_main.DEMO_DB_UNAVAILABLE
    assert [h["security_name"] for h in holdings] == ["Volvo AB"]

    use_engine(monkeypatch, FakeConnection(error=RuntimeError("boom")))
    _, reason = dashboard_main.search_holdings()
    assert reason == dashboard_main.DEMO_QUERY_FAILED


def test_live_search_has_no_demo_reason(monkeypatch):
    rows = [{
        "isin": "SE0000000001",
        "fund_name": "Fund A",
        "security_name": "Alpha",
        "market_value_sek": Decimal("1000"),
        "portfolio_weight": Decimal("1.5"),
        "qoq_delta": None,
        "quarter_end": None,
        "file_url": None,
        "local_path": None,
    }]
    result = SimpleNamespace(mappings=lambda: SimpleNamespace(all=lambda: rows))
    use_engine(monkeypatch, FakeConnection(result))

    holdings, reason = dashboard_main.search_holdings()

    assert reason is None
    assert holdings[0]["market_value_sek"] == Decimal("1000")


def test_compare_reports_unavailable_market_value_change_instead_of_zero(monkeypatch):
    def row(isin, previous_exists, current_exists, previous_value, current_value):
        return {
            "fund_name": "Fund A", "isin": isin, "security_name": isin,
            "previous_exists": previous_exists, "current_exists": current_exists,
            "previous_market_value_sek": previous_value, "current_market_value_sek": current_value,
            "previous_weight": Decimal("1") if previous_exists else None,
            "current_weight": Decimal("1") if current_exists else None,
            "total_count": 3,
        }

    rows = [
        row("UNLOADED", True, True, None, Decimal("500")),
        row("NEW", False, True, None, Decimal("500")),
        row("CHANGED", True, True, Decimal("100"), Decimal("130")),
    ]
    result = SimpleNamespace(mappings=lambda: SimpleNamespace(all=lambda: rows))
    use_engine(monkeypatch, FakeConnection(result))

    items = dashboard_main.get_quarter_comparison(
        "2026Q1", "2026Q2", {"2026Q1": "2026-03-31", "2026Q2": "2026-06-30"}
    )["items"]

    assert [item["market_value_change_sek"] for item in items] == [None, Decimal("500"), Decimal("30")]


def render_rows(**context):
    return dashboard_main.jinja_env.get_template("table_rows.html").render(**context)


def test_demo_rows_are_explicitly_labelled():
    html = render_rows(holdings=[], holdings_demo_reason=dashboard_main.DEMO_QUERY_FAILED)

    assert "Demodata" in html
    assert dashboard_main.DEMO_QUERY_FAILED in html


def test_missing_live_values_render_as_unavailable_not_zero():
    holding = {
        "isin": "SE0000000001",
        "fund_name": "Fund A",
        "security_name": "Alpha",
        "market_value_sek": None,
        "portfolio_weight": Decimal("1.5"),
        "qoq_delta": None,
    }

    html = render_rows(holdings=[holding], holdings_demo_reason=None)

    assert "Demodata" not in html
    assert html.count("—") == 2
