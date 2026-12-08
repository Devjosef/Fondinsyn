import pytest

from app import etl_cli


def test_config_is_built_from_database_url(monkeypatch):
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql+psycopg2://fond:p%40ss%2Fword@db.internal:6543/funds",
    )

    assert etl_cli.build_config_from_env() == {
        "database": {
            "host": "db.internal",
            "port": 6543,
            "user": "fond",
            "password": "p@ss/word",
            "db_name": "funds",
        }
    }


@pytest.mark.parametrize(
    "outcome, expected_exit",
    [(True, 0), (False, 1), (RuntimeError("boom"), 2)],
)
def test_phase_outcome_maps_to_exit_code(monkeypatch, outcome, expected_exit):
    def phase(_config):
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(etl_cli, "build_config_from_env", lambda: {})
    monkeypatch.setitem(etl_cli.PHASES, "pre_check", phase)

    assert etl_cli.main(["pre_check"]) == expected_exit
