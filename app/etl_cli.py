"""Run a single ETL pipeline phase, for orchestrators that schedule each phase as a task."""
import argparse
import logging
import sys
from typing import Callable, Dict

from sqlalchemy.engine import make_url

from app.database.connection import get_database_url
from app.run_pipeline import (
    PipelineMetrics,
    phase_extract_transform,
    phase_fetch,
    phase_load,
    phase_pre_check,
    refresh_analytics_views,
    sync_superset_dashboard,
)

logger = logging.getLogger(__name__)


def build_config_from_env() -> dict:
    url = make_url(get_database_url())
    return {
        "database": {
            "host": url.host,
            "port": url.port or 5432,
            "user": url.username,
            "password": url.password,
            "db_name": url.database,
        }
    }


def run_init_schema(config: dict) -> bool:
    from app.create_schema import main as create_schema

    create_schema()
    return True


def run_refresh_analytics(config: dict) -> bool:
    refreshed, total = refresh_analytics_views(config)
    logger.info("Refreshed %s/%s analytics materialized views", refreshed, total)
    return refreshed == total


def run_superset_sync(config: dict) -> bool:
    sync_superset_dashboard()
    return True


def _pipeline_phase(phase: Callable) -> Callable[[dict], bool]:
    return lambda config: phase(config, PipelineMetrics())


PHASES: Dict[str, Callable[[dict], bool]] = {
    "init_schema": run_init_schema,
    "pre_check": _pipeline_phase(phase_pre_check),
    "fetch": _pipeline_phase(phase_fetch),
    "extract_transform": _pipeline_phase(phase_extract_transform),
    "load": _pipeline_phase(phase_load),
    "refresh_analytics": run_refresh_analytics,
    "superset_sync": run_superset_sync,
}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=sorted(PHASES))
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        stream=sys.stdout,
    )
    try:
        succeeded = PHASES[args.phase](build_config_from_env())
    except Exception:
        logger.exception("Phase %s failed", args.phase)
        return 2
    return 0 if succeeded else 1


if __name__ == "__main__":
    sys.exit(main())
